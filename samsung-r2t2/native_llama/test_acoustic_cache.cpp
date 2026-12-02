#include "crisp_audio.h"
#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <vector>
extern "C" unsigned long lc_conv_cache_hits(crisp_audio_context*);
struct Result {int frames=0,dim=0;std::vector<float> values;};
static Result evaluate(crisp_audio_context*ctx,const std::vector<float>&pcm,int samples,bool cached){
    setenv("LIVECHINESE_INCREMENTAL_MEL",cached?"1":"0",1);
    setenv("LIVECHINESE_ACOUSTIC_GRAPH_CACHE",cached?"1":"0",1);
    setenv("LIVECHINESE_INCREMENTAL_CONV",cached?"1":"0",1);
    int nm=0,nt=0;
    std::unique_ptr<float,decltype(&std::free)> mel(crisp_audio_compute_mel(ctx,pcm.data(),samples,&nm,&nt),std::free);
    if(!mel)throw std::runtime_error("mel failed");
    Result r;
    std::unique_ptr<float,decltype(&std::free)> out(crisp_audio_encode(ctx,mel.get(),nm,nt,&r.frames,&r.dim),std::free);
    if(!out||r.frames<1||r.dim<1)throw std::runtime_error("encode failed");
    r.values.assign(out.get(),out.get()+size_t(r.frames)*r.dim);return r;
}
int main(int argc,char**argv){
    if(argc!=3)return 2;
    std::ifstream in(argv[2],std::ios::binary|std::ios::ate);
    auto len=in.tellg();if(len<32000*4||len>16000*12*4||len%4)return 3;
    std::vector<float>pcm(size_t(len)/4);in.seekg(0);
    if(!in.read(reinterpret_cast<char*>(pcm.data()),len))return 3;
    setenv("CRISP_AUDIO_WINDOWED_ATTN","1",1);
    auto p=crisp_audio_params_default();p.n_threads=4;p.use_gpu=false;
    p.tensor_prefix="audio.";p.meta_prefix="qwen3asr.audio.";
    std::unique_ptr<crisp_audio_context,decltype(&crisp_audio_free)>ctx(crisp_audio_init_from_file(argv[1],&p),crisp_audio_free);
    if(!ctx)return 4;
    double max_error=0;
    for(int n:{16000,24000,32000,32000,int(pcm.size()),int(pcm.size())}){
        auto original=evaluate(ctx.get(),pcm,n,false);
        auto cached=evaluate(ctx.get(),pcm,n,true);
        if(original.frames!=cached.frames||original.dim!=cached.dim)return 5;
        for(size_t j=0;j<original.values.size();j++){
            float a=original.values[j],b=cached.values[j];
            if(!std::isfinite(a)||!std::isfinite(b))return 6;
            max_error=std::max(max_error,double(std::fabs(a-b)));
            if(std::fabs(a-b)>0.005f+0.0001f*std::fabs(a)){
                std::cerr<<"Acoustic parity failed at sample "<<n<<" index "<<j<<": "<<a<<" "<<b<<"\n";return 7;
            }
        }
    }
    auto hits=lc_conv_cache_hits(ctx.get());
    std::cout<<"Acoustic cache parity passed: maximum absolute error "<<max_error<<"; unchanged CNN chunks reused "<<hits<<"\n";
    return hits?0:8;
}
