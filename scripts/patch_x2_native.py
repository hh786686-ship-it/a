from pathlib import Path
p=Path("crisp/src/voxtral4b.cpp")
s=p.read_text()
def edit(a,b):
    global s
    assert s.count(a)==1,(a,s.count(a))
    s=s.replace(a,b,1)
edit("    ggml_context* ctx = nullptr;\n    ggml_backend_buffer_t buf = nullptr;","    std::vector<float> x2_language;\n    ggml_context* ctx = nullptr;\n    ggml_backend_buffer_t buf = nullptr;")
edit('    l.output_norm_w = require("output_norm.weight");','''    l.output_norm_w = require("output_norm.weight");
    if (auto* tag = get("x2.language_tag.weight")) {
        if (tag->type != GGML_TYPE_F32 || tag->ne[0] != model.hparams.llm_d_model || tag->ne[1] != 3)
            return false;
        model.x2_language.resize(model.hparams.llm_d_model);
        ggml_backend_tensor_get(tag, model.x2_language.data(), 0, model.x2_language.size()*sizeof(float));
    }''')
edit("    ctx->ada_scales = voxtral4b_compute_ada_scales(ctx, ctx->delay_tokens);","""    if (ctx->model.x2_language.empty()) ctx->ada_scales = voxtral4b_compute_ada_scales(ctx, ctx->delay_tokens);
    else ctx->ada_scales.assign(size_t(ctx->model.hparams.llm_n_layers)*ctx->model.hparams.llm_d_model,1.0f);""")
edit("    bool kv_initialised;","    bool kv_initialised;\n    bool x2_flushed = false;")
edit("static int vox_stream_maybe_prefill(voxtral4b_stream* s) {","""// X2 adaptive interleaving: audio frames and text tokens occupy separate KV positions.
static int x2_forward(voxtral4b_stream* s, const float* embedding) {
    if (s->decode_n_past >= 1024) return -1;
    const auto& tag = s->ctx->model.x2_language;
    std::vector<float> input(embedding, embedding + tag.size());
    for (size_t i=0; i<tag.size(); ++i) input[i] += tag[i];
    int n=0, vocab=0;
    float* logits=voxtral4b_run_llm_kv(s->ctx,input.data(),1,s->decode_n_past,&n,&vocab);
    if (!logits || vocab<=0) { std::free(logits); return -1; }
    int best=int(std::max_element(logits,logits+vocab)-logits);
    std::free(logits);
    ++s->decode_n_past;
    ++s->decode_steps_done;
    return best;
}
static int x2_token(voxtral4b_stream* s, int32_t id) {
    float* emb=voxtral4b_embed_tokens(s->ctx,&id,1);
    if (!emb) return -1;
    int next=x2_forward(s,emb);
    std::free(emb);
    return next;
}
static int x2_drain(voxtral4b_stream* s) {
    if (!s->decode_started) {
        if (s->audio_embeds.empty()) return 0;
        if (!voxtral4b_kv_init(s->ctx,1024)) return -1;
        s->kv_initialised=true;
        voxtral4b_kv_reset(s->ctx);
        if (x2_token(s,1)<0) return -1;
        s->decode_started=true;
        s->prefill_done=true;
    }
    const int d=s->ctx->model.hparams.proj_out_dim;
    while (size_t(s->decode_adapter_pos+1)*d <= s->audio_embeds.size()) {
        const int count=std::min(16,int(s->audio_embeds.size()/d)-s->decode_adapter_pos);
        if (s->decode_n_past+count>1024) return -1;
        const auto& tag=s->ctx->model.x2_language;
        const float* audio=s->audio_embeds.data()+size_t(s->decode_adapter_pos)*d;
        std::vector<float> inputs(audio,audio+size_t(count)*d);
        for(int t=0;t<count;++t) for(int k=0;k<d;++k) inputs[size_t(t)*d+k]+=tag[k];
        int rows=0,vocab=0;
        float* logits=voxtral4b_run_llm_kv(s->ctx,inputs.data(),count,s->decode_n_past,&rows,&vocab);
        if(!logits||rows!=count||vocab<=33){std::free(logits);return -1;}
        int used=count;
        bool emit=false;
        for(int t=0;t<count;++t){
            const float* row=logits+size_t(t)*vocab;
            int best=int(std::max_element(row,row+vocab)-row);
            s->decode_last_argmax_id=best;
            if(best==33){used=t+1;emit=true;break;}
        }
        std::free(logits);
        // Discard speculative suffix logically. Future graph writes overwrite those
        // positions and attention sees only the committed n_past range.
        s->decode_adapter_pos+=used;
        s->decode_n_past+=used;
        s->decode_steps_done+=used;
        s->decode_counter+=used;
        if(!emit) continue;
        int next=x2_token(s,33);
        for(int count=0; count<64 && next!=2; ++count) {
            if(next<0) return -1;
            if(next>=s->ctx->vocab.n_specials) {
                int len=0;
                const uint8_t* bytes=voxtral4b_token_text(s->ctx,next,&len);
                if(bytes && len>0) {
                    s->out_text.append(reinterpret_cast<const char*>(bytes),len);
                    s->out_text_unread.append(reinterpret_cast<const char*>(bytes),len);
                }
            }
            next=x2_token(s,next);
        }
        if(next<0) return -1;
    }
    return 0;
}
static int vox_stream_maybe_prefill(voxtral4b_stream* s) {
    if (!s->ctx->model.x2_language.empty()) return x2_drain(s);""")
