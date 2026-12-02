#!/usr/bin/env python3
"""Separate optional exact last-layer pruning/native GQA and backlog scheduling.
Never discard PCM; coalescing changes intermediate hypotheses and is gated
against recorded speech using the live scheduler. Other candidates are opt-in.
"""
from pathlib import Path
import sys
root=Path(sys.argv[1])/"src"
def edit(path,a,b):
    p=root/path;s=p.read_text()
    assert s.count(a)==1,(path,a,s.count(a))
    p.write_text(s.replace(a,b))
def edit_kv(a,b):
    p=root/"qwen3_asr.cpp";s=p.read_text()
    marker="static ggml_cgraph* qwen3_asr_build_graph_llm_kv("
    i=s.index(marker);tail=s[i:]
    assert tail.count(a)==1,(a,tail.count(a))
    p.write_text(s[:i]+tail.replace(a,b))
# Avoid computing final-layer FFN for previous tokens. All layer K/V writes
# still occur. The last layer's per-position FFN cannot affect earlier K/V.
edit("qwen3_asr.cpp",
    "    const int T = n_tokens;\n    const int Lk = n_past + T;",
    """    const int T = n_tokens;
    const char* prune_opt=std::getenv("LIVECHINESE_LAST_FFN");
    const bool prune=prune_opt&&*prune_opt=='1'&&last_token_only&&!capture_hidden&&T>1&&!ctx->params.use_gpu;
    const int Lk = n_past + T;""")
edit("qwen3_asr.cpp",
    "    const core_attn::KvSelfAttnParams kvp = {",
    """    const char* gqa_opt=std::getenv("LIVECHINESE_NATIVE_GQA");
    const bool native_gqa=gqa_opt&&*gqa_opt=='1'&&!ctx->params.use_gpu;
    const core_attn::KvSelfAttnParams kvp = {""")
edit("qwen3_asr.cpp",
    "/*gqa_mode*/ core_attn::GQA_MANUAL_CONT,",
    "/*gqa_mode*/ native_gqa ? core_attn::GQA_NATIVE : core_attn::GQA_MANUAL_CONT,")
edit_kv(
    "        // ---- FFN ----\n        residual = cur;",
    """        // ---- FFN ----
        if(prune&&il+1==hp.llm_n_layers)
            cur=ggml_view_2d(ctx0,cur,d,1,cur->nb[1],size_t(T-1)*cur->nb[1]);
        residual = cur;""")
edit("qwen3_asr.cpp",
    "    if (last_token_only && T > 1) {\n        cur = ggml_view_2d(ctx0, cur, d, 1, cur->nb[1], (size_t)(T - 1) * cur->nb[1]);",
    "    if (last_token_only && cur->ne[1] > 1) {\n        cur = ggml_view_2d(ctx0, cur, d, 1, cur->nb[1], (size_t)(cur->ne[1] - 1) * cur->nb[1]);")
# Count successful graphs that use each new mode, not just env settings.
edit("qwen3_asr.cpp","static thread_local double lc_decoder_stats[7]={};","static thread_local double lc_decoder_stats[9]={};")
edit("qwen3_asr.cpp","i>=0&&i<7?lc_decoder_stats[i]:0;","i>=0&&i<9?lc_decoder_stats[i]:0;")
# i==7 already belongs to packed Q3; use separate exported selector indices
# 8 and 9, leaving index 7 unchanged.
edit("qwen3_asr.cpp","i>=0&&i<9?lc_decoder_stats[i]:0;",
    "i==8?lc_decoder_stats[7]:i==9?lc_decoder_stats[8]:i>=0&&i<7?lc_decoder_stats[i]:0;")
edit("qwen3_asr.cpp","    lc_decoder_stats[4]+=1;",
    """    const char* lc_prune=std::getenv("LIVECHINESE_LAST_FFN");
    const char* lc_gqa=std::getenv("LIVECHINESE_NATIVE_GQA");
    if(n_tokens>1&&!ctx->params.use_gpu&&lc_prune&&*lc_prune=='1')lc_decoder_stats[7]+=1;
    if(!ctx->params.use_gpu&&lc_gqa&&*lc_gqa=='1')lc_decoder_stats[8]+=1;
    lc_decoder_stats[4]+=1;""")
