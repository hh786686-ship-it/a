#!/usr/bin/env python3
"""Optional fused QKV and FFN gate/up CPU graph for Qwen3.
All original quantized matrices stay in place; one custom graph operation
reads the shared input and emits the joined projection, then uses views.
"""
import pathlib,sys
p=pathlib.Path(sys.argv[1])/"src/models/qwen3.cpp"
s=p.read_text()
helper=r'''
#include "packed_q3.h"
#include <cstdlib>
#include <cstring>
#include <vector>
#include <algorithm>
#include <cmath>

static bool lc_fusion_enabled() {
    const char* env=std::getenv("LIVECHINESE_Q3_FUSED");
    return env&&*env=='1';
}
static bool lc_weight_ok(const ggml_tensor*w,const ggml_tensor*x) {
    return w && x && w->ne[0]==x->ne[0] && w->ne[2]==1 && w->ne[3]==1 &&
           x->type==GGML_TYPE_F32 && x->ne[2]==1 && x->ne[3]==1 &&
           ggml_is_contiguous(x) && ggml_is_contiguous(w) &&
           (w->type==GGML_TYPE_Q3_K || w->type==GGML_TYPE_F32 ||
            ggml_get_type_traits(w->type)->to_float);
}
static void lc_projection_impl(ggml_tensor* dst,int ith,int nth,const float*input) {
    const auto*x=dst->src[0];
    int k=int(x->ne[0]),m=int(x->ne[1]),n=int(dst->ne[0]);
    auto*out=static_cast<float*>(dst->data);
    static thread_local std::vector<float> weight;
    weight.resize(k);
    int offset=0;
    for(int z=1;z<=3 && dst->src[z];z++){
        const auto*w=dst->src[z];int rows=int(w->ne[1]);
        const int start=int(int64_t(rows)*ith/nth),end=int(int64_t(rows)*(ith+1)/nth);
        for(int r=start;r<end;r++){
            const auto* bytes=static_cast<const uint8_t*>(w->data)+size_t(r)*w->nb[1];
            if(w->type==GGML_TYPE_Q3_K){
                if(m>=4)lc_q3::panel_dot(bytes,input,out+offset+r,k,m,n);
                else for(int t=0;t<m;t++)out[size_t(t)*n+offset+r]=lc_q3::dot(bytes,input+size_t(t)*k,k);
            }else{
                if(w->type==GGML_TYPE_F32)std::memcpy(weight.data(),bytes,size_t(k)*4);
                else ggml_get_type_traits(w->type)->to_float(bytes,weight.data(),k);
                for(int t=0;t<m;t++){
                    float sum=0;for(int j=0;j<k;j++)sum+=weight[j]*input[size_t(t)*k+j];
                    out[size_t(t)*n+offset+r]=sum;
                }
            }
        }
        offset+=rows;
    }
}
static void lc_fused_projection(ggml_tensor*dst,int ith,int nth,void*){
    lc_projection_impl(dst,ith,nth,static_cast<const float*>(dst->src[0]->data));
}
// Fuse RMSNorm, affine weight and QKV projection. Keep a bounded private
// activation scratch rather than materializing a separate graph tensor.
static void lc_fused_normalized_qkv(ggml_tensor*dst,int ith,int nth,void*opaque){
    const auto*x=dst->src[0],*w=dst->src[4];
    const uint32_t bits=uint32_t(reinterpret_cast<uintptr_t>(opaque));
    float eps;std::memcpy(&eps,&bits,sizeof(eps));
    const int k=int(x->ne[0]),m=int(x->ne[1]);
    const auto*in=static_cast<const float*>(x->data);
    const auto*scale=static_cast<const float*>(w->data);
    static thread_local std::vector<float> normalized;
    normalized.resize(size_t(k)*m);
    for(int t=0;t<m;t++){
        const float*row=in+size_t(t)*k;
        double sum=0;
        for(int j=0;j<k;j++)sum+=double(row[j]*row[j]);
        const float mean=float(sum/k);
        const float gain=1.f/std::sqrt(mean+eps);
        for(int j=0;j<k;j++)normalized[size_t(t)*k+j]=row[j]*gain*scale[j];
    }
    lc_projection_impl(dst,ith,nth,normalized.data());
}
static ggml_tensor*lc_norm_join(ggml_context*ctx,ggml_tensor*x,ggml_tensor*a,ggml_tensor*b,ggml_tensor*c,ggml_tensor*norm,float eps){
    ggml_tensor*args[]={x,a,b,c,norm};
    uint32_t bits;std::memcpy(&bits,&eps,sizeof(bits));
    return ggml_custom_4d(ctx,GGML_TYPE_F32,a->ne[1]+b->ne[1]+c->ne[1],x->ne[1],1,1,
                         args,5,lc_fused_normalized_qkv,GGML_N_TASKS_MAX,reinterpret_cast<void*>(uintptr_t(bits)));
}
// Fuse gate/up projections AND SwiGLU into one output operation for
// original Q3 rows. The non-Q3 fallback retains the native graph operations.
static void lc_fused_swiglu(ggml_tensor*dst,int ith,int nth,void*){
    const auto*x=dst->src[0],*g=dst->src[1],*u=dst->src[2];
    const int k=int(x->ne[0]),m=int(x->ne[1]),n=int(g->ne[1]);
    const auto* input=static_cast<const float*>(x->data);
    auto*out=static_cast<float*>(dst->data);
    static thread_local std::vector<float> gate,up;
    gate.resize(m);up.resize(m);
    for(int r=int(int64_t(n)*ith/nth);r<int(int64_t(n)*(ith+1)/nth);r++){
        const auto* gr=static_cast<const uint8_t*>(g->data)+size_t(r)*g->nb[1];
        const auto* ur=static_cast<const uint8_t*>(u->data)+size_t(r)*u->nb[1];
        if(m>=4){lc_q3::panel_dot(gr,input,gate.data(),k,m,1);lc_q3::panel_dot(ur,input,up.data(),k,m,1);}
        else for(int t=0;t<m;t++){gate[t]=lc_q3::dot(gr,input+size_t(t)*k,k);up[t]=lc_q3::dot(ur,input+size_t(t)*k,k);}
        for(int t=0;t<m;t++)out[size_t(t)*n+r]=(gate[t]/(1.f+std::exp(-gate[t])))*up[t];
    }
}
// Projection plus residual: write the final activation directly without
// allocating a standalone down-projection output.
static void lc_down_residual(ggml_tensor*dst,int ith,int nth,void*){
    const auto*x=dst->src[0],*w=dst->src[1],*r=dst->src[2];
    const int k=int(x->ne[0]),m=int(x->ne[1]),n=int(w->ne[1]);
    const float*input=static_cast<const float*>(x->data);
    const float*residual=static_cast<const float*>(r->data);
    float*out=static_cast<float*>(dst->data);
    int j=int(int64_t(n)*ith/nth),end=int(int64_t(n)*(ith+1)/nth);
    if(m==1){
        for(;j+4<=end;j+=4){
            float v[4];
            lc_q3::dot4(static_cast<const uint8_t*>(w->data)+size_t(j)*w->nb[1],w->nb[1],input,k,v);
            for(int i=0;i<4;i++)out[j+i]=v[i]+residual[j+i];
        }
    }
    for(;j<end;j++){
        const auto*row=static_cast<const uint8_t*>(w->data)+size_t(j)*w->nb[1];
        if(m>=4){
            lc_q3::panel_dot(row,input,out+j,k,m,n);
            for(int t=0;t<m;t++)out[size_t(t)*n+j]+=residual[size_t(t)*n+j];
        }else for(int t=0;t<m;t++)out[size_t(t)*n+j]=lc_q3::dot(row,input+size_t(t)*k,k)+residual[size_t(t)*n+j];
    }
}
static ggml_tensor* lc_join_residual(ggml_context*ctx,ggml_tensor*x,ggml_tensor*w,ggml_tensor*r){
    ggml_tensor*args[]={x,w,r};
    return ggml_custom_4d(ctx,GGML_TYPE_F32,w->ne[1],x->ne[1],1,1,args,3,lc_down_residual,GGML_N_TASKS_MAX,nullptr);
}
static ggml_tensor* lc_join_swiglu(ggml_context*ctx,ggml_tensor*x,ggml_tensor*g,ggml_tensor*u){
    ggml_tensor*args[]={x,g,u};
    return ggml_custom_4d(ctx,GGML_TYPE_F32,g->ne[1],x->ne[1],1,1,args,3,lc_fused_swiglu,GGML_N_TASKS_MAX,nullptr);
}
static ggml_tensor* lc_join(ggml_context*ctx,ggml_tensor*x,ggml_tensor*a,ggml_tensor*b,ggml_tensor*c=nullptr){
    ggml_tensor*args[]={x,a,b,c};
    return ggml_custom_4d(ctx,GGML_TYPE_F32,a->ne[1]+b->ne[1]+(c?c->ne[1]:0),x->ne[1],1,1,
                          args,c?4:3,lc_fused_projection,GGML_N_TASKS_MAX,nullptr);
}
'''
s=s.replace('#include "models.h"','#include "models.h"\n'+helper,1)
old="""            auto [Qcur, Kcur, Vcur] = build_qkv(model.layers[il], cur,
                    n_embd_head, n_head, n_head_kv, il);"""
