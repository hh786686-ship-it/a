#include "qwen3_asr.h"
#include "core/lc_q3_prefill.h"
#include <cmath>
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
extern "C" unsigned long lc_audio_q3_calls();
int main(int argc,char**argv){
    if(argc<3)return 2;
#if defined(__aarch64__) && defined(__linux__)
    if(lc_prefill::supported()){
        // Compare the exact packed-weight tile against GGML on deterministic
        // nontrivial signed scales, all high-mask bits and four activation rows.
        constexpr int nb=8,k=nb*256;
        lc_prefill::Q3 w[nb]; lc_prefill::Q8 q[8*nb];
        uint32_t state=1234567;
        auto rng=[&](){state=state*1664525u+1013904223u;return state;};
        for(int trial=0;trial<80;trial++){
            for(auto& b:w){for(auto& v:b.h)v=rng()>>24;for(auto& v:b.q)v=rng()>>24;for(auto& v:b.scales)v=rng()>>24;b.d=ggml_fp32_to_fp16(0.001f+0.0001f*(rng()%20));}
            for(auto& b:q){b.d=0.001f+0.0001f*(rng()%20);for(auto& v:b.q)v=int(rng()%255)-127;for(auto& v:b.sums)v=0;}
            float out[8];lc_prefill::tile(w,q,nb,8,out);
            const auto* tr=ggml_get_type_traits_cpu(GGML_TYPE_Q3_K);
            for(int t=0;t<8;t++){float ref=0;tr->vec_dot(k,&ref,0,w,0,q+t*nb,0,1);if(std::abs(out[t]-ref)>0.0001f*(1+std::abs(ref)))return 6;}
        }
        std::cout<<"640 batched Q3 dot comparisons passed\n";
    }
#endif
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
            setenv("LIVECHINESE_Q3_BATCH_PREFILL",optimized?"1":"0",1);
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
        const auto batch_before=lc_qwen3_decoder_stat(7);
        auto fused=run(true);
        setenv("LIVECHINESE_Q3_PREFILL_TILE8","1",1);
        setenv("LIVECHINESE_Q3_ENCODER_BATCH","1",1);
        setenv("LIVECHINESE_ACOUSTIC_CACHE","0",1);
        const auto enc_before=lc_audio_q3_calls();
        auto wide=run(true);
        setenv("LIVECHINESE_LAST_FFN","1",1);
        setenv("LIVECHINESE_NATIVE_GQA","1",1);
        const double prune_before=lc_qwen3_decoder_stat(8),gqa_before=lc_qwen3_decoder_stat(9);
        auto pruned=run(true);
        unsetenv("LIVECHINESE_LAST_FFN");unsetenv("LIVECHINESE_NATIVE_GQA");
        if(pruned!=ordinary||lc_qwen3_decoder_stat(8)<=prune_before||lc_qwen3_decoder_stat(9)<=gqa_before)return 8;
        std::cout<<"Encoder batched Q3 nodes executed: "<<lc_audio_q3_calls()-enc_before<<"\n";
        unsetenv("LIVECHINESE_Q3_PREFILL_TILE8");
        unsetenv("LIVECHINESE_Q3_ENCODER_BATCH");
        setenv("LIVECHINESE_ACOUSTIC_CACHE","1",1);
        if(wide!=ordinary)return 7;
        const auto hits=lc_qwen3_greedy_calls()-before;
        std::cout<<"Fused vocabulary reductions executed: "<<hits<<"\n";
        std::cout<<"Batched Q3 prefill nodes executed: "<<lc_qwen3_decoder_stat(7)-batch_before<<"\n";
        if(!hits||(lc_prefill::supported()&&lc_qwen3_decoder_stat(7)==batch_before)||ordinary!=fused){std::cerr<<"Original decoder transcript parity failed or no fused calls\n";return 5;}
        std::cout<<"PARITY "<<ordinary<<"\n";
    }
    return 0;
}