edit("crispasr_c_api.cpp","    if(i==15)return lc_audio_q3_calls();",
    "    if(i==15)return lc_audio_q3_calls();\n    if(i==16||i==17)return lc_qwen3_decoder_stat(i-8);")
# The v0.52 patch already coalesces up to two seconds. Preserve that
# baseline exactly. The optional mode evaluates a larger pending snapshot,
# retaining every sample and increasing the token allowance proportionally.
edit("crispasr_c_api.cpp",
    """                    const int count = state->r2t2 ? std::min((int)state->pending.size(), std::max(chunk(), 32000)) : chunk();
                    if (state->r2t2 && count > chunk()) state->schedule.max_new = std::min(32, std::max(state->schedule.max_new, count / 1280));
                    const auto result =
                        core_qwen3_stream::step(state->algorithm, state->hooks, state->pending.data(), count,
                                                state->r2t2 ? state->schedule.max_new : state->max_new);""",
    """                    const char* coalesce=std::getenv("LIVECHINESE_COALESCE_BACKLOG");
                    const bool larger=state->r2t2&&coalesce&&*coalesce=='1';
                    const int count = state->r2t2 ? std::min((int)state->pending.size(), std::max(chunk(), larger?64000:32000)) : chunk();
                    if(state->r2t2&&count>chunk())state->schedule.max_new=std::min(larger?64:32,std::max(state->schedule.max_new,count/1280));
                    const auto result =
                        core_qwen3_stream::step(state->algorithm, state->hooks, state->pending.data(), count,
                                                state->r2t2 ? state->schedule.max_new : state->max_new);""")

# R2T2 streaming quality regression: the stock one-token rollback can freeze
# erroneous early words. Re-decode the current bounded audio snapshot without
# forcing text from earlier hypotheses. The legacy path remains diagnostic-only.
edit("crispasr_c_api.cpp","                while ((int)state->pending.size() >= chunk()) {","                // Early R2T2 text is a hypothesis, not immutable truth.\n                // Reuse audio/weight caches, not a potentially incorrect text prefix.\n                const char* revision_opt=std::getenv(\"LIVECHINESE_REVISE_PREFIX\");\n                const bool revise=state->r2t2&&(!revision_opt||*revision_opt!='0');\n                if(revise)state->algorithm.cfg.unfixed_chunk_num=2147483647;\n                auto revision_budget=[](size_t samples){return int(std::max(size_t(32),std::min(size_t(64),(samples+3199)/3200)));};\n                while ((!flush||!revise) && (int)state->pending.size() >= chunk()) {")
edit("crispasr_c_api.cpp","                    if(state->r2t2&&count>chunk())state->schedule.max_new=std::min(larger?64:32,std::max(state->schedule.max_new,count/1280));\n                    const auto result =\n                        core_qwen3_stream::step(state->algorithm, state->hooks, state->pending.data(), count,\n                                                state->r2t2 ? state->schedule.max_new : state->max_new);","                    if(state->r2t2&&count>chunk()&&!revise)state->schedule.max_new=std::min(larger?64:32,std::max(state->schedule.max_new,count/1280));\n                    const int budget=revise?revision_budget(state->algorithm.audio_accum.size()+count):(state->r2t2?state->schedule.max_new:state->max_new);\n                    const auto result =\n                        core_qwen3_stream::step(state->algorithm, state->hooks, state->pending.data(), count, budget);")
edit("crispasr_c_api.cpp","                    changed |= crispasr_stream_publish(w, core_qwen3_stream::utf8_encode(state->r2t2 ? result.fixed_text : state->algorithm.text));","                    changed |= crispasr_stream_publish(w, core_qwen3_stream::utf8_encode(state->r2t2&&!revise ? result.fixed_text : state->algorithm.text));")
edit("crispasr_c_api.cpp","                if (flush) {\n                    core_qwen3_stream::finish(state->algorithm, state->hooks, state->pending.data(),\n                                              state->pending.size(),\n                                              state->r2t2 ? state->schedule.first_max_new : state->max_new);","                if (flush) {\n                    // The latest revised hypothesis already includes every\n                    // processed sample. Decode only an unprocessed final tail.\n                    core_qwen3_stream::finish(state->algorithm, state->hooks, state->pending.data(),\n                                              state->pending.size(),\n                                              revise?revision_budget(state->algorithm.audio_accum.size()+state->pending.size()):(state->r2t2 ? state->schedule.first_max_new : state->max_new));")

