from pathlib import Path
import sys
root = Path(sys.argv[1]) / "src"
def edit(path, old, new):
    p = root / path
    s = p.read_text()
    assert s.count(old) == 1, (path, old, s.count(old))
    p.write_text(s.replace(old, new))
edit("qwen3_asr.h", "    int n_threads;", "    int n_threads;\n    int n_gpu_layers;")
edit("qwen3_asr.cpp", "    p.n_threads = 4;", "    p.n_threads = 4;\n    p.n_gpu_layers = -1;")
edit("qwen3_asr.cpp", "ggml_backend_t backend, ggml_backend_t backend_cpu) {", "ggml_backend_t backend, ggml_backend_t backend_cpu, int layer_limit) {")
edit("qwen3_asr.cpp", "int n_gpu_layers_env = -1;", "int n_gpu_layers_env = layer_limit;")
edit("qwen3_asr.cpp", 'if (const char* s = std::getenv("CRISPASR_N_GPU_LAYERS")) {', 'if (const char* s = std::getenv("CRISPASR_N_GPU_LAYERS"); layer_limit < 0 && s) {')
edit("qwen3_asr.cpp", "path, ctx->backend, ctx->backend_cpu))", "path, ctx->backend, ctx->backend_cpu, params.n_gpu_layers))")
edit("qwen3_asr.cpp", "core_gguf::is_gpu_tensor_blk, &threshold,", """[](const char* name, void* data) {
            const int n = *static_cast<int*>(data);
            const int il = core_gguf::blk_layer_of(name);
            // Keep encoder on Vulkan, but large token/output tables on CPU.
            const char* enc = std::getenv("LIVECHINESE_ENCODER_GPU");
            const char* out = std::getenv("LIVECHINESE_OUTPUT_GPU");
            if (out && *out == '1' && std::strcmp(name, "output.weight") == 0) return true;
            return il >= 0 ? il < n : (!enc || *enc != '0') && std::strncmp(name, "audio.", 6) == 0;
        }, &threshold,""")
edit("qwen3_asr.cpp", "fuse_enabled && !blocks.empty()", "fuse_enabled && !(params.use_gpu && params.n_gpu_layers >= 0) && !blocks.empty()")
edit("crispasr_c_api.cpp", "        s->qwen3_ctx = qwen3_asr_init_from_file(model_path, p);", "        p.n_gpu_layers = g_open_n_gpu_layers_tls;\n        s->qwen3_ctx = qwen3_asr_init_from_file(model_path, p);")
edit("crispasr_c_api.cpp", "std::max(4096, (int)ids.size() + q3_max_new + 16)", "std::max(128, (int)ids.size() + q3_max_new + 16)")
print("Applied Qwen3 layer-limit, mixed placement, fusion and cache sizing fixes")

edit("crispasr_c_api.cpp", "#include \"crispasr_session.h\"", "#include \"crispasr_session.h\"\n#include <chrono>\nstatic thread_local double lc_q3_ms[3] = {};\nextern \"C\" __attribute__((visibility(\"default\"))) double livechinese_qwen3_timing_ms(int i) { return i >= 0 && i < 3 ? lc_q3_ms[i] : 0; }")
edit("crispasr_c_api.cpp", "        const bool raon = qwen3_asr_is_raon_speech(s->qwen3_ctx);\n        int N_enc = 0, pdim = 0;", "        auto lc_mark = std::chrono::steady_clock::now();\n        lc_q3_ms[0] = lc_q3_ms[1] = lc_q3_ms[2] = 0;\n        const bool raon = qwen3_asr_is_raon_speech(s->qwen3_ctx);\n        int N_enc = 0, pdim = 0;")
edit("crispasr_c_api.cpp", "            if (mel) {\n                audio_embeds = qwen3_asr_run_encoder", "            lc_q3_ms[0] = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - lc_mark).count();\n            lc_mark = std::chrono::steady_clock::now();\n            if (mel) {\n                audio_embeds = qwen3_asr_run_encoder")
edit("crispasr_c_api.cpp", "        // ChatML prompt: <|im_start|>system", "        lc_q3_ms[1] = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - lc_mark).count();\n        lc_mark = std::chrono::steady_clock::now();\n        // ChatML prompt: <|im_start|>system")
edit("crispasr_c_api.cpp", "        // Detokenize, filtering out qwen3's metadata wrapper tokens", "        lc_q3_ms[2] = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - lc_mark).count();\n        // Detokenize, filtering out qwen3's metadata wrapper tokens")

