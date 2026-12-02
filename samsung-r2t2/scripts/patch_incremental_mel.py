#!/usr/bin/env python3
"""Incremental raw log-mel cache for the original Q3 audio tower.
Recompute right-edge reflect padding and reapply the global normalization
to ALL raw frames, so changes in max energy do not corrupt old frames.
"""
import pathlib,sys
p=pathlib.Path(sys.argv[1])/"crisp_audio/src/audio_tower.cpp"
s=p.read_text()
anchor="struct crisp_audio_context {"
assert s.count(anchor)==1
s=s.replace(anchor,anchor+"""
    std::vector<float> lc_raw_pcm, lc_raw_mel, lc_hann, lc_filter;
    int lc_raw_frames = 0;
""")
old="""    std::vector<float> hann, filt;
    mel_read_f32(ctx->w.mel_window, hann);  // 1-D (usually F32) — safe either way
    mel_read_f32(ctx->w.mel_filters, filt); // 2-D — quantized on q4_k/q8_0 GGUFs"""
assert s.count(old)==1
s=s.replace(old,"""    auto &hann=ctx->lc_hann, &filt=ctx->lc_filter;
    if(hann.empty())mel_read_f32(ctx->w.mel_window, hann);
    if(filt.empty())mel_read_f32(ctx->w.mel_filters, filt);""")
old="""    auto mel = core_mel::compute(samples, n_samples, hann.data(), n_fft, filt.data(), n_freqs, crisp_audio_fft_wrapper,
                                 p, T_ret);"""
assert s.count(old)==1
s=s.replace(old,"""    std::vector<float> mel;
    const char* incremental=getenv("LIVECHINESE_INCREMENTAL_MEL");
    if(incremental && *incremental=='1' && n_samples>=n_fft && hop>0){
        p.norm=core_mel::Normalization::None;p.layout=core_mel::Layout::TimeMels;
        int keep=0;
        const int prev=int(ctx->lc_raw_pcm.size());
        if(prev>0 && n_samples>=prev && std::memcmp(samples,ctx->lc_raw_pcm.data(),size_t(prev)*4)==0){
            // Only retain frames whose entire analysis window was inside the old PCM.
            keep=std::min(ctx->lc_raw_frames,std::max(0,(prev-n_fft/2)/hop+1));
        }
        const int overlap=(n_fft/2+hop-1)/hop;
        const int start=std::max(0,keep-overlap);
        int tail_frames=0;
        auto tail=core_mel::compute(samples+start*hop,n_samples-start*hop,hann.data(),n_fft,filt.data(),n_freqs,crisp_audio_fft_wrapper,p,tail_frames);
        const int skip=keep-start;
        if(tail_frames>=skip && start+tail_frames==n_samples/hop){
            std::vector<float> raw;
            raw.reserve(size_t(start+tail_frames)*n_mels);
            raw.insert(raw.end(),ctx->lc_raw_mel.begin(),ctx->lc_raw_mel.begin()+size_t(keep)*n_mels);
            raw.insert(raw.end(),tail.begin()+size_t(skip)*n_mels,tail.end());
            T_ret=start+tail_frames;
            ctx->lc_raw_pcm.assign(samples,samples+n_samples);
            ctx->lc_raw_mel=raw;ctx->lc_raw_frames=T_ret;
            float mx=-1e30f;for(float v:raw)if(v>mx)mx=v;
            const float floor=mx-8.f;
            mel.resize(raw.size());
            for(int t=0;t<T_ret;t++)for(int m=0;m<n_mels;m++)
                mel[size_t(m)*T_ret+t]=(std::max(raw[size_t(t)*n_mels+m],floor)+4.f)/4.f;
        }
    }
    if(mel.empty()){
        ctx->lc_raw_pcm.clear();ctx->lc_raw_mel.clear();ctx->lc_raw_frames=0;
        p.norm=core_mel::Normalization::GlobalClipMax;p.layout=core_mel::Layout::MelsTime;
        mel=core_mel::compute(samples,n_samples,hann.data(),n_fft,filt.data(),n_freqs,crisp_audio_fft_wrapper,p,T_ret);
    }""")
p.write_text(s)