# Opt-in real-work adaptive cadence; no sample discard or model changes.
edit("crispasr_c_api.cpp","            core_qwen3_stream::Schedule schedule;\n            std::vector<float> pending;","            core_qwen3_stream::Schedule schedule;\n            int lc_adaptive_samples=0;\n            std::vector<float> pending;")
edit("crispasr_c_api.cpp","                auto chunk = [&]() { return state->r2t2 ? state->schedule.next_chunk_samples() : state->chunk; };","                const char* adaptive_opt=std::getenv(\"LIVECHINESE_ADAPTIVE_CADENCE\");\n                const bool adaptive=state->r2t2&&adaptive_opt&&*adaptive_opt=='1';\n                auto chunk = [&]() {\n                    const int ordinary=state->r2t2?state->schedule.next_chunk_samples():state->chunk;\n                    return adaptive?std::max(ordinary,state->lc_adaptive_samples):ordinary;\n                };")
edit("crispasr_c_api.cpp","                    const bool larger=state->r2t2&&coalesce&&*coalesce=='1';","                    const bool larger=state->r2t2&&(adaptive||(coalesce&&*coalesce=='1'));")
edit("crispasr_c_api.cpp","                    const auto result =\n                        core_qwen3_stream::step(state->algorithm, state->hooks, state->pending.data(), count, budget);","                    const auto lc_step_start=std::chrono::steady_clock::now();\n                    const auto result =\n                        core_qwen3_stream::step(state->algorithm, state->hooks, state->pending.data(), count, budget);\n                    if(adaptive){\n                        // Match future decode cadence to actual sustained work.\n                        // Quantize to 160 ms, bounded to 3 s; no PCM is skipped.\n                        const double ms=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-lc_step_start).count();\n                        const int target=std::min(48000,std::max(state->schedule.step,int(std::min(3000.0,ms))*16));\n                        const int smoothed=state->lc_adaptive_samples?(state->lc_adaptive_samples+target*2)/3:target;\n                        state->lc_adaptive_samples=std::min(48000,std::max(state->schedule.step,((smoothed+2559)/2560)*2560));\n                    }")

# Bounded early hypothesis, with full-budget final repair.
edit("crispasr_c_api.cpp","            int lc_adaptive_samples=0;\n            std::vector<float> pending;","            int lc_adaptive_samples=0;\n            bool lc_preview_limited=false;\n            std::vector<float> pending;")
edit("crispasr_c_api.cpp","                const bool adaptive=state->r2t2&&adaptive_opt&&*adaptive_opt=='1';","                const bool adaptive=state->r2t2&&adaptive_opt&&*adaptive_opt=='1';\n                const char* preview_opt=std::getenv(\"LIVECHINESE_PREVIEW_TOKENS\");\n                const int preview=state->r2t2&&preview_opt?std::max(0,std::min(16,atoi(preview_opt))):0;")
edit("crispasr_c_api.cpp","                    const int budget=revise?revision_budget(state->algorithm.audio_accum.size()+count):(state->r2t2?state->schedule.max_new:state->max_new);","                    const auto total=state->algorithm.audio_accum.size()+count;\n                    const int full_budget=revise?revision_budget(total):(state->r2t2?state->schedule.max_new:state->max_new);\n                    // Preview only: retain all audio and use the full final budget.\n                    const int budget=revise&&preview>0&&total<=16000?std::min(full_budget,preview):full_budget;\n                    state->lc_preview_limited=budget<full_budget;")
edit("crispasr_c_api.cpp","                if (flush) {\n                    // The latest revised hypothesis already includes every\n                    // processed sample. Decode only an unprocessed final tail.","                if (flush) {\n                    // The latest revised hypothesis already includes every\n                    // processed sample. Decode only an unprocessed final tail.\n                    if(revise&&state->lc_preview_limited&&state->pending.empty()&&!state->algorithm.audio_accum.empty()){\n                        const float zero=0;\n                        core_qwen3_stream::step(state->algorithm,state->hooks,&zero,0,revision_budget(state->algorithm.audio_accum.size()));\n                    }")
edit("crispasr_c_api.cpp","                    state->pending.clear();\n                    changed |= crispasr_stream_publish(w, core_qwen3_stream::utf8_encode(state->algorithm.text));","                    state->pending.clear();\n                    state->lc_preview_limited=false;\n                    changed |= crispasr_stream_publish(w, core_qwen3_stream::utf8_encode(state->algorithm.text));")

