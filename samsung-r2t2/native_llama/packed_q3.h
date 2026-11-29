#pragma once
#include <cstdint>
#include <cstddef>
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
inline void prefetch_row(const uint8_t*row,int remaining){
#if defined(__GNUC__) || defined(__clang__)
    if(remaining>4)__builtin_prefetch(row+440,0,1);
#endif
}
inline float dot(const uint8_t*row,const float*x,int k){
    float sum=0;
    for(int base=0;base<k;base+=256,row+=110){
        prefetch_row(row,(k-base)/256);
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

// Four-output tile: reuse each 256-value activation block while it is hot.
inline void dot4(const uint8_t*rows,size_t row_stride,const float*x,int k,float*out){
    float a=0,b=0,c=0,d=0;
    for(int off=0;off<k;off+=256){
        const auto*w=rows+size_t(off/256)*110;
        prefetch_row(w,(k-off)/256);
        a+=dot(w,x+off,256);
        b+=dot(w+row_stride,x+off,256);
        c+=dot(w+2*row_stride,x+off,256);
        d+=dot(w+3*row_stride,x+off,256);
    }
    out[0]=a;out[1]=b;out[2]=c;out[3]=d;
}
// Optional activation quantization; original Q3 weight bytes remain unchanged.
struct Activation16 { int8_t q[16]; float d; };
inline void quantize(const float*x,Activation16*out,int k){
    for(int i=0;i<k/16;i++){
        float a=0;for(int j=0;j<16;j++)a=std::fmax(a,std::fabs(x[i*16+j]));
        out[i].d=a/127.f;
        for(int j=0;j<16;j++)out[i].q[j]=a?int8_t(std::lround(x[i*16+j]/a*127.f)):0;
    }
}
inline int code(const uint8_t*row,int i){
    return ((row[32+(i/128)*32+i%32]>>(2*((i/32)%4)))&3)-4*(1-((row[i%32]>>(i/32))&1));
}
inline float dot_sdot(const uint8_t*row,const Activation16*x,int k){
    float sum=0;
    for(int base=0;base<k/256;base++,row+=110){
        prefetch_row(row,k/256-base);
        float d=half(uint16_t(row[108])|(uint16_t(row[109])<<8));
        for(int g=0;g<16;g++){
            int i=g*16;const auto&a=x[base*16+g];int total=0;
#if defined(__aarch64__) && defined(__ARM_FEATURE_DOTPROD)
            const uint8x16_t ql=vandq_u8(vshlq_u8(vld1q_u8(row+32+(i/128)*32+i%32),vdupq_n_s8(-2*((i/32)%4))),vdupq_n_u8(3));
            const uint8x16_t qh=vandq_u8(vshlq_u8(vld1q_u8(row+i%32),vdupq_n_s8(-(i/32))),vdupq_n_u8(1));
            const int8x16_t q=vreinterpretq_s8_u8(vsubq_u8(ql,vshlq_n_u8(veorq_u8(qh,vdupq_n_u8(1)),2)));
            int32x4_t accum=vdupq_n_s32(0);
            const int8x16_t act=vld1q_s8(a.q);
#if defined(__clang__) || defined(__GNUC__)
            asm("sdot %0.4s, %1.16b, %2.16b" : "+w"(accum) : "w"(q), "w"(act));
#else
            accum=vdotq_s32(accum,q,act);
#endif
            total=vaddvq_s32(accum);
#else
            for(int j=0;j<16;j++)total+=code(row,i+j)*a.q[j];
#endif
            sum+=float(total)*(d*scale(row,g)*a.d);
        }
    }
    return sum;
}
// Unpack only a 16-weight panel once, then reuse it across input rows.
inline void panel_dot(const uint8_t*row,const float*x,float*y,int k,int m,int stride){
    for(int t=0;t<m;t++)y[t*stride]=0;
    for(int base=0;base<k;base+=256,row+=110){
        const float d=half(uint16_t(row[108])|(uint16_t(row[109])<<8));
        for(int g=0;g<16;g++){
            const float s=d*scale(row,g);
#if defined(__aarch64__) && defined(__ARM_NEON)
            const int i=g*16;
            const uint8x16_t lo=vandq_u8(vshlq_u8(vld1q_u8(row+32+(i/128)*32+i%32),vdupq_n_s8(-2*((i/32)%4))),vdupq_n_u8(3));
            const uint8x16_t hi=vandq_u8(vshlq_u8(vld1q_u8(row+i%32),vdupq_n_s8(-(i/32))),vdupq_n_u8(1));
            const int8x16_t q=vreinterpretq_s8_u8(vsubq_u8(lo,vshlq_n_u8(veorq_u8(hi,vdupq_n_u8(1)),2)));
            const int16x8_t q0=vmovl_s8(vget_low_s8(q)),q1=vmovl_s8(vget_high_s8(q));
            const float32x4_t f0=vcvtq_f32_s32(vmovl_s16(vget_low_s16(q0)));
            const float32x4_t f1=vcvtq_f32_s32(vmovl_s16(vget_high_s16(q0)));
            const float32x4_t f2=vcvtq_f32_s32(vmovl_s16(vget_low_s16(q1)));
            const float32x4_t f3=vcvtq_f32_s32(vmovl_s16(vget_high_s16(q1)));
            for(int t=0;t<m;t++){
                const float*a=x+size_t(t)*k+base+i;
                auto v=vmulq_f32(f0,vld1q_f32(a));
                v=vfmaq_f32(v,f1,vld1q_f32(a+4));
                v=vfmaq_f32(v,f2,vld1q_f32(a+8));
                v=vfmaq_f32(v,f3,vld1q_f32(a+12));
                y[size_t(t)*stride]+=vaddvq_f32(v)*s;
            }
#else
            alignas(16) int8_t q[16];
            for(int j=0;j<16;j++)q[j]=int8_t(code(row,g*16+j));
            for(int t=0;t<m;t++){
                const float*a=x+size_t(t)*k+base+16*g;
                float acc=0;for(int j=0;j<16;j++)acc+=a[j]*q[j];
                y[size_t(t)*stride]+=acc*s;
            }
#endif
        }
    }
}
 // Lossless in-memory repacking: each original 110-byte block becomes a
 // cache-line-aligned 128-byte block with its 16 signed scales predecoded.
 struct alignas(64) RepackedBlock {
    uint8_t original[110];
    int8_t scales[16];
    uint8_t padding[2];
 };
 static_assert(sizeof(RepackedBlock)==128,"Q3 block packing");
 inline void repack(const uint8_t*src,RepackedBlock*dst,int blocks){
    for(int b=0;b<blocks;b++){
        for(int i=0;i<110;i++)dst[b].original[i]=src[b*110+i];
        for(int g=0;g<16;g++)dst[b].scales[g]=int8_t(scale(src+b*110,g));
        dst[b].padding[0]=dst[b].padding[1]=0;
    }
 }
 inline float repacked_dot(const RepackedBlock*blocks,const float*x,int k){
    float sum=0;
    for(int b=0;b<k/256;b++){
        const auto*row=blocks[b].original;
        const float d=half(uint16_t(row[108])|(uint16_t(row[109])<<8));
#if defined(__aarch64__) && defined(__ARM_NEON)
        float32x4_t acc=vdupq_n_f32(0);
        for(int g=0;g<16;g++){
            int i=g*16;
            auto lo=vandq_u8(vshlq_u8(vld1q_u8(row+32+(i/128)*32+i%32),vdupq_n_s8(-2*((i/32)%4))),vdupq_n_u8(3));
            auto hi=vandq_u8(vshlq_u8(vld1q_u8(row+i%32),vdupq_n_s8(-(i/32))),vdupq_n_u8(1));
            auto q=vreinterpretq_s8_u8(vsubq_u8(lo,vshlq_n_u8(veorq_u8(hi,vdupq_n_u8(1)),2)));
            auto q0=vmovl_s8(vget_low_s8(q)),q1=vmovl_s8(vget_high_s8(q));
            const float*a=x+size_t(b)*256+i;
            auto v=vmulq_f32(vcvtq_f32_s32(vmovl_s16(vget_low_s16(q0))),vld1q_f32(a));
            v=vfmaq_f32(v,vcvtq_f32_s32(vmovl_s16(vget_high_s16(q0))),vld1q_f32(a+4));
            v=vfmaq_f32(v,vcvtq_f32_s32(vmovl_s16(vget_low_s16(q1))),vld1q_f32(a+8));
            v=vfmaq_f32(v,vcvtq_f32_s32(vmovl_s16(vget_high_s16(q1))),vld1q_f32(a+12));
            acc=vfmaq_n_f32(acc,v,d*blocks[b].scales[g]);
        }
        sum+=vaddvq_f32(acc);
#else
        for(int g=0;g<16;g++){
            float subtotal=0;
            for(int j=0;j<16;j++)subtotal+=x[size_t(b)*256+g*16+j]*code(row,g*16+j);
            sum+=subtotal*(d*blocks[b].scales[g]);
        }
#endif
    }
    return sum;
 }

}
