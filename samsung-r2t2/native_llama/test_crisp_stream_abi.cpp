// Exercise the actual C ABI streaming path used by Flutter, not one-shot generate.
#include "crispasr_session.h"
#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <memory>
#include <string>
#include <vector>
#include <thread>
#include <cmath>
// Exact pinned v0.8.55 public ABI layout; session header forward declares it.
struct crispasr_open_params_v1 {int abi_version,n_threads,use_gpu,verbosity,flash_attn,n_gpu_layers,reserved[6];};
extern "C" double livechinese_stream_profile(int);
int main(int argc,char**argv){
    if(argc<4)return 2;
    const std::string mode=argv[2];
    if(mode!="base"&&mode!="packed"&&mode!="coalesced")return 2;
    const bool opt=mode!="base";
    const bool matrix=std::getenv("LC_BENCH_MATRIX")!=nullptr;
    auto number=[](const char* k,int fallback){const char*v=std::getenv(k);return v?std::atoi(v):fallback;};
    const int threads=matrix?number("LC_BENCH_THREADS",4):4;
    const int step=matrix?number("LC_BENCH_STEP",800):800;
    const int batch=matrix?number("LC_BENCH_BATCH",32000):(mode=="coalesced"?64000:32000);
    if(threads<1||threads>32||step<160||step>4000||batch<step*16||batch>64000)return 2;
    setenv("CRISP_AUDIO_WINDOWED_ATTN","1",1);
    setenv("LIVECHINESE_ACOUSTIC_CACHE","1",1);
    setenv("CRISPASR_GGUF_MMAP","1",1);
    setenv("CRISPASR_KV_QUANT","f16",1);
    setenv("LIVECHINESE_REVISE_PREFIX","1",1);
    setenv("LIVECHINESE_CRISP_GREEDY",opt?"1":"0",1);
    setenv("LIVECHINESE_CRISP_TOKEN_CACHE",opt?"1":"0",1);
    for(auto key:{"LIVECHINESE_Q3_BATCH_PREFILL","LIVECHINESE_Q3_PREFILL_TILE8","LIVECHINESE_LAST_FFN","LIVECHINESE_NATIVE_GQA"})setenv(key,opt?"1":"0",1);
    setenv("LIVECHINESE_COALESCE_BACKLOG",mode=="coalesced"?"1":"0",1);
    if(matrix){
        for(const char* key:{"CRISPASR_KV_QUANT","LIVECHINESE_REVISE_PREFIX","LIVECHINESE_CRISP_GREEDY","LIVECHINESE_CRISP_TOKEN_CACHE","LIVECHINESE_Q3_BATCH_PREFILL","LIVECHINESE_Q3_PREFILL_TILE8","LIVECHINESE_LAST_FFN","LIVECHINESE_NATIVE_GQA","LIVECHINESE_COALESCE_BACKLOG","LIVECHINESE_INCREMENTAL_MEL","LIVECHINESE_SIMD_MEL","LIVECHINESE_ACOUSTIC_GRAPH_CACHE","LIVECHINESE_INCREMENTAL_CONV","LIVECHINESE_Q3_ENCODER_BATCH","LIVECHINESE_ACOUSTIC_CACHE","CRISPASR_GGUF_PRELOAD","LIVECHINESE_PARALLEL_PREFILL"}){
            const std::string name=std::string("LC_BENCH_")+key;
            if(const char*v=std::getenv(name.c_str()))setenv(key,v,1);
        }
    }
    crispasr_open_params_v1 p{};p.abi_version=2;p.n_threads=threads;p.use_gpu=0;p.n_gpu_layers=0;
    std::unique_ptr<crispasr_session,decltype(&crispasr_session_close)> session(
        crispasr_session_open_with_params(argv[1],"qwen3",&p),crispasr_session_close);
    if(!session)return 3;
    crispasr_session_set_max_new_tokens(session.get(),32);
    if(crispasr_session_stream_kind(session.get())<=0)return 4;
    for(int i=3;i<argc;i++){
        std::ifstream f(argv[i],std::ios::binary|std::ios::ate);
        const auto bytes=f.tellg();if(bytes<=0||bytes%4||bytes>16000*12*4)return 5;
        std::vector<float> pcm(size_t(bytes)/4);f.seekg(0);
        if(!f.read(reinterpret_cast<char*>(pcm.data()),bytes))return 5;
        std::unique_ptr<crispasr_stream,decltype(&crispasr_stream_close)> stream(
            crispasr_session_stream_open(session.get(),threads,step,12000,0,"zh",0),crispasr_stream_close);
        if(!stream)return 6;
        char text[32768]={};double t0=0,t1=0;int64_t counter=0;
        const double before=livechinese_stream_profile(14),calls=livechinese_stream_profile(5);
        const auto start=std::chrono::steady_clock::now();
        // First microphone chunk, then configured two- or four-second queued chunks. All samples
        // are delivered in order; no dropping even if processing falls behind.
        double stats[18];for(int j=0;j<18;j++)stats[j]=livechinese_stream_profile(j);
        double compute=0,maxCall=0,peakBacklog=0;
        auto elapsed=[&](){return std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-start).count();};
        auto event=[&](size_t off){
            if(!matrix||!text[0])return;
            std::string clean(text);
            std::replace(clean.begin(),clean.end(),'\n',' ');
            std::replace(clean.begin(),clean.end(),'\r',' ');
            std::cout<<"MATRIX_EVENT "<<i-3<<" "<<off<<" "<<elapsed()<<" "<<clean<<"\n";
        };
        size_t off=0;
        while(off<pcm.size()){
            size_t n=std::min(pcm.size()-off,size_t(off?batch:step*16));
            if(matrix){
                const size_t next=std::min(pcm.size(),off+size_t(step)*16);
                std::this_thread::sleep_until(start+std::chrono::microseconds((next*1000000)/16000));
                const size_t arrived=std::min(pcm.size(),std::max(next,size_t(elapsed()*16)));
                peakBacklog=std::max(peakBacklog,double(arrived-off)/16);
                n=std::min(arrived-off,size_t(batch));
            }
            const double begin=elapsed();
            if(crispasr_stream_feed(stream.get(),pcm.data()+off,int(n))<0)return 7;
            off+=n;
            if(crispasr_stream_get_text(stream.get(),text,sizeof(text),&t0,&t1,&counter)<0)return 7;
            const double took=elapsed()-begin;compute+=took;maxCall=std::max(maxCall,took);
            if(matrix){
                const size_t arrived=std::min(pcm.size(),size_t(elapsed()*16));
                if(arrived>off)peakBacklog=std::max(peakBacklog,double(arrived-off)/16);
            }
            event(off);
        }
        const double flushStart=elapsed();
        if(crispasr_stream_flush(stream.get())<0)return 8;
        if(crispasr_stream_get_text(stream.get(),text,sizeof(text),&t0,&t1,&counter)<=0)return 9;
        const double took=elapsed()-flushStart;compute+=took;maxCall=std::max(maxCall,took);
        event(off);
        if(matrix){
            std::cout<<"MATRIX_PROFILE "<<i-3<<" "<<off<<" "<<elapsed()<<" "<<compute<<" "<<maxCall<<" "<<peakBacklog;
            for(int j=0;j<18;j++)std::cout<<" "<<livechinese_stream_profile(j)-stats[j];
            std::cout<<"\n";
        }
        std::cout<<"STREAM "<<text<<"\n";
        std::cout<<"STREAM_PROFILE "<<mode<<" "<<i-3<<" "<<off<<" "
          <<std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-start).count()<<" "
          <<livechinese_stream_profile(5)-calls<<" "<<livechinese_stream_profile(14)-before<<"\n";
    }
    return 0;
}