# Optional exact causal prompt warm-up, once at model loading in the app.
edit("crispasr_c_api.cpp","        auto* ctx = s->qwen3_ctx;\n        state->hooks.encode = [ctx](const std::string& text) {","        auto* ctx = s->qwen3_ctx;\n        // Exact causal header warm-up before recording, never synthetic audio.\n        const char* warm=std::getenv(\"LIVECHINESE_WARM_HEADER\");\n        if(state->r2t2&&warm&&*warm=='1'&&lc_qwen3_parallel_ready(ctx)){\n            int nhead=0;\n            int32_t* head=qwen3_asr_tokenize(ctx,\"<|im_start|>system\\n<|im_end|>\\n<|im_start|>user\\n<|audio_start|>\",&nhead);\n            const int dim=lc_qwen3_embed_dim(ctx);\n            if(head&&nhead>0&&dim>0&&qwen3_asr_kv_init(ctx,4096)){\n                float* emb=qwen3_asr_embed_tokens(ctx,head,nhead);\n                if(emb){\n                    int nt=0,nv=0;\n                    float* logits=lc_qwen3_prefill(ctx,emb,nhead,dim,&nt,&nv);\n                    std::free(logits);std::free(emb);\n                }\n            }\n            std::free(head);\n        }\n        state->hooks.encode = [ctx](const std::string& text) {")

# Device-targeted bounded interim generation; no audio is removed.
edit("crispasr_c_api.cpp","                    const int budget=revise&&preview>0&&total<=16000?std::min(full_budget,preview):full_budget;","                    const char* bounded_opt=std::getenv(\"LIVECHINESE_BOUNDED_PREVIEW\");\n                    const bool bounded=bounded_opt&&*bounded_opt=='1';\n                    // Interim budget grows with utterance duration, without\n                    // freezing earlier text. Full-budget flush remains mandatory.\n                    const int interim=bounded?std::max(preview,int((total+1999)/2000)+2):preview;\n                    const int budget=revise&&preview>0&&(bounded||total<=16000)?std::min(full_budget,interim):full_budget;")