# Optional Android ONNX encoder, with the original GGUF decoder retained.
if (root / "livechinese_ort.h").exists():
    p = root / "qwen3_asr.cpp"
    s = p.read_text()
    s = '#include "livechinese_ort.h"\n' + s
    p.write_text(s)
    edit("qwen3_asr.cpp", "    crisp_audio_context* ca = qwen3_asr_get_audio(ctx);\n    if (ca) {\n        return crisp_audio_encode", """    if (const char* path = std::getenv("LIVECHINESE_ONNX_ENCODER"); path && *path && n_mels == 128) {
        // Explicitly selected ONNX mode must not silently fall back.
        return lcort::encode(path, mel_features, T_mel, ctx->n_threads, out_N_total, out_proj_dim);
    }
    crisp_audio_context* ca = qwen3_asr_get_audio(ctx);
    if (ca) {
        return crisp_audio_encode""")

# Caption-only CPU greedy decode: retain token selection, omit unused confidence work.
edit("crispasr_c_api.cpp", "            dec = core_greedy_decode::run_with_probs(s->qwen3_ctx, first_tok, first_p, prompt_len_q3,\n                                                     qwen3_asr_embed_tokens, qwen3_asr_run_llm_kv, dec_cfg);", "            if (!raon && !s->use_gpu && dec_cfg.temperature <= 0.0f) {\n                // Captions consume text only. Skip unused vocabulary-wide confidence passes.\n                dec.tokens = core_greedy_decode::run(s->qwen3_ctx, first_tok, prompt_len_q3,\n                                                      qwen3_asr_embed_tokens, qwen3_asr_run_llm_kv, dec_cfg);\n            } else {\n                dec = core_greedy_decode::run_with_probs(s->qwen3_ctx, first_tok, first_p, prompt_len_q3,\n                                                         qwen3_asr_embed_tokens, qwen3_asr_run_llm_kv, dec_cfg);\n            }")

