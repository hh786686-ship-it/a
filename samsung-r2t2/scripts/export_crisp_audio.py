#!/usr/bin/env python3
"""Expose the original audio-only context without loading a second decoder."""
import pathlib,sys
p=pathlib.Path(sys.argv[1])/"src/qwen3_asr.cpp"
with p.open("a") as f:
    f.write(r'''
extern "C" __attribute__((visibility("default"))) void* lc_audio_open(const char* path,int threads) {
    auto p=crisp_audio_params_default();
    p.n_threads=threads; p.use_gpu=false; p.tensor_prefix="audio.";p.meta_prefix="qwen3asr.audio.";
    return crisp_audio_init_from_file(path,&p);
}
extern "C" __attribute__((visibility("default"))) float* lc_audio_encode(void* handle,const float* pcm,int samples,int* frames,int* dim) {
    auto *ctx=static_cast<crisp_audio_context*>(handle);
    int nm=0,nt=0;
    float* mel=crisp_audio_compute_mel(ctx,pcm,samples,&nm,&nt);
    if(!mel)return nullptr;
    float* out=crisp_audio_encode(ctx,mel,nm,nt,frames,dim);
    free(mel);return out;
}
extern "C" __attribute__((visibility("default"))) void lc_audio_free(void* p) {
    crisp_audio_free(static_cast<crisp_audio_context*>(p));
}
''')
