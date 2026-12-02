// Exercise the actual C ABI streaming path used by Flutter, not one-shot generate.
#include "crispasr_session.h"
#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <memory>
#include <string>
#include <thread>
#include <vector>
// Exact pinned v0.8.55 public ABI layout; session header forward declares it.
struct crispasr_open_params_v1 {int abi_version,n_threads,use_gpu,verbosity,flash_attn,n_gpu_layers,reserved[6];};
extern "C" double livechinese_stream_profile(int);
int main(int argc,char**argv){
    if(argc<4)return 2;
    const std::string mode=argv[2];
    if(mode!="base"&&mode!="packed"&&mode!="coalesced"&&mode!="adaptive"&&mode!="blockreuse"&&mode!="paced-base"&&mode!="paced-adaptive"&&mode!="preview320-4"&&mode!="preview480-8"&&mode!="preview640-8"&&mode!="preview160-4"&&mode!="preview320-4-warm"&&mode!="preview160-4-warm"&&mode!="preview320-8-bounded"&&mode!="preview320-8-bounded-audit"&&mode!="preview320-8-bounded-fold"&&mode!="preview320-8-bounded-last"&&mode!="preview320-8-bounded-fold-last"&&mode!="backend-cpu-base"&&mode!="backend-gpu-encoder-old"&&mode!="backend-gpu-encoder-isolated"&&mode!="backend-gpu-decoder-4"&&mode!="backend-gpu-both-4"&&mode!="preview320-8-bounded-lane"&&mode!="preview320-8-bounded-q8"&&mode!="preview320-8-bounded-lane-q8"&&mode!="preview320-8-bounded-lane-final"&&mode!="preview160-4-bounded-lane-final-warm"&&mode!="preview320-8-bounded-lane-final-fused"&&mode!="preview320-8-bounded-lane-final-verify"&&mode!="preview160-4-bounded-lane-final-warm-verify")return 2;
    const bool backend_test=mode.find("backend-")==0;
    const bool paced=mode=="paced-base"||mode=="paced-adaptive"||mode.find("preview")==0||backend_test;
    const bool opt=mode!="base"&&mode!="paced-base"&&!backend_test;
    const bool encoder_gpu=mode=="backend-gpu-encoder-old"||mode=="backend-gpu-encoder-isolated"||mode=="backend-gpu-both-4";
    const bool decoder_gpu=mode=="backend-gpu-decoder-4"||mode=="backend-gpu-both-4";
    setenv("LIVECHINESE_ENCODER_GPU",encoder_gpu?"1":"0",1);
    setenv("LIVECHINESE_ENCODER_INDEPENDENT",mode=="backend-gpu-encoder-isolated"?"1":"0",1);
    setenv("LIVECHINESE_GPU_PREFIX","0",1);
    const bool preview=mode.find("preview")==0;
    const int step=preview?std::stoi(mode.substr(7,3)):800;
    const int cap=preview?std::stoi(mode.substr(11)):0;
    setenv("LIVECHINESE_PREVIEW_TOKENS",std::to_string(cap).c_str(),1);
    setenv("LIVECHINESE_BOUNDED_PREVIEW",mode.find("-bounded")!=std::string::npos?"1":"0",1);
    setenv("LIVECHINESE_Q3_FOLD_SCALE",mode.find("-fold")!=std::string::npos?"1":"0",1);
    setenv("LIVECHINESE_LAST_QUERY",mode.find("-last")!=std::string::npos?"1":"0",1);
    setenv("LIVECHINESE_Q3_LANE",mode.find("-lane")!=std::string::npos?"1":"0",1);
    setenv("LIVECHINESE_Q8_ENCODER","0",1);
    setenv("LIVECHINESE_EXACT_FINAL",mode.find("-final")!=std::string::npos?"1":"0",1);
    setenv("LIVECHINESE_FUSED_PROMPT",mode.find("-fused")!=std::string::npos?"1":"0",1);
    setenv("LIVECHINESE_VERIFY_PRIOR",mode.find("-verify")!=std::string::npos?"1":"0",1);
    const bool audit=mode.find("-audit")!=std::string::npos||mode.find("-fold")!=std::string::npos||mode.find("-last")!=std::string::npos||mode.find("-lane")!=std::string::npos||mode.find("-q8")!=std::string::npos;
    for(auto key:{"LIVECHINESE_INCREMENTAL_MEL","LIVECHINESE_SIMD_MEL","LIVECHINESE_ACOUSTIC_GRAPH_CACHE","LIVECHINESE_INCREMENTAL_CONV"})setenv(key,audit?"1":"0",1);
    setenv("CRISP_AUDIO_WINDOWED_ATTN","1",1);
    setenv("LIVECHINESE_ACOUSTIC_CACHE","1",1);
    setenv("CRISPASR_GGUF_MMAP","1",1);
    setenv("CRISPASR_KV_QUANT","f16",1);
    setenv("LIVECHINESE_REVISE_PREFIX","1",1);
    setenv("LIVECHINESE_CRISP_GREEDY",opt?"1":"0",1);
    setenv("LIVECHINESE_CRISP_TOKEN_CACHE",opt?"1":"0",1);
    for(auto key:{"LIVECHINESE_Q3_BATCH_PREFILL","LIVECHINESE_Q3_PREFILL_TILE8","LIVECHINESE_LAST_FFN","LIVECHINESE_NATIVE_GQA"})setenv(key,opt?"1":"0",1);
    setenv("LIVECHINESE_COALESCE_BACKLOG",(mode=="coalesced"||mode=="blockreuse")?"1":"0",1);
    setenv("LIVECHINESE_Q3_REUSE_BLOCK",mode=="blockreuse"?"1":"0",1);
    setenv("LIVECHINESE_ADAPTIVE_CADENCE",(mode=="adaptive"||mode=="paced-adaptive"||preview)?"1":"0",1);
    crispasr_open_params_v1 p{};p.abi_version=2;p.n_threads=4;p.use_gpu=decoder_gpu||mode=="backend-gpu-encoder-old";p.n_gpu_layers=decoder_gpu?4:0;
    std::unique_ptr<crispasr_session,decltype(&crispasr_session_close)> session(
        crispasr_session_open_with_params(argv[1],"qwen3",&p),crispasr_session_close);
    if(!session)return 3;
    crispasr_session_set_max_new_tokens(session.get(),32);
    if(crispasr_session_stream_kind(session.get())<=0)return 4;
    if(mode.find("-warm")!=std::string::npos){
        const auto begin=std::chrono::steady_clock::now();
        setenv("LIVECHINESE_WARM_HEADER","1",1);
        auto* warm=crispasr_session_stream_open(session.get(),4,step,12000,0,"zh",0);
        setenv("LIVECHINESE_WARM_HEADER","0",1);
        if(!warm)return 6;
        crispasr_stream_close(warm);
        std::cout<<"WARM_HEADER_MS "<<std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-begin).count()<<"\n";
    }
    for(int i=3;i<argc;i++){
        std::ifstream f(argv[i],std::ios::binary|std::ios::ate);
        const auto bytes=f.tellg();if(bytes<=0||bytes%4||bytes>16000*12*4)return 5;
        std::vector<float> pcm(size_t(bytes)/4);f.seekg(0);
        if(!f.read(reinterpret_cast<char*>(pcm.data()),bytes))return 5;
        std::unique_ptr<crispasr_stream,decltype(&crispasr_stream_close)> stream(
            crispasr_session_stream_open(session.get(),4,step,12000,0,"zh",0),crispasr_stream_close);
        if(!stream)return 6;
        char text[32768]={};double t0=0,t1=0;int64_t counter=0;
        const double before=livechinese_stream_profile(14),calls=livechinese_stream_profile(5),block=livechinese_stream_profile(18);
        double stages[31];for(int k=0;k<31;k++)stages[k]=livechinese_stream_profile(k);
        const auto start=std::chrono::steady_clock::now();
        // First microphone chunk, then configured two- or four-second queued chunks. All samples
        // are delivered in order; no dropping even if processing falls behind.
        size_t off=0;double compute=0;int64_t previous=-1;
        auto elapsed=[&](){return std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-start).count();};
        while(off<pcm.size()){
            size_t n=std::min(pcm.size()-off,size_t(off?((mode=="coalesced"||mode=="adaptive"||mode=="blockreuse")?64000:32000):12800));
            if(paced){
                const size_t next=std::min(pcm.size(),off+size_t(step*16));
                std::this_thread::sleep_until(start+std::chrono::microseconds(next*1000000/16000));
                const size_t available=std::min(pcm.size(),std::max(next,size_t(elapsed()*16)));
                n=std::min(available-off,size_t(mode=="paced-base"?32000:64000));
            }
            const double call_start=elapsed();
            if(crispasr_stream_feed(stream.get(),pcm.data()+off,int(n))<0)return 7;
            off+=n;compute+=elapsed()-call_start;
            if(crispasr_stream_get_text(stream.get(),text,sizeof(text),&t0,&t1,&counter)<0)return 7;
            if(paced&&counter!=previous&&text[0]){previous=counter;std::cout<<"CAPTION "<<i-3<<" "<<elapsed()<<" "<<text<<"\n";}
        }
        const double flush_start=elapsed();
        if(crispasr_stream_flush(stream.get())<0)return 8;
        compute+=elapsed()-flush_start;
        if(crispasr_stream_get_text(stream.get(),text,sizeof(text),&t0,&t1,&counter)<=0)return 9;
        if(paced){std::cout<<"CAPTION "<<i-3<<" "<<elapsed()<<" "<<text<<"\n";std::cout<<"PACED_COMPUTE "<<i-3<<" "<<compute<<"\n";}
        std::cout<<"STREAM "<<text<<"\n";
        std::cout<<"STAGES "<<i-3;for(int k=0;k<31;k++)std::cout<<" "<<(k==23?livechinese_stream_profile(k):livechinese_stream_profile(k)-stages[k]);std::cout<<"\n";
        std::cout<<"STREAM_PROFILE "<<mode<<" "<<i-3<<" "<<off<<" "
          <<std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-start).count()<<" "
          <<livechinese_stream_profile(5)-calls<<" "<<livechinese_stream_profile(14)-before<<" "<<livechinese_stream_profile(18)-block<<"\n";
    }
    return 0;
}