# v0.60 exact last-query pruning and cache diagnostics, opt-in.
edit("core/attention.h","    // ---- Permute Q to (hd, T, n_q) for flash-attn ----","    // Last decoder layer: all new K/V entries have already been computed.\n    // Only its last query can influence the requested last-token logits.\n    const bool lc_last=lc_prefill::last_query_only&&T>1;\n    const int lc_queries=lc_last?1:T;\n    if(lc_last){\n        Q=ggml_view_3d(ctx0,Q,hd,n_q,1,Q->nb[1],Q->nb[2],size_t(T-1)*Q->nb[2]);\n        // For the final causal query all Lk entries are visible.\n        causal_mask=nullptr;\n    }\n    // ---- Permute Q to (hd, T, n_q) for flash-attn ----")
edit("core/attention.h","    attn = ggml_reshape_2d(ctx0, attn, hd * n_q, T);","    attn = ggml_reshape_2d(ctx0, attn, hd * n_q, lc_queries);")
edit_kv("        ggml_tensor* attn = core_attn::kv_self_attn(","        const char* lc_last_opt=std::getenv(\"LIVECHINESE_LAST_QUERY\");\n        lc_prefill::last_query_only=prune&&il+1==hp.llm_n_layers&&lc_last_opt&&*lc_last_opt=='1';\n        ggml_tensor* attn = core_attn::kv_self_attn(")
edit("qwen3_asr.cpp","        if(prune&&il+1==hp.llm_n_layers)\n            cur=ggml_view_2d(ctx0,cur,d,1,cur->nb[1],size_t(T-1)*cur->nb[1]);","        if(prune&&il+1==hp.llm_n_layers&&cur->ne[1]>1)\n            cur=ggml_view_2d(ctx0,cur,d,1,cur->nb[1],size_t(T-1)*cur->nb[1]);")
edit("qwen3_asr.cpp","        cur = ggml_add(ctx0, residual, attn);\n\n        // ---- FFN ----\n        if(prune","        if(lc_prefill::last_query_only){\n            residual=ggml_view_2d(ctx0,residual,d,1,residual->nb[1],size_t(T-1)*residual->nb[1]);\n            lc_prefill::last_query_only=false;\n        }\n        cur = ggml_add(ctx0, residual, attn);\n\n        // ---- FFN ----\n        if(prune")
edit("qwen3_asr.cpp","    lc_decoder_stats[4]+=1;","    const char* lc_last_done=std::getenv(\"LIVECHINESE_LAST_QUERY\");\n    if(n_tokens>1&&!ctx->params.use_gpu&&lc_prune&&*lc_prune=='1'&&lc_last_done&&*lc_last_done=='1')lc_prefill::last_query_calls.fetch_add(1,std::memory_order_relaxed);\n    lc_decoder_stats[4]+=1;")
edit("qwen3_asr.cpp","return i==10?lc_prefill::block_calls.load(std::memory_order_relaxed):","return i==11?lc_prefill::folded_calls.load(std::memory_order_relaxed):i==12?lc_prefill::last_query_calls.load(std::memory_order_relaxed):i==10?lc_prefill::block_calls.load(std::memory_order_relaxed):")
edit("../crisp_audio/src/audio_tower.cpp","    int dim = ctx->lc_dim;","    lc_prefill::cache_hit_frames.fetch_add(keep,std::memory_order_relaxed);\n    lc_prefill::cache_total_frames.fetch_add(T,std::memory_order_relaxed);\n    lc_prefill::cache_window_frames.store(win,std::memory_order_relaxed);\n    int dim = ctx->lc_dim;")
edit("../crisp_audio/src/audio_tower.cpp","extern \"C\" __attribute__((visibility(\"default\"))) unsigned long lc_audio_q3_calls(){return lc_prefill::audio_calls.load(std::memory_order_relaxed);}","extern \"C\" __attribute__((visibility(\"default\"))) unsigned long lc_audio_q3_calls(){return lc_prefill::audio_calls.load(std::memory_order_relaxed);}\nextern \"C\" unsigned long lc_audio_cache_stat(int i){return i==0?lc_prefill::cache_hit_frames.load():i==1?lc_prefill::cache_total_frames.load():lc_prefill::cache_window_frames.load();}")
edit("crispasr_c_api.cpp","extern \"C\" unsigned long lc_audio_q3_calls();","extern \"C\" unsigned long lc_audio_q3_calls();\nextern \"C\" unsigned long lc_audio_cache_stat(int);")
edit("crispasr_c_api.cpp","    if(i==18)return lc_qwen3_decoder_stat(10);","    if(i==18)return lc_qwen3_decoder_stat(10);\n    if(i==19||i==20)return lc_qwen3_decoder_stat(i-8);\n    if(i>=21&&i<=23)return lc_audio_cache_stat(i-21);")

