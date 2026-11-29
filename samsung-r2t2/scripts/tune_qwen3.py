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

# Android CPU persistent worker pool and topology-aware affinity (when readable).
edit("qwen3_asr.cpp", "#include <cassert>", "#include <cassert>\n#if defined(__ANDROID__) && !defined(GGML_BACKEND_DL)\n#include <sched.h>\n#include <utility>\n#endif")
edit("qwen3_asr.cpp", "    int kv_n_used = 0;", "    int kv_n_used = 0;\n    ggml_threadpool_t lc_pool = nullptr;")
edit("qwen3_asr.cpp", "    ctx->compute_meta.resize(ggml_tensor_overhead() * 16384 + ggml_graph_overhead_custom(16384, false));", "    ctx->compute_meta.resize(ggml_tensor_overhead() * 16384 + ggml_graph_overhead_custom(16384, false));\n#if defined(__ANDROID__) && !defined(GGML_BACKEND_DL)\n    if (!params.use_gpu && core_cpu_backend::is_cpu(ctx->backend)) {\n        ggml_threadpool_params tp = ggml_threadpool_params_default(ctx->n_threads);\n        cpu_set_t allowed;\n        CPU_ZERO(&allowed);\n        if (sched_getaffinity(0, sizeof(allowed), &allowed) == 0) {\n            std::vector<std::pair<long,int>> ranked;\n            bool known = true;\n            for (int i = 0; i < CPU_SETSIZE && i < GGML_MAX_N_THREADS; ++i) {\n                if (!CPU_ISSET(i, &allowed)) continue;\n                char path[160];\n                snprintf(path, sizeof(path), \"/sys/devices/system/cpu/cpu%d/cpufreq/cpuinfo_max_freq\", i);\n                FILE* f = fopen(path, \"r\");\n                long freq = 0;\n                if (!f || fscanf(f, \"%ld\", &freq) != 1 || freq <= 0) known = false;\n                if (f) fclose(f);\n                ranked.emplace_back(freq, i);\n            }\n            if (known && (int)ranked.size() >= ctx->n_threads) {\n                std::sort(ranked.rbegin(), ranked.rend());\n                for (int i = 0; i < ctx->n_threads; ++i) tp.cpumask[ranked[i].second] = true;\n                tp.strict_cpu = true;\n            }\n        }\n        // A single pool is used serially by the two CPU backends.\n        ctx->lc_pool = ggml_threadpool_new(&tp);\n        if (ctx->lc_pool) {\n            core_cpu_backend::set_threadpool(ctx->backend, ctx->lc_pool);\n            core_cpu_backend::set_threadpool(ctx->backend_cpu, ctx->lc_pool);\n        }\n    }\n#endif")
edit("qwen3_asr.cpp", "    delete ctx;\n}\n\nextern \"C\" char* qwen3_asr_transcribe", "    if (ctx->lc_pool) core_cpu_backend::threadpool_free(ctx->lc_pool);\n    delete ctx;\n}\n\nextern \"C\" char* qwen3_asr_transcribe")
