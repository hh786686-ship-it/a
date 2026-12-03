#include "llama.h"
#include "mtmd.h"
#include "llama-ext.h"
#include "protocol.h"
#include <algorithm>
#include <chrono>
#include <fstream>
#include <iostream>
#include <vector>
#include <stdexcept>
#include <memory>
#include <cmath>
int main(int argc,char**argv){
    if(argc!=5){std::cerr<<"usage: x2-native decoder.gguf encoder.gguf language-zh.f32 audio-16k-mono.f32\n";return 2;}
    try{
        llama_backend_init();
        auto mp=llama_model_default_params();mp.n_gpu_layers=0;
        std::unique_ptr<llama_model,decltype(&llama_model_free)> m(llama_model_load_from_file(argv[1],mp),llama_model_free);
        if(!m)throw std::runtime_error("model load");
        auto cp=llama_context_default_params();cp.n_ctx=4096;cp.n_batch=64;cp.n_ubatch=64;cp.n_threads=4;cp.n_threads_batch=4;
        std::unique_ptr<llama_context,decltype(&llama_free)> ctx(llama_init_from_model(m.get(),cp),llama_free);
        if(!ctx)throw std::runtime_error("decoder context");
        int d=llama_model_n_embd_inp(m.get());
        const auto* vocab=llama_model_get_vocab(m.get());
        std::vector<float>tag(d),emb(d);
        std::ifstream tags(argv[3],std::ios::binary);
        if(!tags.read((char*)tag.data(),d*sizeof(float))||tags.peek()!=EOF)throw std::runtime_error("language vector shape");
        for(float v:tag)if(!std::isfinite(v))throw std::runtime_error("invalid language vector");
        auto ap=mtmd_context_params_default();ap.use_gpu=false;ap.n_threads=4;
        std::unique_ptr<mtmd_context,decltype(&mtmd_free)> audio(mtmd_init_from_file(argv[2],m.get(),ap),mtmd_free);
        if(!audio||!mtmd_support_audio_stream(audio.get())||mtmd_get_audio_sample_rate(audio.get())!=16000)throw std::runtime_error("streaming encoder unavailable");
        auto sp=mtmd_audio_stream_params_default();sp.step_ms=320;
        std::unique_ptr<mtmd_audio_stream,decltype(&mtmd_audio_stream_free)> stream(mtmd_audio_stream_init(audio.get(),sp),mtmd_audio_stream_free);
        if(!stream)throw std::runtime_error("audio stream init");
        X2Protocol protocol;protocol.bos=llama_vocab_bos(vocab);protocol.eos=llama_vocab_eos(vocab);
        if(protocol.bos<0||protocol.eos<0||llama_vocab_n_tokens(vocab)<=33)throw std::runtime_error("invalid vocabulary");
        int pos=0;
        auto decode=[&](const float* row){
            if(pos>=4096)throw std::runtime_error("context full");
            for(int i=0;i<d;++i)emb[i]=row[i]+tag[i];
            llama_pos p=pos;int32_t nseq=1;llama_seq_id seq=0;llama_seq_id*seqp=&seq;int8_t logits=1;
            llama_batch b{};b.n_tokens=1;b.embd=emb.data();b.pos=&p;b.n_seq_id=&nseq;b.seq_id=&seqp;b.logits=&logits;
            if(llama_decode(ctx.get(),b)!=0)throw std::runtime_error("decode failed");
            ++pos;auto* l=llama_get_logits_ith(ctx.get(),0);if(!l)throw std::runtime_error("missing logits");
            return int(std::max_element(l,l+llama_vocab_n_tokens(vocab))-l);
        };
        std::vector<float> text(d);
        auto token=[&](int id){llama_token t=id;if(!llama_model_get_tok_embd_rows(m.get(),&t,1,text.data()))throw std::runtime_error("token embedding");return decode(text.data());};
        const auto started=std::chrono::steady_clock::now();bool first=true;
        auto output=[&](int id){char buf[1024];int n=llama_token_to_piece(vocab,id,buf,sizeof(buf),0,false);if(n<0)throw std::runtime_error("token piece");if(first&&n){std::cerr<<"first_emit_ms="<<std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now()-started).count()<<"\n";first=false;}std::cout.write(buf,n);std::cout.flush();};
        token(protocol.bos);
        auto drain=[&](){while(true){int n=mtmd_audio_stream_step(stream.get(),LLAMA_TOKEN_NULL);if(n==-2)throw std::runtime_error("encoder error");if(n<=0)return;auto* rows=mtmd_audio_stream_get_output_embd(stream.get());for(int i=0;i<n;++i)protocol.frame(rows+size_t(i)*d,decode,token,output);}};
        std::ifstream input(argv[4],std::ios::binary);if(!input)throw std::runtime_error("PCM input");
        std::vector<float>pcm(5120);size_t total=0;
        while(input){input.read((char*)pcm.data(),pcm.size()*sizeof(float));auto bytes=input.gcount();if(bytes%4)throw std::runtime_error("invalid PCM");if(bytes){total+=bytes/4;if(mtmd_audio_stream_push(stream.get(),pcm.data(),bytes/4)!=0)throw std::runtime_error("push failed");drain();}}
        if(!total)throw std::runtime_error("empty PCM");
        if(mtmd_audio_stream_flush(stream.get(),true)!=0)throw std::runtime_error("flush failed");drain();
        std::cerr<<"\naudio_samples="<<total<<" decoder_positions="<<pos<<" elapsed_ms="<<std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now()-started).count()<<"\n";
    }catch(const std::exception&e){std::cerr<<e.what()<<"\n";return 1;}
}