# CPU fixed-bucket single-token graph reuse.
edit("qwen3_asr.cpp", "    int kv_n_used = 0;", "    int kv_n_used = 0;\n    ggml_cgraph* lc_decode_graph = nullptr;\n    std::vector<uint8_t> lc_decode_meta;\n    ggml_backend_sched_t lc_decode_sched = nullptr;\n    int lc_decode_bucket = 0;")
edit("qwen3_asr.cpp", "bool last_token_only = true, bool capture_hidden = false) {", "bool last_token_only = true, bool capture_hidden = false, int fixed_kv_len = 0) {")
edit("qwen3_asr.cpp", "const int Lk = n_past + T; // total cache length after this call", "const int Lk = fixed_kv_len > 0 ? fixed_kv_len : n_past + T; // bounded cache read")
edit("qwen3_asr.cpp", "    if (T > 1) {\n        causal_mask = ggml_new_tensor_2d(ctx0, GGML_TYPE_F16, Lk, T);", "    if (T > 1 || fixed_kv_len > 0) {\n        causal_mask = ggml_new_tensor_2d(ctx0, GGML_TYPE_F16, Lk, T);")
edit("qwen3_asr.cpp", "positions, (T == 1) ? nullptr : causal_mask, ctx->kv_k_l[il], ctx->kv_v_l[il], /*il=*/0, n_past, kvp,\n            b.attn_qkv_w);", "positions, causal_mask, ctx->kv_k_l[il], ctx->kv_v_l[il], /*il=*/0, n_past, kvp,\n            b.attn_qkv_w, fixed_kv_len, fixed_kv_len > 0 ? positions : nullptr);")
edit("qwen3_asr.cpp", "    if (ctx->sched)\n        ggml_backend_sched_free(ctx->sched);", "    if (ctx->lc_decode_sched) ggml_backend_sched_free(ctx->lc_decode_sched);\n    if (ctx->sched)\n        ggml_backend_sched_free(ctx->sched);")
edit("qwen3_asr.cpp", "        ggml_backend_buffer_free(ctx->kv_buf);\n        ggml_free(ctx->kv_ctx);", "        if (ctx->lc_decode_sched) { ggml_backend_sched_free(ctx->lc_decode_sched); ctx->lc_decode_sched = nullptr; }\n        ctx->lc_decode_graph = nullptr; ctx->lc_decode_bucket = 0;\n        ggml_backend_buffer_free(ctx->kv_buf);\n        ggml_free(ctx->kv_ctx);")
edit("qwen3_asr.cpp", "    ctx->kv_n_used = 0;\n\n    if (ctx->params.verbosity", "    ctx->kv_n_used = 0;\n    // Fixed-length masked attention can touch unwritten cache rows. Initialize them.\n    if (!ctx->params.use_gpu) ggml_backend_buffer_clear(ctx->kv_buf, 0);\n    if (ctx->params.verbosity")
edit("qwen3_asr.cpp", "extern \"C\" float* qwen3_asr_run_llm_kv(", "// Dedicated scheduler and metadata for reusable single-token graphs.\nstatic float* lc_cached_decode(qwen3_asr_context* ctx, const float* emb, int pos, int* nt, int* nv) {\n    const int bucket = std::min(ctx->kv_max_ctx, ((pos + 16) / 16) * 16);\n    if (bucket <= pos) return nullptr;\n    const auto& hp = ctx->model.hparams;\n    const int vocab = (int)(hp.llm_lm_head_dim ? hp.llm_lm_head_dim : hp.llm_vocab_size);\n    if (!ctx->lc_decode_sched || ctx->lc_decode_bucket != bucket) {\n        if (ctx->lc_decode_sched) ggml_backend_sched_free(ctx->lc_decode_sched);\n        ggml_backend_t be[] = {ctx->backend};\n        ctx->lc_decode_sched = ggml_backend_sched_new(be, nullptr, 1, 16384, false, false);\n        ctx->lc_decode_graph = nullptr;\n        ctx->lc_decode_bucket = 0;\n        if (!ctx->lc_decode_sched) return nullptr;\n        ctx->lc_decode_meta.resize(ctx->compute_meta.size());\n        std::swap(ctx->lc_decode_meta, ctx->compute_meta);\n        auto* gf = qwen3_asr_build_graph_llm_kv(ctx, 0, 1, true, false, bucket);\n        std::swap(ctx->lc_decode_meta, ctx->compute_meta);\n        if (!ggml_backend_sched_alloc_graph(ctx->lc_decode_sched, gf)) return nullptr;\n        ctx->lc_decode_graph = gf;\n        ctx->lc_decode_bucket = bucket;\n    }\n    auto* gf = ctx->lc_decode_graph;\n    int32_t position = pos;\n    std::vector<ggml_fp16_t> mask(bucket, ggml_fp32_to_fp16(-INFINITY));\n    std::fill(mask.begin(), mask.begin() + pos + 1, ggml_fp32_to_fp16(0.0f));\n    ggml_backend_tensor_set(ggml_graph_get_tensor(gf, \"inputs_embeds\"), emb, 0, hp.llm_d_model * sizeof(float));\n    ggml_backend_tensor_set(ggml_graph_get_tensor(gf, \"positions\"), &position, 0, sizeof(position));\n    ggml_backend_tensor_set(ggml_graph_get_tensor(gf, \"causal_mask\"), mask.data(), 0, mask.size() * sizeof(ggml_fp16_t));\n    if (ggml_backend_sched_graph_compute(ctx->lc_decode_sched, gf) != GGML_STATUS_SUCCESS) return nullptr;\n    float* result = (float*)malloc((size_t)vocab * sizeof(float));\n    if (!result) return nullptr;\n    ggml_backend_tensor_get(ggml_graph_get_tensor(gf, \"logits\"), result, 0, (size_t)vocab * sizeof(float));\n    ctx->kv_n_used = pos + 1;\n    if (nt) *nt = 1;\n    if (nv) *nv = vocab;\n    return result;\n}\n\nextern \"C\" float* qwen3_asr_run_llm_kv(")
edit("qwen3_asr.cpp", "    const int Lk = n_past + n_tokens;\n\n    // Positions [n_past, n_past+T)", "    const int Lk = n_past + n_tokens;\n    if (n_tokens == 1 && !ctx->params.use_gpu && !hp.raon_speech &&\n        ctx->kv_k->type == GGML_TYPE_Q8_0 && ctx->kv_v->type == GGML_TYPE_Q8_0) {\n        if (auto* cached = lc_cached_decode(ctx, inputs_embeds, n_past, out_n_tokens, out_vocab_size)) return cached;\n    }\n\n    // Positions [n_past, n_past+T)")
