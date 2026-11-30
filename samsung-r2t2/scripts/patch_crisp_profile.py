#!/usr/bin/env python3
"""Measure original decoder work; keep all weight values and token selection intact."""
import pathlib,sys
root=pathlib.Path(sys.argv[1])/"src"
def edit(path,a,b):
    p=root/path;s=p.read_text()
    assert s.count(a)==1,(path,a,s.count(a))
    p.write_text(s.replace(a,b))
# Counters live on the calling recognition thread, not GGML worker threads.
p=root/"qwen3_asr.cpp"
s=p.read_text()
s='#include <chrono>\nstatic thread_local double lc_decoder_stats[7]={};\nextern "C" double lc_qwen3_decoder_stat(int i){return i>=0&&i<7?lc_decoder_stats[i]:0;}\n'+s
p.write_text(s)
edit("qwen3_asr.cpp","    auto* lg = qwen3_asr_run_llm_kv(ctx, embeds + (size_t)keep * dim, n - keep, keep, nt, nv);","    lc_decoder_stats[0]+=keep;lc_decoder_stats[1]+=n-keep;\n    auto* lg = qwen3_asr_run_llm_kv(ctx, embeds + (size_t)keep * dim, n - keep, keep, nt, nv);")
edit("qwen3_asr.cpp","    ggml_cgraph* gf = qwen3_asr_build_graph_llm_kv(ctx, n_past, n_tokens,true,false,greedy_id!=nullptr);","    const auto lc_graph_start=std::chrono::steady_clock::now();\n    ggml_cgraph* gf = qwen3_asr_build_graph_llm_kv(ctx, n_past, n_tokens,true,false,greedy_id!=nullptr);")
edit("qwen3_asr.cpp",r'''    core_quant_bcast::audit(gf, "qwen3-asr");
    if (ggml_backend_sched_graph_compute(ctx->sched, gf) != GGML_STATUS_SUCCESS) {
        fprintf(stderr, "qwen3_asr: llm_kv graph compute failed\n");
        return nullptr;
    }''',r'''    core_quant_bcast::audit(gf, "qwen3-asr");
    const auto lc_compute_start=std::chrono::steady_clock::now();
    lc_decoder_stats[2]+=std::chrono::duration<double,std::milli>(lc_compute_start-lc_graph_start).count();
    if (ggml_backend_sched_graph_compute(ctx->sched, gf) != GGML_STATUS_SUCCESS) {
        fprintf(stderr, "qwen3_asr: llm_kv graph compute failed\n");
        ctx->lc_prompt_prefix.clear();ctx->kv_n_used=0;
        return nullptr;
    }
    lc_decoder_stats[3]+=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-lc_compute_start).count();
    lc_decoder_stats[4]+=1;
    lc_decoder_stats[5]+=n_tokens;''')
