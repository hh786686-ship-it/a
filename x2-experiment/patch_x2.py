from pathlib import Path
import sys
p=Path(sys.argv[1])/'src/voxtral4b.cpp'
s=p.read_text()
def replace(a,b):
 global s
 if s.count(a)!=1: raise RuntimeError("anchor mismatch: "+a[:100])
 s=s.replace(a,b)
# This branch is exclusively X2: identity AdaRMS conditioning.
replace('std::vector<float> all_scales((size_t)n_layers * d, 0.0f);','std::vector<float> all_scales((size_t)n_layers * d, 1.0f);\n    return all_scales;')
# BOS is a separate LM step; audio embeddings are never added to token embeddings.
replace('    if (N_audio < kStreamingPromptLen)\n        return 0;', '    if (N_audio < 1)\n        return 0;\n    int32_t bos = 1;\n    float* emb = voxtral4b_embed_tokens(s->ctx, &bos, 1);\n    if (!emb) return -1;\n    if (!voxtral4b_kv_init(s->ctx, 2048)) { std::free(emb); return -2; }\n    s->kv_initialised = true;\n    voxtral4b_kv_reset(s->ctx);\n    int nt=0, nv=0;\n    float* logits=voxtral4b_run_llm_kv(s->ctx, emb, 1, 0, &nt, &nv);\n    std::free(emb);\n    if (!logits) return -3;\n    std::free(logits);\n    s->decode_n_past=1;\n    s->decode_adapter_pos=0;\n    s->prefill_done=true;\n    s->decode_started=true;\n    return 0;')
a=s.index('    if (s->decode_logits.empty() || s->decode_out_vocab <= 0)',s.index('static int vox_stream_drain_decode('))
b=s.index('\n    return 0;\n}',a)
s=s[:a]+'''    // X2 LISTEN: consume exactly one audio frame. DECODE: text-only
    // forwards, until EOS (which terminates a word, not the stream).
    auto forward = [&](const float* emb)->int {
        if (s->decode_n_past >= 2048) return -10;
        int nt=0,nv=0;
        float* logits=voxtral4b_run_llm_kv(s->ctx,emb,1,s->decode_n_past,&nt,&nv);
        if (!logits || nv<=0) { std::free(logits); return -11; }
        int best=0;
        for(int i=1;i<nv;i++) if(logits[i]>logits[best]) best=i;
        std::free(logits);
        ++s->decode_n_past; ++s->decode_steps_done;
        return best;
    };
    auto token_forward = [&](int32_t id)->int {
        float* emb=voxtral4b_embed_tokens(s->ctx,&id,1);
        if(!emb) return -12;
        int out=forward(emb); std::free(emb); return out;
    };
    while(s->decode_adapter_pos < N_audio) {
        int best=forward(s->audio_embeds.data()+(size_t)s->decode_adapter_pos*proj_out);
        if(best<0) return best;
        ++s->decode_adapter_pos;
        if(best!=33) continue;
        best=token_forward(33);
        for(int count=0;count<64;count++) {
            if(best<0) return best;
            if(best==2) break;
            if(best>=1000) {
                int len=0;
                const uint8_t* bytes=voxtral4b_token_text(s->ctx,best,&len);
                if(bytes && len>0) {
                    std::string piece(reinterpret_cast<const char*>(bytes),(size_t)len);
                    for(size_t i=0;i<piece.size();i++) {
                        if((unsigned char)piece[i]==0xe2 && i+2<piece.size() &&
                           (unsigned char)piece[i+1]==0x96 && (unsigned char)piece[i+2]==0x81) {
                            s->out_text+=' '; s->out_text_unread+=' '; i+=2;
                        } else { s->out_text+=piece[i]; s->out_text_unread+=piece[i]; }
                    }
                }
            }
            best=token_forward(best);
        }
    }'''+s[b:]
# Reuse X2 BOS prefill even for short flushes. No batch fallback in experiment.
replace('    if (N_audio < kStreamingPromptLen) {\n        // Not enough audio for even the streaming prompt.\n        return 1;\n    }','    if (N_audio < 1) return 1;')
replace('    constexpr int kMaxNewTokens = 512;\n    if (!s->prefill_done) {','    if (vox_stream_maybe_prefill(s)<0) return -8;\n    constexpr int kMaxNewTokens = 512;\n    if (!s->prefill_done) {')
replace('    s->live_decode_enabled = (getenv("CRISPASR_VOXTRAL4B_STREAM_LIVE") != nullptr);','    s->live_decode_enabled = true;')
replace('    s->decoder_thread_enabled = (getenv("CRISPASR_VOXTRAL4B_STREAM_DECODER_THREAD") != nullptr);','    s->decoder_thread_enabled = false;')
p.write_text(s)