assert s.count(old)==1
new="""            const auto& l=model.layers[il];
            ggml_tensor *Qcur=nullptr,*Kcur=nullptr,*Vcur=nullptr;
            if(lc_fusion_enabled() && !l.wqkv && !l.wq_s && !l.wk_s && !l.wv_s &&
               !l.wq_b && !l.wk_b && !l.wv_b && hparams.f_clamp_kqv==0 &&
               lc_weight_ok(l.wq,cur) && lc_weight_ok(l.wk,cur) && lc_weight_ok(l.wv,cur)){
                const bool merge_norm=inpL->type==GGML_TYPE_F32 && ggml_is_contiguous(inpL) &&
                    inpL->ne[2]==1 && inpL->ne[3]==1 && l.attn_norm && l.attn_norm->type==GGML_TYPE_F32 &&
                    ggml_is_contiguous(l.attn_norm) && ggml_nelements(l.attn_norm)==inpL->ne[0];
                auto*qkv=merge_norm?lc_norm_join(ctx0,inpL,l.wq,l.wk,l.wv,l.attn_norm,hparams.f_norm_rms_eps):
                    lc_join(ctx0,cur,l.wq,l.wk,l.wv);
                Qcur=ggml_view_3d(ctx0,qkv,n_embd_head,n_head,n_tokens,size_t(n_embd_head)*4,qkv->nb[1],0);
                Kcur=ggml_view_3d(ctx0,qkv,n_embd_head,n_head_kv,n_tokens,size_t(n_embd_head)*4,qkv->nb[1],size_t(l.wq->ne[1])*4);
                Vcur=ggml_view_3d(ctx0,qkv,n_embd_head,n_head_kv,n_tokens,size_t(n_embd_head)*4,qkv->nb[1],size_t(l.wq->ne[1]+l.wk->ne[1])*4);
                cb(qkv,"lc_fused_qkv",il);
            }else{
                auto qkv=build_qkv(l,cur,n_embd_head,n_head,n_head_kv,il);
                Qcur=qkv.Qcur;Kcur=qkv.Kcur;Vcur=qkv.Vcur;
            }"""
