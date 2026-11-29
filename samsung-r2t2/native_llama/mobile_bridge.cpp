#include "llama.h"
#include <algorithm>
#include <future>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>
#define LC_EXPORT extern "C" __attribute__((visibility("default")))
static thread_local std::string last_error;
extern "C" int lc_projection_open(int,int);
extern "C" void lc_projection_close();
extern "C" const char* lc_projection_error();
extern "C" unsigned long lc_projection_calls();
using OpenAudio=void*(*)(const char*,int);
using EncodeAudio=float*(*)(void*,const float*,int,int*,int*);
using FreeAudio=void(*)(void*);
struct Engine {
    void *lib=nullptr,*audio=nullptr;
    EncodeAudio encode=nullptr;
    FreeAudio free_audio=nullptr;
    llama_model *model=nullptr;
    llama_context *ctx=nullptr;
    const llama_vocab *vocab=nullptr;
    int dim=0,nv=0,pos=0;
    bool started=false;
    int projection=0;
    bool parallel_head=false, ended=false;
    int last_samples=-1;
    double encoder_ms=0,prefill_ms=0,generate_ms=0;
    std::vector<float> pcm,old_emb;
    std::vector<llama_token> head,tail,previous;
    std::string current,published;
    ~Engine(){
        if(ctx)llama_free(ctx);
        if(model)llama_model_free(model);
        if(audio&&free_audio)free_audio(audio);
        if(lib)dlclose(lib);
        if(projection)lc_projection_close();
    }
    std::vector<llama_token> tokens(const std::string &s){
        int n=llama_tokenize(vocab,s.data(),int(s.size()),nullptr,0,false,true);
        if(n>=0)throw std::runtime_error("tokenizer length");
        std::vector<llama_token> result(-n);
        n=llama_tokenize(vocab,s.data(),int(s.size()),result.data(),int(result.size()),false,true);
        if(n<0)throw std::runtime_error("tokenizer failed");
        result.resize(n);return result;
    }
    std::string piece(llama_token id){
        std::vector<char> b(256);
        int n=llama_token_to_piece(vocab,id,b.data(),int(b.size()),0,true);
        if(n<0){b.resize(-n);n=llama_token_to_piece(vocab,id,b.data(),int(b.size()),0,true);}
        return n>0?std::string(b.data(),n):std::string();
    }
    std::string decode_text(const std::vector<llama_token>&ids){
        std::string s;for(auto id:ids)s+=piece(id);
        const auto tag=s.find("<asr_text>");
        if(tag!=std::string::npos)s=s.substr(tag+10);
        else if(s.rfind("language ",0)==0)return {};
        const auto pipe=s.find('|');if(pipe!=std::string::npos)s.resize(pipe);
        // Avoid publishing a partial UTF-8 sequence.
        size_t i=0;
        while(i<s.size()){
            unsigned char c=s[i];size_t n=c<128?1:(c&0xe0)==0xc0?2:(c&0xf0)==0xe0?3:(c&0xf8)==0xf0?4:0;
            if(!n||i+n>s.size())break;
            bool valid=true;for(size_t j=1;j<n;j++)if((static_cast<unsigned char>(s[i+j])&0xc0)!=0x80)valid=false;
            if(!valid)break;i+=n;
        }
        s.resize(i);return s;
    }
    void batch(const llama_token *ids,const float *emb,int count,bool logits){
        for(int start=0;start<count;start+=128){
            int n=std::min(128,count-start);
            auto b=llama_batch_init(n,emb?dim:0,1);b.n_tokens=n;
            for(int i=0;i<n;i++){
                if(emb)std::copy_n(emb+size_t(start+i)*dim,dim,b.embd+size_t(i)*dim);
                else b.token[i]=ids[start+i];
                b.pos[i]=pos+i;b.n_seq_id[i]=1;b.seq_id[i][0]=0;
                b.logits[i]=logits&&(start+i==count-1);
            }
            int rc=llama_decode(ctx,b);llama_batch_free(b);
            if(projection && *lc_projection_error())throw std::runtime_error(lc_projection_error());
            if(rc)throw std::runtime_error("llama decode failed: "+std::to_string(rc));
            pos+=n;
        }
    }
    void reset(){
        // The system prompt is invariant across utterances. Keep its exact KV rows.
        if(pos>=int(head.size()) && llama_memory_seq_rm(llama_get_memory(ctx),0,int(head.size()),-1))pos=int(head.size());
        else {llama_memory_clear(llama_get_memory(ctx),false);pos=0;}
        pcm.clear();old_emb.clear();previous.clear();current.clear();published.clear();started=true;ended=false;last_samples=-1;
    }
    void recognize(bool final){
        if(pcm.empty())return;
        if(final && ended && last_samples==int(pcm.size())) {
            if(current.rfind(published,0)==0)published=current;
            return;
        }
        using Clock=std::chrono::steady_clock;
        auto ms=[](auto t){return std::chrono::duration<double,std::milli>(Clock::now()-t).count();};
        const auto projection_before=lc_projection_calls();
        int frames=0,ed=0;
        auto encode_job=[&](){auto t=Clock::now();auto*p=encode(audio,pcm.data(),int(pcm.size()),&frames,&ed);encoder_ms=ms(t);return p;};
        std::unique_ptr<float,decltype(&std::free)> e(nullptr,std::free);
        prefill_ms=0;
        if(pos==0 && parallel_head){
            auto job=std::async(std::launch::async,encode_job);
            auto t=Clock::now();
            try {batch(head.data(),nullptr,int(head.size()),false);} catch (...) {std::free(job.get());throw;}
            prefill_ms=ms(t);e.reset(job.get());
        }else e.reset(encode_job());
        auto prefill_start=Clock::now();
        if(!e||frames<=0||ed!=dim)throw std::runtime_error("audio encoder failed");
        int keep=0;
        while(keep<frames&&size_t(keep+1)*dim<=old_emb.size()&&
              std::memcmp(e.get()+size_t(keep)*dim,old_emb.data()+size_t(keep)*dim,size_t(dim)*4)==0)keep++;
        int retained=int(head.size())+keep;
        if(pos==0||!llama_memory_seq_rm(llama_get_memory(ctx),0,retained,-1)){
            llama_memory_clear(llama_get_memory(ctx),false);pos=0;keep=0;
            batch(head.data(),nullptr,int(head.size()),false);
        }else pos=retained;
        if(frames>keep)batch(nullptr,e.get()+size_t(keep)*dim,frames-keep,false);
        old_emb.assign(e.get(),e.get()+size_t(frames)*dim);
        auto suffix=tail;
        auto ids=previous;
        // Reference R2T2 rollback: keep prior stable prefix, regenerate the
        // provisional tail. Keep two tokens to tolerate UTF-8 boundary changes.
        if(ids.size()>2)ids.resize(ids.size()-2);else ids.clear();
        suffix.insert(suffix.end(),ids.begin(),ids.end());
        batch(suffix.data(),nullptr,int(suffix.size()),true);
        prefill_ms+=ms(prefill_start);
        auto generation_start=Clock::now();
        ended=false;
        for(int i=0;i<32;i++){
            const float* lg=llama_get_logits_ith(ctx,-1);
            if(!lg)throw std::runtime_error("missing decoder logits");
            auto id=llama_token(std::max_element(lg,lg+nv)-lg);
            if(llama_vocab_is_eog(vocab,id)){ended=true;break;}
            auto part=piece(id);
            if(part=="<|im_end|>"||part=="<|endoftext|>"||part.find('|')!=std::string::npos){ended=true;break;}
            ids.push_back(id);batch(&id,nullptr,1,true);
        }
        if(projection && lc_projection_calls()==projection_before)throw std::runtime_error("Selected projection backend did not execute");
        generate_ms=ms(generation_start);last_samples=int(pcm.size());
        previous=ids;current=decode_text(ids);
        if(final){if(current.rfind(published,0)==0)published=current;return;}
        if(ids.size()>2)ids.resize(ids.size()-2);else ids.clear();
        auto stable=decode_text(ids);
        if(stable.rfind(published,0)==0)published=stable;
    }
};
LC_EXPORT const char* lc_llama_error(){return last_error.c_str();}
LC_EXPORT void* lc_llama_open(const char* path,int threads,int gpu_layers){
    try{
        auto e=std::make_unique<Engine>();
        e->lib=dlopen("libcrispasr.so",RTLD_NOW|RTLD_LOCAL);
        if(!e->lib)throw std::runtime_error("Crisp audio library unavailable");
        auto open=reinterpret_cast<OpenAudio>(dlsym(e->lib,"lc_audio_open"));
        e->encode=reinterpret_cast<EncodeAudio>(dlsym(e->lib,"lc_audio_encode"));
        e->free_audio=reinterpret_cast<FreeAudio>(dlsym(e->lib,"lc_audio_free"));
        if(!open||!e->encode||!e->free_audio)throw std::runtime_error("Crisp audio API unavailable");
        setenv("CRISP_AUDIO_WINDOWED_ATTN","1",1);
        setenv("LIVECHINESE_ACOUSTIC_CACHE","1",1);
        e->parallel_head=gpu_layers==1000 && threads>=4;
        if(gpu_layers==1000)gpu_layers=0;
        e->audio=open(path,e->parallel_head?threads/2:threads);if(!e->audio)throw std::runtime_error("Q3 audio open failed");
        llama_backend_init();
        if(gpu_layers<0){
            e->projection=-gpu_layers;
            if(lc_projection_open(e->projection,threads))throw std::runtime_error(lc_projection_error());
            gpu_layers=0;
        }
        auto mp=llama_model_default_params();mp.n_gpu_layers=gpu_layers;
        e->model=llama_model_load_from_file(path,mp);
        if(!e->model)throw std::runtime_error("Q3 decoder open failed");
        auto cp=llama_context_default_params();cp.n_ctx=1024;cp.n_batch=128;cp.n_threads=e->parallel_head?threads-threads/2:threads;cp.n_threads_batch=cp.n_threads;
        e->ctx=llama_init_from_model(e->model,cp);if(!e->ctx)throw std::runtime_error("decoder context allocation failed");
        e->vocab=llama_model_get_vocab(e->model);e->dim=llama_model_n_embd(e->model);e->nv=llama_vocab_n_tokens(e->vocab);
        e->head=e->tokens("<|im_start|>system\n<|im_end|>\n<|im_start|>user\n<|audio_start|>");
        e->tail=e->tokens("<|audio_end|><|im_end|>\n<|im_start|>assistant\nlanguage Chinese<asr_text>");
        return e.release();
    }catch(const std::exception&ex){last_error=ex.what();return nullptr;}
}
LC_EXPORT int lc_llama_start(void* p){
    try{static_cast<Engine*>(p)->reset();return 0;}catch(const std::exception&ex){last_error=ex.what();return -1;}
}
LC_EXPORT const char* lc_llama_feed(void*p,const float*pcm,int n){
    try{
        auto&e=*static_cast<Engine*>(p);
        if(!e.started||n<0||e.pcm.size()+size_t(n)>16000*12)throw std::runtime_error("invalid stream size");
        e.pcm.insert(e.pcm.end(),pcm,pcm+n);e.recognize(false);return e.published.c_str();
    }catch(const std::exception&ex){last_error=ex.what();return nullptr;}
}
LC_EXPORT const char* lc_llama_finish(void*p){
    try{auto&e=*static_cast<Engine*>(p);e.recognize(true);return e.published.c_str();}
    catch(const std::exception&ex){last_error=ex.what();return nullptr;}
}
LC_EXPORT void lc_llama_close(void*p){delete static_cast<Engine*>(p);}
LC_EXPORT unsigned long lc_llama_projection_calls(){return lc_projection_calls();}

LC_EXPORT double lc_llama_timing(void*p,int stage){auto&e=*static_cast<Engine*>(p);return stage==0?e.encoder_ms:stage==1?e.prefill_ms:e.generate_ms;}
