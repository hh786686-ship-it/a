#!/usr/bin/env python3
"""Opt-in native Qwen3 vocabulary projection/reduction, ordinary CPU weights only."""
import pathlib,sys
root=pathlib.Path(sys.argv[1])/"src"
def edit(path,a,b):
    p=root/path
    s=p.read_text()
    assert s.count(a)==1,(path,a,s.count(a))
    p.write_text(s.replace(a,b))
p=root/"qwen3_asr.cpp"
s=p.read_text()
marker="static ggml_cgraph* qwen3_asr_build_graph_llm_kv("
assert s.count(marker)==1
helper=r"""
static constexpr int lc_vocab_parts=16;
static thread_local unsigned long lc_vocab_calls=0;
extern "C" unsigned long lc_qwen3_greedy_calls(){return lc_vocab_calls;}
static bool lc_can_reduce_vocab(const ggml_tensor*w){
    if(!w||!w->buffer||ggml_backend_buffer_get_type(w->buffer)!=ggml_backend_cpu_buffer_type()||
       !ggml_is_contiguous(w)||w->ne[1]>=16777216)return false;
    const auto*t=ggml_get_type_traits_cpu(w->type);
    return t&&t->vec_dot&&t->nrows==1&&(t->vec_dot_type==GGML_TYPE_F32||
        ggml_get_type_traits_cpu(t->vec_dot_type)->from_float);
}
static void lc_vocab_reduce(ggml_tensor*dst,int ith,int nth,void*){
    const auto*w=dst->src[0],*x=dst->src[1];
    const auto*t=ggml_get_type_traits_cpu(w->type);
    const int k=int(w->ne[0]),n=int(w->ne[1]);
    const auto*input=static_cast<const float*>(x->data);
    static thread_local std::vector<uint64_t> quant;
    const void*q=input;
    if(t->vec_dot_type!=GGML_TYPE_F32){
        quant.resize((ggml_row_size(t->vec_dot_type,k)+7)/8);
        ggml_get_type_traits_cpu(t->vec_dot_type)->from_float(input,quant.data(),k);
        q=quant.data();
    }
    auto*out=static_cast<float*>(dst->data);
    for(int part=ith;part<lc_vocab_parts;part+=nth){
        const int first=int(int64_t(n)*part/lc_vocab_parts),end=int(int64_t(n)*(part+1)/lc_vocab_parts);
        int id=-1;float best=-INFINITY;
        for(int row=first;row<end;row++){
            float value=0;
            t->vec_dot(k,&value,0,static_cast<const char*>(w->data)+size_t(row)*w->nb[1],0,q,0,1);
            if(std::isfinite(value)&&(id<0||value>best)){id=row;best=value;}
        }
        out[2*part]=float(id);out[2*part+1]=best;
    }
}
"""
s='#include "ggml-cpu.h"\n#include <cstdint>\n'+s.replace(marker,helper+marker)
p.write_text(s)
edit("qwen3_asr.cpp","bool last_token_only = true, bool capture_hidden = false) {","bool last_token_only = true, bool capture_hidden = false, bool greedy_reduce = false) {")
edit("qwen3_asr.cpp","    cur = ggml_mul_mat(ctx0, m.llm.output_w, cur);\n    // logits ne", """    if(greedy_reduce && last_token_only && !capture_hidden && !hp.raon_speech &&
       !ctx->params.use_gpu && lc_can_reduce_vocab(m.llm.output_w)){
        ggml_tensor*args[]={m.llm.output_w,cur};
        cur=ggml_custom_4d(ctx0,GGML_TYPE_F32,2,lc_vocab_parts,1,1,args,2,lc_vocab_reduce,GGML_N_TASKS_MAX,nullptr);
        ggml_set_name(cur,"lc_vocab_partials");
        ggml_build_forward_expand(gf,cur);ggml_free(ctx0);return gf;
    }
    cur = ggml_mul_mat(ctx0, m.llm.output_w, cur);
    // logits ne""")