edit("static int vox_stream_drain_decode(voxtral4b_stream* s) {","static int vox_stream_drain_decode(voxtral4b_stream* s) {\n    if (!s->ctx->model.x2_language.empty()) return x2_drain(s);")
edit("    s->shutdown_requested = false;","    if (!ctx->model.x2_language.empty()) { s->decoder_thread_enabled=false; s->live_decode_enabled=true; }\n    s->shutdown_requested = false;")
edit('    const bool use_incremental = (getenv("CRISPASR_VOXTRAL4B_STREAM_BATCH_ENCODER") == nullptr);','    const bool use_incremental = !s->ctx->model.x2_language.empty() || (getenv("CRISPASR_VOXTRAL4B_STREAM_BATCH_ENCODER") == nullptr);')
edit("    const int right_pad_total = right_align + kRightPadTokens * kSamplesPerToken;","    const int right_pad_total = right_align + (s->ctx->model.x2_language.empty() ? kRightPadTokens : 4) * kSamplesPerToken;")
edit("    if (N_audio < kStreamingPromptLen) {\n        // Not enough audio","    if (!s->ctx->model.x2_language.empty()) {\n        if (x2_drain(s)<0) return -9;\n        s->out_t1_s=double(s->total_samples_fed)/16000.0;\n        s->has_output=!s->out_text.empty();\n        return 0;\n    }\n    if (N_audio < kStreamingPromptLen) {\n        // Not enough audio")
edit("            if (rc <= 0)\n                break;\n        }\n        if (vox_stream_advance_projector(s) < 0)", "            if (rc < 0) return -6;\n            if (rc == 0) break;\n        }\n        if (vox_stream_advance_projector(s) < 0)")
edit("        if (voxtral4b_stream_feed(s, zeros.data(), left_pad_samples) != 0) {", """        const int saved_chunk = s->chunk_mel_frames;
        if (!ctx->model.x2_language.empty()) s->chunk_mel_frames = 248;
        const int prefix_rc = voxtral4b_stream_feed(s, zeros.data(), left_pad_samples);
        s->chunk_mel_frames = saved_chunk;
        if (prefix_rc != 0) {""")
edit("    if (n_tokens > 1) {\n        // Only take the last token's hidden state for logits", "    if (n_tokens > 1 && m.x2_language.empty()) {\n        // Only take the last token's hidden state for logits")
edit("    float* result = (float*)malloc((size_t)vocab * sizeof(float));\n    ggml_backend_tensor_get(logits_t, result, 0, (size_t)vocab * sizeof(float));\n    if (out_n_tokens)\n        *out_n_tokens = 1;", """    const int rows = ctx->model.x2_language.empty() ? 1 : n_tokens;
    const size_t bytes = size_t(vocab)*rows*sizeof(float);
    float* result = (float*)malloc(bytes);
    if (!result) return nullptr;
    ggml_backend_tensor_get(logits_t, result, 0, bytes);
    if (out_n_tokens)
        *out_n_tokens = rows;""")
p.write_text(s)
print("Applied experimental X2 native interleaved path; reference parity still required.")