# Count GPU-scheduled projection nodes after a successful graph.
edit("../crisp_audio/src/audio_tower.cpp","    // Diff-harness stage dump: write every captured intermediate as raw F32","    if(!core_cpu_backend::is_cpu(ctx->backend)){\n        for(int j=0;j<ggml_graph_n_nodes(gf);j++){\n            auto* node=ggml_graph_node(gf,j);\n            auto backend=ggml_backend_sched_get_tensor_backend(ctx->sched,node);\n            if(node->op==GGML_OP_MUL_MAT&&backend&&!core_cpu_backend::is_cpu(backend))\n                lc_prefill::gpu_audio_matmuls.fetch_add(1,std::memory_order_relaxed);\n        }\n    }\n    // Diff-harness stage dump: write every captured intermediate as raw F32")
edit("qwen3_asr.cpp","    lc_decoder_stats[4]+=1;","    if(ctx->params.use_gpu){\n        for(int j=0;j<ggml_graph_n_nodes(gf);j++){\n            auto* node=ggml_graph_node(gf,j);\n            auto backend=ggml_backend_sched_get_tensor_backend(ctx->sched,node);\n            if(node->op==GGML_OP_MUL_MAT&&backend&&!core_cpu_backend::is_cpu(backend))\n                lc_prefill::gpu_decoder_matmuls.fetch_add(1,std::memory_order_relaxed);\n        }\n    }\n    lc_decoder_stats[4]+=1;")
edit("qwen3_asr.cpp","return i==11?lc_prefill::folded_calls.load(std::memory_order_relaxed):","return i==13?lc_prefill::gpu_decoder_matmuls.load(std::memory_order_relaxed):i==11?lc_prefill::folded_calls.load(std::memory_order_relaxed):")
edit("../crisp_audio/src/audio_tower.cpp","extern \"C\" unsigned long lc_audio_cache_stat(int i){","extern \"C\" unsigned long lc_audio_gpu_stat(){return lc_prefill::gpu_audio_matmuls.load(std::memory_order_relaxed);}\nextern \"C\" unsigned long lc_audio_cache_stat(int i){")
edit("crispasr_c_api.cpp","extern \"C\" unsigned long lc_audio_cache_stat(int);","extern \"C\" unsigned long lc_audio_cache_stat(int);\nextern \"C\" unsigned long lc_audio_gpu_stat();")
edit("crispasr_c_api.cpp","    if(i>=21&&i<=23)return lc_audio_cache_stat(i-21);","    if(i>=21&&i<=23)return lc_audio_cache_stat(i-21);\n    if(i==24)return lc_audio_gpu_stat();\n    if(i==25)return lc_qwen3_decoder_stat(13);")

# v0.61 model-specific Q8 encoder and lane-packed Q3 decoder counters.
edit("qwen3_asr.cpp","return i==13?lc_prefill::gpu_decoder_matmuls.load(std::memory_order_relaxed):","return i==14?lc_prefill::lane_calls.load(std::memory_order_relaxed):i==13?lc_prefill::gpu_decoder_matmuls.load(std::memory_order_relaxed):")
edit("../crisp_audio/src/audio_tower.cpp","extern \"C\" unsigned long lc_audio_gpu_stat(){","extern \"C\" unsigned long lc_audio_q8_stat(){return lc_prefill::q8_audio_calls.load(std::memory_order_relaxed);}\nextern \"C\" unsigned long lc_audio_gpu_stat(){")
edit("crispasr_c_api.cpp","extern \"C\" unsigned long lc_audio_gpu_stat();","extern \"C\" unsigned long lc_audio_gpu_stat();\nextern \"C\" unsigned long lc_audio_q8_stat();")
edit("crispasr_c_api.cpp","    if(i==25)return lc_qwen3_decoder_stat(13);","    if(i==25)return lc_qwen3_decoder_stat(13);\n    if(i==26)return lc_qwen3_decoder_stat(14);\n    if(i==27)return lc_audio_q8_stat();")