edit("qwen3_asr.cpp","++lc_vocab_calls;","++lc_vocab_calls;lc_decoder_stats[6]+=1;")
# Native per-feed totals (including multiple internal R2T2 steps).
edit("core/qwen3_stream_model.h","inline thread_local double lc_stream_ms[3] = {};","inline thread_local double lc_stream_ms[3] = {};\ninline thread_local double lc_stream_totals[7] = {};")
edit("core/qwen3_stream_model.h","    const auto mark = std::chrono::steady_clock::now();","    const auto mark = std::chrono::steady_clock::now();\n    double mel_ms=0, audio_ms=0;\n    int generated=0;")
edit("core/qwen3_stream_model.h","            int nm = 0, nt = 0;\n            std::unique_ptr<float, decltype(&std::free)> mel(","            const auto mel_start=std::chrono::steady_clock::now();\n            int nm = 0, nt = 0;\n            std::unique_ptr<float, decltype(&std::free)> mel(")
edit("core/qwen3_stream_model.h","            if (mel) audio_embeds = qwen3_asr_run_encoder(ctx_, mel.get(), nm, nt, &N_enc, &pdim);","            const auto mel_end=std::chrono::steady_clock::now();\n            mel_ms=std::chrono::duration<double,std::milli>(mel_end-mel_start).count();\n            if (mel) audio_embeds = qwen3_asr_run_encoder(ctx_, mel.get(), nm, nt, &N_enc, &pdim);\n            audio_ms=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-mel_end).count();")
edit("core/qwen3_stream_model.h","        if (id == eos_a || id == eos_b || id == wait)","        ++generated;\n        if (id == eos_a || id == eos_b || id == wait)")
edit("core/qwen3_stream_model.h","    if (success)\n        *success = true;","    lc_stream_totals[0]+=mel_ms;lc_stream_totals[1]+=audio_ms;\n    lc_stream_totals[2]+=lc_stream_ms[1];lc_stream_totals[3]+=lc_stream_ms[2];\n    lc_stream_totals[4]+=generated;lc_stream_totals[5]+=1;lc_stream_totals[6]+=audio.size();\n    if (success)\n        *success = true;")
edit("crispasr_c_api.cpp","static int crispasr_stream_publish(crispasr_stream* w, const std::string& text) {",'''#ifdef CA_HAVE_QWEN3
extern "C" double lc_qwen3_decoder_stat(int);
#endif
extern "C" __attribute__((visibility("default"))) double livechinese_stream_profile(int i) {
#ifdef CA_HAVE_QWEN3
    if(i>=0&&i<7)return core_qwen3_stream_model::lc_stream_totals[i];
    if(i>=7&&i<14)return lc_qwen3_decoder_stat(i-7);
#endif
    return 0;
}
static int crispasr_stream_publish(crispasr_stream* w, const std::string& text) {''')

# Cache exact decoded token rows within one model context. Do not touch
# repacked, GPU or opaque buffers. No change to GGUF data or quantization.
edit("qwen3_asr.cpp","    int kv_n_used = 0;","    int kv_n_used = 0;\n    std::unordered_map<int32_t,std::vector<float>> lc_token_rows;")
p=root/"qwen3_asr.cpp"
s=p.read_text()
s='#include <unordered_map>\n'+s
p.write_text(s)
edit("qwen3_asr.cpp","    // Fast path: single-token lookup avoids graph build + sched overhead.",'''    const char* lc_cache_opt=std::getenv("LIVECHINESE_CRISP_TOKEN_CACHE");
    const auto* lc_w=ctx->model.llm.token_embd_w;
    if(lc_cache_opt&&*lc_cache_opt=='1'&&!ctx->params.use_gpu&&lc_w&&lc_w->buffer&&
       ggml_backend_buffer_get_type(lc_w->buffer)==ggml_backend_cpu_buffer_type()&&
       ggml_is_contiguous(lc_w)&&lc_w->ne[0]==d){
        const auto* tr=ggml_get_type_traits(lc_w->type);
        if(lc_w->type==GGML_TYPE_F32||(tr&&tr->to_float)){
            for(int i=0;i<n_tokens;i++)if(input_ids[i]<0||input_ids[i]>=lc_w->ne[1])return nullptr;
            auto*out=static_cast<float*>(std::malloc(size_t(n_tokens)*d*sizeof(float)));
            if(!out)return nullptr;
            for(int i=0;i<n_tokens;i++){
                const int id=input_ids[i];
                auto it=ctx->lc_token_rows.find(id);
                if(it!=ctx->lc_token_rows.end()){
                    std::memcpy(out+size_t(i)*d,it->second.data(),size_t(d)*sizeof(float));
                    continue;
                }
                const auto*row=static_cast<const char*>(lc_w->data)+size_t(id)*lc_w->nb[1];
                float* dst=out+size_t(i)*d;
                if(lc_w->type==GGML_TYPE_F32)std::memcpy(dst,row,size_t(d)*sizeof(float));
                else tr->to_float(row,dst,d);
                // At most 256 rows, roughly 1–2 MiB on this model.
                if(ctx->lc_token_rows.size()<256)ctx->lc_token_rows.emplace(id,std::vector<float>(dst,dst+d));
            }
            return out;
        }
    }
    // Fast path: single-token lookup avoids graph build + sched overhead.''')
