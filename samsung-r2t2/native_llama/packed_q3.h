#pragma once
#include <cstdint>
#include <cmath>
#if defined(__aarch64__) && defined(__ARM_NEON)
#include <arm_neon.h>
#endif
// GGML Q3_K: 256 weights per 110 bytes. No expanded weight matrix.
namespace lc_q3 {
inline float half(uint16_t h){
    const int e=(h>>10)&31,m=h&1023;
    const float v=e==0?std::ldexp(float(m),-24):e==31?(m?NAN:INFINITY):std::ldexp(float(1024+m),e-25);
    return h&0x8000?-v:v;
}
inline int scale(const uint8_t*b,int g){
    return int(((b[96+g%8]>>(4*(g/8)))&15)|(((b[104+g%4]>>(2*(g/4)))&3)<<4))-32;
}
inline float dot(const uint8_t*row,const float*x,int k){
    float sum=0;
    for(int base=0;base<k;base+=256,row+=110){
        const float d=half(uint16_t(row[108])|(uint16_t(row[109])<<8));
#if defined(__aarch64__) && defined(__ARM_NEON)
        float32x4_t acc=vdupq_n_f32(0);
        for(int g=0;g<16;g++){
            const int i=g*16;
            const uint8x16_t ql=vandq_u8(vshlq_u8(vld1q_u8(row+32+(i/128)*32+i%32),vdupq_n_s8(-2*((i/32)%4))),vdupq_n_u8(3));
            const uint8x16_t qh=vandq_u8(vshlq_u8(vld1q_u8(row+i%32),vdupq_n_s8(-(i/32))),vdupq_n_u8(1));
            const int8x16_t q=vreinterpretq_s8_u8(vsubq_u8(ql,vshlq_n_u8(veorq_u8(qh,vdupq_n_u8(1)),2)));
            const int16x8_t lo=vmovl_s8(vget_low_s8(q)),hi=vmovl_s8(vget_high_s8(q));
            const float s=d*scale(row,g);
            const float* a=x+base+i;
            const float32x4_t p0=vcvtq_f32_s32(vmovl_s16(vget_low_s16(lo)));
            const float32x4_t p1=vcvtq_f32_s32(vmovl_s16(vget_high_s16(lo)));
            const float32x4_t p2=vcvtq_f32_s32(vmovl_s16(vget_low_s16(hi)));
            const float32x4_t p3=vcvtq_f32_s32(vmovl_s16(vget_high_s16(hi)));
            float32x4_t t=vmulq_f32(p0,vld1q_f32(a));
            t=vfmaq_f32(t,p1,vld1q_f32(a+4));t=vfmaq_f32(t,p2,vld1q_f32(a+8));t=vfmaq_f32(t,p3,vld1q_f32(a+12));
            acc=vfmaq_n_f32(acc,t,s);
        }
        sum+=vaddvq_f32(acc);
#else
        for(int g=0;g<16;g++){
            float subtotal=0;
            for(int j=0;j<16;j++){
                const int i=g*16+j;
                const int ql=(row[32+(i/128)*32+i%32]>>(2*((i/32)%4)))&3;
                const int qh=(row[i%32]>>(i/32))&1;
                subtotal+=x[base+i]*(ql-4*(1-qh));
            }
            sum+=subtotal*(d*scale(row,g));
        }
#endif
    }
    return sum;
}
}
