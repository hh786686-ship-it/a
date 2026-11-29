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

# Exact unchanged prompt prefix reuse and R2T2 wait termination.
edit("qwen3_asr.cpp", "    int kv_n_used = 0;", "    int kv_n_used = 0;\n    std::vector<float> lc_prompt_prefix;\n    int lc_prompt_dim = 0;")
edit("qwen3_asr.cpp", "        ctx->kv_max_ctx = 0;\n        ctx->kv_n_used = 0;", "        ctx->kv_max_ctx = 0;\n        ctx->kv_n_used = 0;\n        ctx->lc_prompt_prefix.clear();")
edit("qwen3_asr.cpp", "extern \"C\" void qwen3_asr_kv_reset(qwen3_asr_context* ctx) {", "extern \"C\" float* lc_qwen3_prefill(qwen3_asr_context* ctx, const float* embeds, int n, int dim, int* nt, int* nv) {\n    if (!ctx || !embeds || n <= 0 || dim <= 0) return nullptr;\n    int keep = 0;\n    if (!ctx->params.use_gpu && ctx->lc_prompt_dim == dim) {\n        const int limit = std::min(n - 1, std::min(ctx->kv_n_used, (int)(ctx->lc_prompt_prefix.size() / dim)));\n        while (keep < limit && std::memcmp(embeds + (size_t)keep * dim,\n               ctx->lc_prompt_prefix.data() + (size_t)keep * dim, dim * sizeof(float)) == 0) ++keep;\n    }\n    auto* lg = qwen3_asr_run_llm_kv(ctx, embeds + (size_t)keep * dim, n - keep, keep, nt, nv);\n    if (lg) {\n        ctx->lc_prompt_prefix.assign(embeds, embeds + (size_t)n * dim);\n        ctx->lc_prompt_dim = dim;\n    } else ctx->lc_prompt_prefix.clear();\n    return lg;\n}\nextern \"C\" void qwen3_asr_kv_reset(qwen3_asr_context* ctx) {")
edit("qwen3_asr.cpp", "    if (ctx)\n        ctx->kv_n_used = 0;", "    if (ctx) { ctx->kv_n_used = 0; ctx->lc_prompt_prefix.clear(); }")
edit("qwen3_asr.h", "// ---- Forced-alignment API (Qwen3-ForcedAl", "float* lc_qwen3_prefill(struct qwen3_asr_context* ctx, const float* embeds, int n, int dim, int* nt, int* nv);\n\n// ---- Forced-alignment API (Qwen3-ForcedAl")
edit("crispasr_c_api.cpp", "        qwen3_asr_kv_reset(s->qwen3_ctx);\n\n        int n_t = 0, vocab = 0;\n        float* logits = qwen3_asr_run_llm_kv(s->qwen3_ctx, text_embeds, (int)ids.size(), 0, &n_t, &vocab);", "        int n_t = 0, vocab = 0;\n        float* logits = lc_qwen3_prefill(s->qwen3_ctx, text_embeds, (int)ids.size(), pdim, &n_t, &vocab);")
edit("crispasr_c_api.cpp", "                dec.tokens = core_greedy_decode::run(s->qwen3_ctx, first_tok, prompt_len_q3,\n                                                      qwen3_asr_embed_tokens, qwen3_asr_run_llm_kv, dec_cfg);", "                // R2T2 uses the pipe delimiter as its wait boundary.\n                int wait_n = 0;\n                int32_t* wait_ids = qwen3_asr_tokenize(s->qwen3_ctx, \"|\", &wait_n);\n                const int wait_id = wait_ids && wait_n == 1 ? wait_ids[0] : -1;\n                std::free(wait_ids);\n                if (dec_cfg.frequency_penalty > 0.0f) {\n                    dec.tokens = core_greedy_decode::run(s->qwen3_ctx, first_tok, prompt_len_q3,\n                                                        qwen3_asr_embed_tokens, qwen3_asr_run_llm_kv, dec_cfg);\n                } else {\n                    int tok = first_tok, past = prompt_len_q3;\n                    for (int i = 0; i < q3_max_new; ++i) {\n                        if (tok == eos_id || tok == wait_id) break;\n                        const char* piece = qwen3_asr_token_text(s->qwen3_ctx, tok);\n                        if (piece && std::strchr(piece, '|') && piece[0] != '<') break;\n                        dec.tokens.push_back(tok);\n                        if (i + 1 == q3_max_new) break;\n                        float* e = qwen3_asr_embed_tokens(s->qwen3_ctx, &tok, 1);\n                        if (!e) break;\n                        float* lg = qwen3_asr_run_llm_kv(s->qwen3_ctx, e, 1, past++, nullptr, nullptr);\n                        std::free(e);\n                        if (!lg) break;\n                        tok = core_greedy_decode::argmax(lg, vocab);\n                        std::free(lg);\n                    }\n                }")
