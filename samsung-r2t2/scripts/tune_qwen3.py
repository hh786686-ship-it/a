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

# CPU causal prefix reuse: context-owned, exact embedding comparison.
edit("qwen3_asr.cpp", "    int kv_n_used = 0;", "    int kv_n_used = 0;\n    std::vector<float> lc_prefix;")
edit("qwen3_asr.cpp", "        ctx->kv_max_ctx = 0;\n        ctx->kv_n_used = 0;", "        ctx->kv_max_ctx = 0;\n        ctx->kv_n_used = 0;\n        ctx->lc_prefix.clear();")
edit("qwen3_asr.cpp", "    if (ctx)\n        ctx->kv_n_used = 0;\n}", "    if (ctx) {\n        ctx->kv_n_used = 0;\n        ctx->lc_prefix.clear();\n    }\n}")
edit("qwen3_asr.cpp", "extern \"C\" float* qwen3_asr_embed_tokens(", "extern \"C\" float* livechinese_prefix_forward(qwen3_asr_context* ctx, const float* emb, int n, int* nt, int* vocab) {\n    if (!ctx || !emb || n <= 0) return nullptr;\n    const int d = (int)ctx->model.hparams.llm_d_model;\n    int shared = 0;\n    const int limit = std::min(n - 1, std::min(ctx->kv_n_used, (int)(ctx->lc_prefix.size() / d)));\n    while (shared < limit && std::memcmp(emb + (size_t)shared * d, ctx->lc_prefix.data() + (size_t)shared * d, (size_t)d * sizeof(float)) == 0) ++shared;\n    ctx->lc_prefix.clear();\n    float* logits = qwen3_asr_run_llm_kv(ctx, emb + (size_t)shared * d, n - shared, shared, nt, vocab);\n    if (logits) ctx->lc_prefix.assign(emb, emb + (size_t)n * d);\n    else qwen3_asr_kv_reset(ctx);\n    return logits;\n}\n\nextern \"C\" float* qwen3_asr_embed_tokens(")
edit("qwen3_asr.h", "float* qwen3_asr_embed_tokens(struct qwen3_asr_context* ctx, const int32_t* input_ids, int n_tokens);", "float* livechinese_prefix_forward(struct qwen3_asr_context* ctx, const float* emb, int n, int* nt, int* vocab);\nfloat* qwen3_asr_embed_tokens(struct qwen3_asr_context* ctx, const int32_t* input_ids, int n_tokens);")
edit("crispasr_c_api.cpp", "        qwen3_asr_kv_reset(s->qwen3_ctx);\n\n        int n_t = 0, vocab = 0;\n        float* logits = qwen3_asr_run_llm_kv(s->qwen3_ctx, text_embeds, (int)ids.size(), 0, &n_t, &vocab);", "        int n_t = 0, vocab = 0;\n        float* logits;\n        if (!raon && s->beam_size <= 1 && !s->use_gpu) {\n            logits = livechinese_prefix_forward(s->qwen3_ctx, text_embeds, (int)ids.size(), &n_t, &vocab);\n        } else {\n            qwen3_asr_kv_reset(s->qwen3_ctx);\n            logits = qwen3_asr_run_llm_kv(s->qwen3_ctx, text_embeds, (int)ids.size(), 0, &n_t, &vocab);\n        }")
