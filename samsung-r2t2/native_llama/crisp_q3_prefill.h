#pragma once
#include "ggml.h"
#include "ggml-backend.h"
#include "ggml-cpu.h"
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cmath>
#include <cstring>
#include <cstdlib>
#include <vector>
#if defined(__aarch64__) && defined(__linux__)
#include <arm_neon.h>
#include <sys/auxv.h>
#include <asm/hwcap.h>
#endif
namespace lc_prefill {
// Preserve original Q3_K values. Quantize activation with GGML's Q8_K routine.
struct Q3 { uint8_t h[32],q[64],scales[12]; ggml_fp16_t d; };
struct Q8 { float d; int8_t q[256]; int16_t sums[16]; };
static_assert(sizeof(Q3)==110 && sizeof(Q8)==292,"K-block layout");
inline thread_local bool enabled=false;
inline thread_local unsigned planned=0,executed=0;
inline thread_local bool wide=false;
inline thread_local bool audio=false;
inline std::atomic<unsigned long> audio_calls{0}, decoder_calls{0}, block_calls{0}, folded_calls{0}, last_query_calls{0}, cache_hit_frames{0}, cache_total_frames{0}, cache_window_frames{0};
inline thread_local bool last_query_only=false;
inline std::atomic<unsigned long> gpu_audio_matmuls{0}, gpu_decoder_matmuls{0}, lane_calls{0}, q8_audio_calls{0};
inline bool lane_enabled(){const char* e=std::getenv("LIVECHINESE_Q3_LANE");return e&&*e=='1';}
inline bool fold_enabled(){const char*e=std::getenv("LIVECHINESE_Q3_FOLD_SCALE");return e&&*e=='1';}
inline bool supported(){
#if defined(__aarch64__) && defined(__linux__) && defined(HWCAP_ASIMDDP)
    return (getauxval(AT_HWCAP)&HWCAP_ASIMDDP)!=0;
#else
    return false;
#endif
}
#if defined(__aarch64__) && defined(__linux__)
inline int32x4_t dot(int8x16_t a,int8x16_t b){
    int32x4_t v=vdupq_n_s32(0);
    asm volatile(".arch_extension dotprod\n\tsdot %0.4s, %1.16b, %2.16b":"+w"(v):"w"(a),"w"(b));
    return v;
}
inline int32x4_t dot_acc(int32x4_t v,int8x16_t a,int8x16_t b){
    asm volatile(".arch_extension dotprod\n\tsdot %0.4s, %1.16b, %2.16b":"+w"(v):"w"(a),"w"(b));
    return v;
}
template<int N,bool Fold=false> inline void tile_impl(const Q3* w,const Q8* q,int nb,float* out){
    for(int t=0;t<N;t++)out[t]=0;
    for(int b=0;b<nb;b++){
        if(b+4<nb)__builtin_prefetch(w+b+4,0,1);
        uint32_t s[4]={};std::memcpy(s,w[b].scales,12);const uint32_t hi=s[2];
        s[2]=((s[0]>>4)&0x0f0f0f0f)|(((hi>>4)&0x03030303)<<4);
        s[3]=((s[1]>>4)&0x0f0f0f0f)|(((hi>>6)&0x03030303)<<4);
        s[0]=(s[0]&0x0f0f0f0f)|((hi&0x03030303)<<4);
        s[1]=(s[1]&0x0f0f0f0f)|(((hi>>2)&0x03030303)<<4);
        const auto* sc=reinterpret_cast<const uint8_t*>(s);
        int32x4_t acc[N];for(int t=0;t<N;t++)acc[t]=vdupq_n_s32(0);
        for(int g=0;g<8;g++){
            const auto mask=vdupq_n_u8(uint8_t(1u<<g));
            const auto shift=vdupq_n_s8(int8_t(-2*(g%4)));
            for(int h=0;h<2;h++){
                const auto low=vandq_u8(vshlq_u8(vld1q_u8(w[b].q+32*(g/4)+16*h),shift),vdupq_n_u8(3));
                const auto neg=vandq_u8(vceqq_u8(vandq_u8(vld1q_u8(w[b].h+16*h),mask),vdupq_n_u8(0)),vdupq_n_u8(4));
                const auto a=vreinterpretq_s8_u8(vsubq_u8(low,neg));
                const int scale=int(sc[g*2+h])-32;
                if constexpr(Fold){
                    // Q3 code [-4,3] times signed scale [-32,31].
                    // Only scale -32 can yield +128. Use original exact
                    // int32 multiply for that entire group, never saturate.
                    if(scale!=-32){
                        const auto scaled=vmulq_s8(a,vdupq_n_s8(int8_t(scale)));
                        for(int t=0;t<N;t++)acc[t]=dot_acc(acc[t],scaled,vld1q_s8(q[t*nb+b].q+32*g+16*h));
                    }else for(int t=0;t<N;t++)acc[t]=vmlaq_n_s32(acc[t],dot(a,vld1q_s8(q[t*nb+b].q+32*g+16*h)),scale);
                }else for(int t=0;t<N;t++)acc[t]=vmlaq_n_s32(acc[t],dot(a,vld1q_s8(q[t*nb+b].q+32*g+16*h)),scale);
            }
        }
        const float d=ggml_fp16_to_fp32(w[b].d);
        for(int t=0;t<N;t++)out[t]+=(d*q[t*nb+b].d)*vaddvq_s32(acc[t]);
    }
}
template<bool Fold=false> inline void tile(const Q3*w,const Q8*q,int nb,int count,float*out){
    switch(count){
    case 8:tile_impl<8,Fold>(w,q,nb,out);break;case 7:tile_impl<7,Fold>(w,q,nb,out);break;
    case 6:tile_impl<6,Fold>(w,q,nb,out);break;case 5:tile_impl<5,Fold>(w,q,nb,out);break;
    case 4:tile_impl<4,Fold>(w,q,nb,out);break;case 3:tile_impl<3,Fold>(w,q,nb,out);break;
    case 2:tile_impl<2,Fold>(w,q,nb,out);break;case 1:tile_impl<1,Fold>(w,q,nb,out);break;
    }
}
// Decode each weight block once per output row rather than once for each
// activation tile. Keep the exact original per-token, per-block sum order.
inline void row_block_reuse(const Q3*w,const Q8*q,int nb,int tokens,float*out){
    std::fill(out,out+tokens,0.0f);
    for(int b=0;b<nb;b++){
        if(b+4<nb)__builtin_prefetch(w+b+4,0,1);
        uint32_t s[4]={};std::memcpy(s,w[b].scales,12);const uint32_t hi=s[2];
        s[2]=((s[0]>>4)&0x0f0f0f0f)|(((hi>>4)&0x03030303)<<4);
        s[3]=((s[1]>>4)&0x0f0f0f0f)|(((hi>>6)&0x03030303)<<4);
        s[0]=(s[0]&0x0f0f0f0f)|((hi&0x03030303)<<4);
        s[1]=(s[1]&0x0f0f0f0f)|(((hi>>2)&0x03030303)<<4);
        const auto* sc=reinterpret_cast<const uint8_t*>(s);
        int8x16_t unpacked[16];int scales[16];
        for(int g=0;g<8;g++){
            const auto mask=vdupq_n_u8(uint8_t(1u<<g));
            const auto shift=vdupq_n_s8(int8_t(-2*(g%4)));
            for(int h=0;h<2;h++){
                const auto low=vandq_u8(vshlq_u8(vld1q_u8(w[b].q+32*(g/4)+16*h),shift),vdupq_n_u8(3));
                const auto neg=vandq_u8(vceqq_u8(vandq_u8(vld1q_u8(w[b].h+16*h),mask),vdupq_n_u8(0)),vdupq_n_u8(4));
                unpacked[g*2+h]=vreinterpretq_s8_u8(vsubq_u8(low,neg));
                scales[g*2+h]=int(sc[g*2+h])-32;
            }
        }
        const float d=ggml_fp16_to_fp32(w[b].d);
        for(int t=0;t<tokens;t+=8){
            const int n=std::min(8,tokens-t);
            int32x4_t acc[8];for(int j=0;j<n;j++)acc[j]=vdupq_n_s32(0);
            for(int g=0;g<16;g++){
                for(int j=0;j<n;j++)
                    acc[j]=vmlaq_n_s32(acc[j],dot(unpacked[g],vld1q_s8(q[(t+j)*nb+b].q+16*g)),scales[g]);
            }
            for(int j=0;j<n;j++)out[t+j]+=(d*q[(t+j)*nb+b].d)*vaddvq_s32(acc[j]);
        }
    }
}
// Four independent activation tokens per dot-product vector. Transpose Q8
// activations once per projection instead of reducing each token separately.
template<int Lane> inline int32x4_t dot_lane(int32x4_t a,int8x16_t x,int8x16_t w){
    if constexpr(Lane==0)asm volatile(".arch_extension dotprod\n\tsdot %0.4s, %1.16b, %2.4b[0]":"+w"(a):"w"(x),"w"(w));
    if constexpr(Lane==1)asm volatile(".arch_extension dotprod\n\tsdot %0.4s, %1.16b, %2.4b[1]":"+w"(a):"w"(x),"w"(w));
    if constexpr(Lane==2)asm volatile(".arch_extension dotprod\n\tsdot %0.4s, %1.16b, %2.4b[2]":"+w"(a):"w"(x),"w"(w));
    if constexpr(Lane==3)asm volatile(".arch_extension dotprod\n\tsdot %0.4s, %1.16b, %2.4b[3]":"+w"(a):"w"(x),"w"(w));
    return a;
}
inline int32x4_t dot_group(int32x4_t a,const int8_t* packed,int8x16_t w){
    a=dot_lane<0>(a,vld1q_s8(packed),w);
    a=dot_lane<1>(a,vld1q_s8(packed+16),w);
    a=dot_lane<2>(a,vld1q_s8(packed+32),w);
    return dot_lane<3>(a,vld1q_s8(packed+48),w);
}
inline void pack4(const int8_t* const q[4],int n,int8_t* out){
    for(int g=0;g<n/4;g++)for(int t=0;t<4;t++)
        if(q[t])std::memcpy(out+16*g+4*t,q[t]+4*g,4);
        else std::memset(out+16*g+4*t,0,4);
}
inline void lane_row(const Q3*w,const Q8*q,const int8_t*pack,int nb,int tokens,float*out){
    const int tiles=(tokens+3)/4;
    std::fill(out,out+tokens,0.0f);
    for(int b=0;b<nb;b++){
        uint32_t s[4]={};std::memcpy(s,w[b].scales,12);const uint32_t hi=s[2];
        s[2]=((s[0]>>4)&0x0f0f0f0f)|(((hi>>4)&0x03030303)<<4);
        s[3]=((s[1]>>4)&0x0f0f0f0f)|(((hi>>6)&0x03030303)<<4);
        s[0]=(s[0]&0x0f0f0f0f)|((hi&0x03030303)<<4);
        s[1]=(s[1]&0x0f0f0f0f)|(((hi>>2)&0x03030303)<<4);
        const auto*sc=reinterpret_cast<const uint8_t*>(s);
        int8x16_t weight[16];int scale[16];
        for(int g=0;g<8;g++)for(int h=0;h<2;h++){
            const auto low=vandq_u8(vshlq_u8(vld1q_u8(w[b].q+32*(g/4)+16*h),vdupq_n_s8(int8_t(-2*(g%4)))),vdupq_n_u8(3));
            const auto neg=vandq_u8(vceqq_u8(vandq_u8(vld1q_u8(w[b].h+16*h),vdupq_n_u8(uint8_t(1u<<g))),vdupq_n_u8(0)),vdupq_n_u8(4));
            weight[g*2+h]=vreinterpretq_s8_u8(vsubq_u8(low,neg));scale[g*2+h]=int(sc[g*2+h])-32;
        }
        const float d=ggml_fp16_to_fp32(w[b].d);
        for(int t=0;t<tiles;t++){
            int32x4_t a=vdupq_n_s32(0);
            const auto* p=pack+(size_t(b)*tiles+t)*1024;
            for(int g=0;g<16;g++)a=vmlaq_n_s32(a,dot_group(vdupq_n_s32(0),p+g*64,weight[g]),scale[g]);
            int32_t v[4];vst1q_s32(v,a);
            for(int j=0;j<4&&4*t+j<tokens;j++)out[4*t+j]+=(d*q[size_t(4*t+j)*nb+b].d)*v[j];
        }
    }
}
struct Q8_0 {ggml_fp16_t d;int8_t q[32];};
static_assert(sizeof(Q8_0)==34,"Q8_0 layout");
inline void compute_audio_q8(ggml_tensor*dst,int ith,int nth,void*){
    const auto*w=dst->src[0],*x=dst->src[1];
    const int k=int(w->ne[0]),rows=int(w->ne[1]),tokens=int(x->ne[1]),nb=k/32,tiles=(tokens+3)/4;
    static thread_local std::vector<Q8_0> q;
    static thread_local std::vector<int8_t> packed;
    q.resize(size_t(nb)*tokens);packed.resize(size_t(nb)*tiles*128);
    const auto*tr=ggml_get_type_traits_cpu(GGML_TYPE_Q8_0);
    for(int t=0;t<tokens;t++)tr->from_float(reinterpret_cast<const float*>(static_cast<const char*>(x->data)+t*x->nb[1]),q.data()+size_t(t)*nb,k);
    for(int b=0;b<nb;b++)for(int t=0;t<tiles;t++){
        const int8_t* a[4]={};
        for(int j=0;j<4&&4*t+j<tokens;j++)a[j]=q[size_t(4*t+j)*nb+b].q;
        pack4(a,32,packed.data()+(size_t(b)*tiles+t)*128);
    }
    const int first=int(int64_t(rows)*ith/nth),last=int(int64_t(rows)*(ith+1)/nth);
    for(int r=first;r<last;r++){
        const auto*row=reinterpret_cast<const Q8_0*>(static_cast<const char*>(w->data)+r*w->nb[1]);
        float vals[256]={};
        for(int b=0;b<nb;b++){
            const float d=ggml_fp16_to_fp32(row[b].d);
            const auto w0=vld1q_s8(row[b].q),w1=vld1q_s8(row[b].q+16);
            for(int t=0;t<tiles;t++){
                const auto*p=packed.data()+(size_t(b)*tiles+t)*128;
                auto a=dot_group(vdupq_n_s32(0),p,w0);
                a=dot_group(a,p+64,w1);
                int32_t v[4];vst1q_s32(v,a);
                for(int j=0;j<4&&t*4+j<tokens;j++)vals[4*t+j]+=(d*ggml_fp16_to_fp32(q[size_t(t*4+j)*nb+b].d))*v[j];
            }
        }
        // Same quantized weights/activations; float reduction order can differ.
        // Compare real-model rows against GGML's reference dot product.
        if(r==first)for(int t=0;t<tokens;t++){
            float ref=0;tr->vec_dot(k,&ref,0,row,0,q.data()+size_t(t)*nb,0,1);
            if(!std::isfinite(vals[t])||!std::isfinite(ref)||std::abs(vals[t]-ref)>0.002f*(1.0f+std::abs(ref)))std::abort();
        }
        for(int t=0;t<tokens;t++)reinterpret_cast<float*>(static_cast<char*>(dst->data)+t*dst->nb[1])[r]=vals[t];
    }
    if(ith==0)q8_audio_calls.fetch_add(1,std::memory_order_relaxed);
}
inline void compute(ggml_tensor* dst,int ith,int nth,void*user){
    const auto*w=dst->src[0],*x=dst->src[1];
    const int k=int(w->ne[0]),rows=int(w->ne[1]),tokens=int(x->ne[1]),nb=k/256;
    static thread_local std::vector<Q8> q;
    q.resize(size_t(nb)*tokens);
    const auto*traits=ggml_get_type_traits_cpu(GGML_TYPE_Q8_K);
    for(int t=0;t<tokens;t++)traits->from_float(reinterpret_cast<const float*>(static_cast<const char*>(x->data)+t*x->nb[1]),q.data()+size_t(t)*nb,k);
    const int first=int(int64_t(rows)*ith/nth),last=int(int64_t(rows)*(ith+1)/nth);
    const uintptr_t flags=reinterpret_cast<uintptr_t>(user);
    const int width=(flags&1)?8:4;
    // Revisit the same small weight row while it is in L1, not the
    // entire matrix for each activation tile.
    const bool folded=(flags&8)!=0;
    const bool reuse=(flags&4)&&tokens>8&&!folded;
    if(flags&16){
        const int tiles=(tokens+3)/4;
        static thread_local std::vector<int8_t> packed;
        packed.resize(size_t(nb)*tiles*1024);
        for(int b=0;b<nb;b++)for(int t=0;t<tiles;t++){
            const int8_t* a[4]={};
            for(int j=0;j<4&&4*t+j<tokens;j++)a[j]=q[size_t(t*4+j)*nb+b].q;
            pack4(a,256,packed.data()+(size_t(b)*tiles+t)*1024);
        }
        for(int r=first;r<last;r++){
            float vals[256];const auto*row=reinterpret_cast<const Q3*>(static_cast<const char*>(w->data)+r*w->nb[1]);
            lane_row(row,q.data(),packed.data(),nb,tokens,vals);
            if(r==first)for(int t=0;t<tokens;t+=8){
                float ref[8];const int n=std::min(8,tokens-t);
                tile<false>(row,q.data()+size_t(t)*nb,nb,n,ref);
                if(std::memcmp(ref,vals+t,size_t(n)*sizeof(float))!=0)std::abort();
            }
            for(int t=0;t<tokens;t++)reinterpret_cast<float*>(static_cast<char*>(dst->data)+t*dst->nb[1])[r]=vals[t];
        }
        if(ith==0)lane_calls.fetch_add(1,std::memory_order_relaxed);
    }else if(reuse){
        float vals[256];
        for(int r=first;r<last;r++){
            row_block_reuse(reinterpret_cast<const Q3*>(static_cast<const char*>(w->data)+r*w->nb[1]),q.data(),nb,tokens,vals);
            for(int t=0;t<tokens;t++)reinterpret_cast<float*>(static_cast<char*>(dst->data)+t*dst->nb[1])[r]=vals[t];
        }
        if(ith==0)block_calls.fetch_add(1,std::memory_order_relaxed);
    }else for(int r=first;r<last;r++){
        for(int t=0;t<tokens;t+=width){
            const int count=std::min(width,tokens-t);
            float vals[8];
            const auto* row=reinterpret_cast<const Q3*>(static_cast<const char*>(w->data)+r*w->nb[1]);
            if(folded){
                tile<true>(row,q.data()+size_t(t)*nb,nb,count,vals);
                // A real-model arithmetic check on the first row of every
                // worker's projection. A mismatch is an explicit test failure.
                if(r==first){
                    float reference[8];
                    tile<false>(row,q.data()+size_t(t)*nb,nb,count,reference);
                    if(std::memcmp(vals,reference,size_t(count)*sizeof(float))!=0)std::abort();
                }
            }else tile<false>(row,q.data()+size_t(t)*nb,nb,count,vals);
            for(int j=0;j<count;j++)reinterpret_cast<float*>(static_cast<char*>(dst->data)+(t+j)*dst->nb[1])[r]=vals[j];
        }
    }
    if(ith==0){if(folded)folded_calls.fetch_add(1,std::memory_order_relaxed);if(flags&2)audio_calls.fetch_add(1,std::memory_order_relaxed);else decoder_calls.fetch_add(1,std::memory_order_relaxed);}
}
#endif
inline ggml_tensor* mul(ggml_context* c,ggml_tensor*w,ggml_tensor*x){
#if defined(__aarch64__) && defined(__linux__)
    if(enabled&&w&&x&&w->type==GGML_TYPE_Q3_K&&x->type==GGML_TYPE_F32&&
       w->buffer&&w->data&&ggml_backend_buffer_get_type(w->buffer)==ggml_backend_cpu_buffer_type()&&
       ggml_is_contiguous(w)&&x->nb[0]==sizeof(float)&&x->nb[1]>=size_t(x->ne[0])*sizeof(float)&&w->ne[0]==x->ne[0]&&w->ne[0]%256==0&&
       w->ne[2]==1&&w->ne[3]==1&&x->ne[2]==1&&x->ne[3]==1&&x->ne[1]>=4&&x->ne[1]<=256&&
       ggml_get_type_traits_cpu(GGML_TYPE_Q8_K)->from_float){
        ggml_tensor*args[]={w,x};++planned;
        const char* reuse=std::getenv("LIVECHINESE_Q3_REUSE_BLOCK");
        return ggml_custom_4d(c,GGML_TYPE_F32,w->ne[1],x->ne[1],1,1,args,2,compute,GGML_N_TASKS_MAX,reinterpret_cast<void*>(uintptr_t(wide?1:0)|uintptr_t(audio?2:0)|uintptr_t(!audio&&reuse&&*reuse=='1'?4:0)|uintptr_t(fold_enabled()?8:0)|uintptr_t(lane_enabled()?16:0)));
    }
#endif
    return ggml_mul_mat(c,w,x);
}
inline ggml_tensor* audio_mul(ggml_context*c,ggml_tensor*w,ggml_tensor*x){
#if defined(__aarch64__) && defined(__linux__)
    const char*q8=std::getenv("LIVECHINESE_Q8_ENCODER");
    if(q8&&*q8=='1'&&supported()&&w&&x&&w->type==GGML_TYPE_Q8_0&&x->type==GGML_TYPE_F32&&
       w->buffer&&w->data&&ggml_backend_buffer_get_type(w->buffer)==ggml_backend_cpu_buffer_type()&&ggml_is_contiguous(w)&&
       x->nb[0]==sizeof(float)&&x->nb[1]>=size_t(x->ne[0])*sizeof(float)&&w->ne[0]==x->ne[0]&&w->ne[0]%32==0&&
       w->ne[2]==1&&w->ne[3]==1&&x->ne[2]==1&&x->ne[3]==1&&x->ne[1]>=4&&x->ne[1]<=256&&
       ggml_get_type_traits_cpu(GGML_TYPE_Q8_0)->from_float&&ggml_get_type_traits_cpu(GGML_TYPE_Q8_0)->vec_dot){
        ggml_tensor*args[]={w,x};
        return ggml_custom_4d(c,GGML_TYPE_F32,w->ne[1],x->ne[1],1,1,args,2,compute_audio_q8,GGML_N_TASKS_MAX,nullptr);
    }
#endif
    const char* opt=std::getenv("LIVECHINESE_Q3_ENCODER_BATCH");
    if(!opt||*opt!='1'||!supported())return ggml_mul_mat(c,w,x);
    const bool e=enabled,old=audio,b=wide;const unsigned p=planned;
    enabled=true;audio=true;wide=true;
    auto* result=mul(c,w,x);
    enabled=e;audio=old;wide=b;planned=p;
    return result;
}
}
