#!/usr/bin/env python3
"""Vectorize across independent mel bands, preserving accumulation order
and double precision within every band. Only AArch64 FreqsMels path."""
import pathlib,sys
root=pathlib.Path(sys.argv[1])
p=root/"src/core/mel.cpp"
s=p.read_text()
old="""    if (p.matmul == MatmulPrecision::Double) {
        do_matmul(double{0});
    } else {"""
assert s.count(old)==1
s=s.replace(old,"""    if (p.matmul == MatmulPrecision::Double) {
#if defined(__aarch64__) && defined(__ARM_NEON)
        const char* simd=std::getenv("LIVECHINESE_SIMD_MEL");
        if(simd&&*simd=='1'&&p.fb_layout==FbLayout::FreqsMels){
            for(int t=0;t<T;t++){
                const float*pp=power.data()+size_t(t)*n_freqs;
                float*mp=mel_tn.data()+size_t(t)*nmels;
                int m=0;
                for(;m+4<=nmels;m+=4){
                    float64x2_t lo=vdupq_n_f64(0),hi=vdupq_n_f64(0);
                    for(int k=0;k<n_freqs;k++){
                        auto f=vld1q_f32(mel_fb+size_t(k)*nmels+m);
                        lo=vaddq_f64(lo,vmulq_n_f64(vcvt_f64_f32(vget_low_f32(f)),double(pp[k])));
                        hi=vaddq_f64(hi,vmulq_n_f64(vcvt_f64_f32(vget_high_f32(f)),double(pp[k])));
                    }
                    vst1q_f32(mp+m,vcombine_f32(vcvt_f32_f64(lo),vcvt_f32_f64(hi)));
                }
                for(;m<nmels;m++){
                    double acc=0;
                    for(int k=0;k<n_freqs;k++)acc+=double(pp[k])*double(mel_fb[size_t(k)*nmels+m]);
                    mp[m]=float(acc);
                }
            }
        }else
#endif
        do_matmul(double{0});
    } else {""")
p.write_text("#include <cstdlib>\n#if defined(__aarch64__) && defined(__ARM_NEON)\n#include <arm_neon.h>\n#endif\n"+s)