# Use structured binding in fallback: avoids dependency on field names.
new=new.replace("auto qkv=build_qkv(l,cur,n_embd_head,n_head,n_head_kv,il);\n                Qcur=qkv.Qcur;Kcur=qkv.Kcur;Vcur=qkv.Vcur;","auto [q,k,v]=build_qkv(l,cur,n_embd_head,n_head,n_head_kv,il);\n                Qcur=q;Kcur=k;Vcur=v;")
s=s.replace(old,new)
old="""        cur = build_ffn(cur,
                model.layers[il].ffn_up,   NULL, model.layers[il].ffn_up_s,
                model.layers[il].ffn_gate, NULL, model.layers[il].ffn_gate_s,
                model.layers[il].ffn_down, NULL, model.layers[il].ffn_down_s,
                NULL,
                LLM_FFN_SILU, LLM_FFN_PAR, il);"""
assert s.count(old)==1
s=s.replace(old,"""        const auto& f=model.layers[il];
        bool lc_residual_done=false;
        if(lc_fusion_enabled() && !f.ffn_up_s && !f.ffn_gate_s && !f.ffn_down_s &&
           hparams.swiglu_clamp_shexp[il]<=1e-6f &&
           lc_weight_ok(f.ffn_up,cur) && lc_weight_ok(f.ffn_gate,cur) &&
           f.ffn_up->ne[1]==f.ffn_gate->ne[1]){
            if(f.ffn_gate->type==GGML_TYPE_Q3_K && f.ffn_up->type==GGML_TYPE_Q3_K){
                auto*activated=lc_join_swiglu(ctx0,cur,f.ffn_gate,f.ffn_up);
                cb(activated,"lc_fused_gate_up_swiglu",il);
                if(f.ffn_down->type==GGML_TYPE_Q3_K && lc_weight_ok(f.ffn_down,activated) &&
                   ggml_is_contiguous(ffn_inp) && ffn_inp->type==GGML_TYPE_F32 &&
                   ffn_inp->ne[0]==f.ffn_down->ne[1] && ffn_inp->ne[1]==activated->ne[1]){
                    cur=lc_join_residual(ctx0,activated,f.ffn_down,ffn_inp);
                    lc_residual_done=true;
                }else cur=build_lora_mm(f.ffn_down,activated);
            }else{
                auto*joined=lc_join(ctx0,cur,f.ffn_gate,f.ffn_up);
                auto*g=ggml_view_2d(ctx0,joined,f.ffn_gate->ne[1],n_tokens,joined->nb[1],0);
                auto*u=ggml_view_2d(ctx0,joined,f.ffn_up->ne[1],n_tokens,joined->nb[1],size_t(f.ffn_gate->ne[1])*4);
                cur=build_lora_mm(f.ffn_down,ggml_swiglu_split(ctx0,ggml_cont(ctx0,g),ggml_cont(ctx0,u)));
                cb(joined,"lc_fused_gate_up",il);
            }
        }else{
"""+old+"""
        }""")
s=s.replace('        cur = ggml_add(ctx0, cur, ffn_inp);','        if(!lc_residual_done) cur = ggml_add(ctx0, cur, ffn_inp);',1)
p.write_text(s)
