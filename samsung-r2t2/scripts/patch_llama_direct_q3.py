#!/usr/bin/env python3
"""Teach pinned llama.cpp to read the original combined CrispASR Q3 GGUF.
Only the in-memory metadata and decoder tensor index are changed.
The original file offsets and all physical bytes remain untouched.
"""
import pathlib,sys
p=pathlib.Path(sys.argv[1])/"src/llama-model-loader.cpp"
s=p.read_text()
anchor="        get_key(llm_kv(LLM_KV_GENERAL_ARCHITECTURE), arch_name, false);"
assert anchor in s
adapter=r"""
        const auto lc_arch = gguf_find_key(metadata, "general.architecture");
        const bool lc_r2t2 = lc_arch >= 0 &&
            std::string(gguf_get_val_str(metadata, lc_arch)) == "qwen3asr";
        if (lc_r2t2) {
            auto u = [&](const char *from, const char *to) {
                const auto key = gguf_find_key(metadata, from);
                if (key < 0 || gguf_get_kv_type(metadata,key) != GGUF_TYPE_UINT32)
                    throw std::runtime_error(std::string("R2T2 missing uint32: ")+from);
                gguf_set_val_u32(metadata,to,gguf_get_val_u32(metadata,key));
            };
            auto f = [&](const char *from, const char *to) {
                const auto key = gguf_find_key(metadata,from);
                if (key < 0 || gguf_get_kv_type(metadata,key) != GGUF_TYPE_FLOAT32)
                    throw std::runtime_error(std::string("R2T2 missing float32: ")+from);
                gguf_set_val_f32(metadata,to,gguf_get_val_f32(metadata,key));
            };
            gguf_set_val_str(metadata,"general.architecture","qwen3");
            u("qwen3asr.llm.n_layers","qwen3.block_count");
            u("qwen3asr.llm.d_model","qwen3.embedding_length");
            u("qwen3asr.llm.n_heads","qwen3.attention.head_count");
            u("qwen3asr.llm.n_kv_heads","qwen3.attention.head_count_kv");
            u("qwen3asr.llm.ff_dim","qwen3.feed_forward_length");
            u("qwen3asr.llm.max_pos","qwen3.context_length");
            u("qwen3asr.llm.head_dim","qwen3.attention.key_length");
            u("qwen3asr.llm.head_dim","qwen3.attention.value_length");
            u("qwen3asr.llm.head_dim","qwen3.rope.dimension_count");
            f("qwen3asr.llm.rope_theta","qwen3.rope.freq_base");
            f("qwen3asr.llm.rms_norm_eps","qwen3.attention.layer_norm_rms_epsilon");
            gguf_set_val_str(metadata,"tokenizer.ggml.pre","qwen2");
            u("qwen3asr.eos_token_id","tokenizer.ggml.eos_token_id");
            u("qwen3asr.pad_token_id","tokenizer.ggml.padding_token_id");
            gguf_set_val_bool(metadata,"tokenizer.ggml.add_bos_token",false);
            if (gguf_find_key(metadata,"tokenizer.ggml.token_type") < 0) {
                const auto k=gguf_find_key(metadata,"tokenizer.ggml.tokens");
                if(k<0) throw std::runtime_error("R2T2 missing token list");
                std::vector<int32_t> types(gguf_get_arr_n(metadata,k),1);
                for(size_t i=0;i<types.size();i++){
                    const std::string token=gguf_get_arr_str(metadata,k,i);
                    if(token.size()>=4 && token.compare(0,2,"<|")==0 &&
                       token.compare(token.size()-2,2,"|>")==0) types[i]=3;
                }
                gguf_set_arr_data(metadata,"tokenizer.ggml.token_type",GGUF_TYPE_INT32,types.data(),types.size());
            }
        }
"""
s=s.replace(anchor,adapter+"\n"+anchor,1)
anchor="            std::string tensor_name = std::string(cur->name);"
assert anchor in s
s=s.replace(anchor,anchor+r"""
            if (lc_r2t2 && tensor_name.rfind("blk.",0)!=0 &&
                tensor_name!="token_embd.weight" && tensor_name!="output_norm.weight" &&
                tensor_name!="output.weight") continue;
""",1)
p.write_text(s)