edit("qwen3_asr.cpp",'''extern "C" float* qwen3_asr_run_llm_kv(qwen3_asr_context* ctx, const float* inputs_embeds, int n_tokens, int n_past,
                                       int* out_n_tokens, int* out_vocab_size) {''','''static float* lc_run_llm_kv(qwen3_asr_context* ctx, const float* inputs_embeds, int n_tokens, int n_past,
                                       int* out_n_tokens, int* out_vocab_size,int* greedy_id) {''')
edit("qwen3_asr.cpp","ggml_cgraph* gf = qwen3_asr_build_graph_llm_kv(ctx, n_past, n_tokens);","ggml_cgraph* gf = qwen3_asr_build_graph_llm_kv(ctx, n_past, n_tokens,true,false,greedy_id!=nullptr);")
edit("qwen3_asr.cpp",'''    ggml_tensor* out = ggml_graph_get_tensor(gf, "logits");
    if (!out)
        return nullptr;
    ctx->kv_n_used = n_past + n_tokens;''','''    if(greedy_id){
        if(auto*out=ggml_graph_get_tensor(gf,"lc_vocab_partials")){
            float parts[2*lc_vocab_parts];
            ggml_backend_tensor_get(out,parts,0,sizeof(parts));
            int id=-1;float best=-INFINITY;
            for(int p=0;p<lc_vocab_parts;p++){
                const int row=int(parts[2*p]);const float value=parts[2*p+1];
                if(row>=0&&(id<0||value>best)){id=row;best=value;}
            }
            if(id>=0&&id<vocab){*greedy_id=id;ctx->kv_n_used=n_past+n_tokens;++lc_vocab_calls;}
            return nullptr;
        }
    }
    ggml_tensor* out = ggml_graph_get_tensor(gf, "logits");
    if (!out)
        return nullptr;
    ctx->kv_n_used = n_past + n_tokens;''')
edit("qwen3_asr.cpp",'''extern "C" float* qwen3_asr_embed_tokens(qwen3_asr_context* ctx, const int32_t* input_ids, int n_tokens) {''','''extern "C" float* qwen3_asr_run_llm_kv(qwen3_asr_context*ctx,const float*emb,int n,int past,int*nt,int*nv){
    return lc_run_llm_kv(ctx,emb,n,past,nt,nv,nullptr);
}
extern "C" int lc_qwen3_greedy_step(qwen3_asr_context*ctx,const float*emb,int n,int past){
    int id=-1,nt=0,nv=0;
    const char*opt=std::getenv("LIVECHINESE_CRISP_GREEDY");
    auto*logits=lc_run_llm_kv(ctx,emb,n,past,&nt,&nv,opt&&*opt=='1'?&id:nullptr);
    if(logits){
        id=0;for(int i=1;i<nv;i++)if(logits[i]>logits[id])id=i;
        std::free(logits);
    }
    return id;
}
extern "C" float* qwen3_asr_embed_tokens(qwen3_asr_context* ctx, const int32_t* input_ids, int n_tokens) {''')
edit("qwen3_asr.cpp","        std::vector<uint8_t> raw(row_bytes);\n        ggml_backend_tensor_get(w, raw.data(), (size_t)input_ids[0] * row_bytes, row_bytes);","""        static thread_local std::vector<uint8_t> raw;
        raw.resize(row_bytes);
        ggml_backend_tensor_get(w, raw.data(), (size_t)input_ids[0] * row_bytes, row_bytes);""")
edit("core/qwen3_stream_model.h","namespace core_qwen3_stream_model {",'''extern "C" int lc_qwen3_greedy_step(qwen3_asr_context*,const float*,int,int);
namespace core_qwen3_stream_model {''')
edit("core/qwen3_stream_model.h",'''        int nt2 = 0, v2 = 0;
        float* lg = qwen3_asr_run_llm_kv(ctx_, te, 1, n_past, &nt2, &v2);
        free(te);
        if (!lg)
            return {};
        n_past++;
        id = argmax(lg);
        free(lg);''','''        const int next=lc_qwen3_greedy_step(ctx_,te,1,n_past);
        free(te);
        if(next<0)return {};
        ++n_past;id=next;''')
