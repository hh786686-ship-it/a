#include "crisp_audio.h"
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <vector>
#include <cstdint>
#include <memory>
int main(int argc,char **argv) {
    if(argc!=4) {std::fprintf(stderr,"usage: encoder model.gguf pcm-f32le output.bin\n");return 2;}
    std::ifstream in(argv[2],std::ios::binary|std::ios::ate);
    const auto len=in.tellg(); if(len<=0 || len%4!=0 || len>16000*4*60) return 3;
    std::vector<float> pcm(size_t(len)/4); in.seekg(0);
    if(!in.read(reinterpret_cast<char*>(pcm.data()),len)) return 3;
    setenv("CRISP_AUDIO_WINDOWED_ATTN","1",1);
    auto p=crisp_audio_params_default(); p.n_threads=4;p.use_gpu=false;p.tensor_prefix="audio.";p.meta_prefix="qwen3asr.audio.";
    std::unique_ptr<crisp_audio_context,decltype(&crisp_audio_free)> ctx(crisp_audio_init_from_file(argv[1],&p),crisp_audio_free);
    if(!ctx) return 4;
    int nm=0,nt=0,frames=0,dim=0;
    std::unique_ptr<float,decltype(&std::free)> mel(crisp_audio_compute_mel(ctx.get(),pcm.data(),int(pcm.size()),&nm,&nt),std::free);
    if(!mel) return 5;
    std::unique_ptr<float,decltype(&std::free)> e(crisp_audio_encode(ctx.get(),mel.get(),nm,nt,&frames,&dim),std::free);
    if(!e || frames<=0 || dim<=0) return 6;
    std::ofstream out(argv[3],std::ios::binary);
    const int32_t header[]={frames,dim};
    out.write(reinterpret_cast<const char*>(header),sizeof(header));
    out.write(reinterpret_cast<const char*>(e.get()),size_t(frames)*dim*sizeof(float));
    return out?0:7;
}