# v0.62 skip only mathematically redundant final inference; fuse prompt greedy.
edit("core/qwen3_stream_model.h","inline thread_local double lc_stream_totals[7] = {};","inline thread_local double lc_stream_totals[7] = {};\ninline thread_local bool lc_natural_stop=false;\ninline thread_local unsigned long lc_final_skips=0;")
edit("core/qwen3_stream_model.h","    if (success)\n        *success = false;","    lc_natural_stop=false;\n    if (success)\n        *success = false;")
edit("core/qwen3_stream_model.h","        if (id == eos_a || id == eos_b || id == wait)\n            break;","        if (id == eos_a || id == eos_b || id == wait){lc_natural_stop=true;break;}")
edit("crispasr_c_api.cpp","                    const auto result =\n                        core_qwen3_stream::step(state->algorithm, state->hooks, state->pending.data(), count, budget);","                    core_qwen3_stream_model::lc_natural_stop=false;\n                    const auto result =\n                        core_qwen3_stream::step(state->algorithm, state->hooks, state->pending.data(), count, budget);\n                    const char* exact_final=std::getenv(\"LIVECHINESE_EXACT_FINAL\");\n                    if(revise&&state->lc_preview_limited&&exact_final&&*exact_final=='1'&&core_qwen3_stream_model::lc_natural_stop){\n                        // Same audio, same greedy prefix and natural stop: a\n                        // larger cap would produce exactly the same result.\n                        state->lc_preview_limited=false;\n                        ++core_qwen3_stream_model::lc_final_skips;\n                    }")
edit("crispasr_c_api.cpp","    if(i==27)return lc_audio_q8_stat();","    if(i==27)return lc_audio_q8_stat();\n    if(i==28)return core_qwen3_stream_model::lc_final_skips;")
edit("qwen3_asr.cpp","extern \"C\" void qwen3_asr_kv_reset(qwen3_asr_context* ctx) {","extern \"C\" int lc_qwen3_greedy_step(qwen3_asr_context*,const float*,int,int);\nextern \"C\" int lc_qwen3_prefill_greedy(qwen3_asr_context*ctx,const float*emb,int n,int dim){\n    if(!ctx||!emb||n<=0||dim<=0)return -1;\n    int keep=0;\n    if(!ctx->params.use_gpu&&ctx->lc_prompt_dim==dim){\n        const int limit=std::min(n-1,std::min(ctx->kv_n_used,int(ctx->lc_prompt_prefix.size()/dim)));\n        while(keep<limit&&std::memcmp(emb+size_t(keep)*dim,ctx->lc_prompt_prefix.data()+size_t(keep)*dim,dim*sizeof(float))==0)++keep;\n    }\n    lc_decoder_stats[0]+=keep;lc_decoder_stats[1]+=n-keep;\n    int id=lc_qwen3_greedy_step(ctx,emb+size_t(keep)*dim,n-keep,keep);\n    if(id>=0){ctx->lc_prompt_prefix.assign(emb,emb+size_t(n)*dim);ctx->lc_prompt_dim=dim;}\n    else ctx->lc_prompt_prefix.clear();\n    return id;\n}\nextern \"C\" void qwen3_asr_kv_reset(qwen3_asr_context* ctx) {")
edit("core/qwen3_stream_model.h","extern \"C\" int lc_qwen3_greedy_step(qwen3_asr_context*,const float*,int,int);","extern \"C\" int lc_qwen3_greedy_step(qwen3_asr_context*,const float*,int,int);\nextern \"C\" int lc_qwen3_prefill_greedy(qwen3_asr_context*,const float*,int,int);")
edit("core/qwen3_stream_model.h","    float* logits = lc_qwen3_prefill(ctx_, emb, prompt_len, pdim, &n_t, &vocab);\n    free(emb);\n    if (!logits)\n        return {};","    const char* fused_prompt=std::getenv(\"LIVECHINESE_FUSED_PROMPT\");\n    const bool fused=fused_prompt&&*fused_prompt=='1';\n    int first_id=fused?lc_qwen3_prefill_greedy(ctx_,emb,prompt_len,pdim):-1;\n    float* logits=fused?nullptr:lc_qwen3_prefill(ctx_,emb,prompt_len,pdim,&n_t,&vocab);\n    free(emb);\n    if(fused?first_id<0:!logits)return {};")
edit("core/qwen3_stream_model.h","    int id = argmax(logits + (size_t)(n_t - 1) * vocab);","    int id = fused?first_id:argmax(logits + (size_t)(n_t - 1) * vocab);")
