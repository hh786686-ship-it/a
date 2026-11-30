#include "qwen3_asr.h"
#include "core/qwen3_stream_model.h"
#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <vector>
extern "C" unsigned long lc_qwen3_greedy_calls();
extern "C" double lc_qwen3_decoder_stat(int);
int main(int argc,char**argv){
    if(argc<3)return 2;
    auto p=qwen3_asr_context_default_params();p.n_threads=4;p.use_gpu=false;p.flash_attn=false;
    std::unique_ptr<qwen3_asr_context,decltype(&qwen3_asr_free)>ctx(qwen3_asr_init_from_file(argv[1],p),qwen3_asr_free);
    if(!ctx)return 3;
    std::cout<<"Original model loaded\n";
    setenv("CRISP_AUDIO_WINDOWED_ATTN","1",1);
    setenv("LIVECHINESE_ACOUSTIC_CACHE","1",1);
    for(int index=2;index<argc;index++){
        std::ifstream f(argv[index],std::ios::binary|std::ios::ate);
        const auto bytes=f.tellg();
        if(bytes<=0||bytes%4||bytes>16000*12*4)return 4;
        std::vector<float>pcm(size_t(bytes)/4);
        f.seekg(0);if(!f.read(reinterpret_cast<char*>(pcm.data()),bytes))return 4;
        auto run=[&](bool optimized){
            setenv("LIVECHINESE_CRISP_GREEDY",optimized?"1":"0",1);
            setenv("LIVECHINESE_CRISP_TOKEN_CACHE",optimized?"1":"0",1);
            qwen3_asr_kv_reset(ctx.get());
            double before[7];for(int k=0;k<7;k++)before[k]=core_qwen3_stream_model::lc_stream_totals[k];
            bool success=false;
            auto begin=std::chrono::steady_clock::now();
            auto transcript=core_qwen3_stream_model::generate(ctx.get(),false,pcm,"language Chinese<asr_text>",32,&success);
            if(!success||transcript.empty())throw std::runtime_error("Empty or failed original stream");
            std::cout<<(optimized?"Fused":"Ordinary")<<" original decoder ms="<<std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-begin).count()<<"\n";
            std::cout<<"PROFILE "<<(optimized?"optimized":"baseline")<<" "<<index-2;
            for(int k=0;k<7;k++)std::cout<<" "<<core_qwen3_stream_model::lc_stream_totals[k]-before[k];
            std::cout<<"\n";
            return transcript;
        };
        auto ordinary=run(false);
        const auto before=lc_qwen3_greedy_calls();
        auto fused=run(true);
        const auto hits=lc_qwen3_greedy_calls()-before;
        std::cout<<"Fused vocabulary reductions executed: "<<hits<<"\n";
        if(!hits||ordinary!=fused){std::cerr<<"Original decoder transcript parity failed or no fused calls\n";return 5;}
        std::cout<<"PARITY "<<ordinary<<"\n";
    }
    return 0;
}
