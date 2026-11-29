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
static void lc_fused_projection(ggml_tensor* dst,int ith,int nth,void*) {
    const auto*x=dst->src[0];
    int k=int(x->ne[0]),m=int(x->ne[1]),n=int(dst->ne[0]);
    const float* input=static_cast<const float*>(x->data);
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
                auto*qkv=lc_join(ctx0,cur,l.wq,l.wk,l.wv);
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
        if(lc_fusion_enabled() && !f.ffn_up_s && !f.ffn_gate_s && !f.ffn_down_s &&
           hparams.swiglu_clamp_shexp[il]<=1e-6f &&
           lc_weight_ok(f.ffn_up,cur) && lc_weight_ok(f.ffn_gate,cur) &&
           f.ffn_up->ne[1]==f.ffn_gate->ne[1]){
            auto*joined=lc_join(ctx0,cur,f.ffn_gate,f.ffn_up);
            auto*g=ggml_view_2d(ctx0,joined,f.ffn_gate->ne[1],n_tokens,joined->nb[1],0);
            auto*u=ggml_view_2d(ctx0,joined,f.ffn_up->ne[1],n_tokens,joined->nb[1],size_t(f.ffn_gate->ne[1])*4);
            cur=build_lora_mm(f.ffn_down,ggml_swiglu_split(ctx0,ggml_cont(ctx0,g),ggml_cont(ctx0,u)));
            cb(joined,"lc_fused_gate_up",il);
        }else{
"""+old+"""
        }""")
p.write_text(s)
