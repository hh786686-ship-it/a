#!/usr/bin/env python3
"""Enable the existing CrispASR R2T2 GGUF in the pinned audio.cpp source.
Only logical tensor names change; no checkpoint bytes are rewritten.
"""
import pathlib
import sys

root = pathlib.Path(sys.argv[1])
layout = sys.argv[2] if len(sys.argv) > 2 else "hf"
assert layout in ("hf", "thinker")
audio = "model.audio_tower" if layout == "hf" else "thinker.audio_tower"
text = "model.language_model" if layout == "hf" else "thinker.model"
proj = "model.multi_modal_projector" if layout == "hf" else audio
direct = {"token_embd.weight": text+".embed_tokens.weight",
          "output_norm.weight": text+".norm.weight",
          "output.weight": "lm_head.weight" if layout == "hf" else "thinker.lm_head.weight"}
for i in range(1, 4):
    for part in ("weight", "bias"):
        direct[f"audio.conv.{i}.{part}"] = f"{audio}.conv2d{i}.{part}"
for name in ("conv_out", "ln_post"):
    for part in ("weight", "bias"):
        direct[f"audio.{name}.{part}"] = f"{audio}.{name}.{part}"
for i in (1, 2):
    for part in ("weight", "bias"):
        direct[f"audio.proj{i}.{part}"] = f"{proj}." + (f"linear_{i}" if layout == "hf" else f"proj{i}") + "." + part
audio_map = {"attn_norm":"self_attn_layer_norm", "attn_q":"self_attn.q_proj",
             "attn_k":"self_attn.k_proj", "attn_v":"self_attn.v_proj",
             "attn_out":"self_attn.out_proj", "ffn_norm":"final_layer_norm",
             "ffn_up":"fc1", "ffn_down":"fc2"}
text_map = {"attn_norm":"input_layernorm", "attn_q":"self_attn.q_proj",
            "attn_k":"self_attn.k_proj", "attn_v":"self_attn.v_proj",
            "attn_output":"self_attn.o_proj", "attn_q_norm":"self_attn.q_norm",
            "attn_k_norm":"self_attn.k_norm", "ffn_norm":"post_attention_layernorm",
            "ffn_gate":"mlp.gate_proj", "ffn_up":"mlp.up_proj", "ffn_down":"mlp.down_proj"}

def cpp_pairs(items):
    return ",\n        ".join('{"'+k+'", "'+v+'"}' for k,v in items.items())

helper = """
// Compatibility for the original LiveChinese Q3 GGUF. The physical name,
// dtype, data offset, and byte range remain unchanged.
static std::string lc_r2t2_alias(const std::string &name) {
    static const std::pair<const char*, const char*> direct[] = {
        """ + cpp_pairs(direct) + """
    };
    for (const auto &kv : direct) if (name == kv.first) return kv.second;
    const bool audio = name.rfind("audio.blk.", 0) == 0;
    if (!audio && name.rfind("blk.", 0) != 0) return name;
    const size_t start = audio ? 10 : 4;
    const size_t end = name.find('.', start);
    if (end == std::string::npos || end == start) return name;
    const auto layer = name.substr(start, end-start);
    if (layer.find_first_not_of("0123456789") != std::string::npos) return name;
    const size_t part = name.rfind('.');
    if (part <= end) return name;
    const auto field = name.substr(end+1, part-end-1);
    const auto suffix = name.substr(part);
    static const std::pair<const char*, const char*> audio_fields[] = {
        """ + cpp_pairs(audio_map) + """
    };
    static const std::pair<const char*, const char*> text_fields[] = {
        """ + cpp_pairs(text_map) + """
    };
    if (audio) {
        for (const auto &kv : audio_fields) if (field == kv.first)
            return std::string("LC_AUDIO_PREFIX") + layer + "." + kv.second + suffix;
    } else {
        for (const auto &kv : text_fields) if (field == kv.first)
            return std::string("LC_TEXT_PREFIX") + layer + "." + kv.second + suffix;
    }
    return name;
}
"""
# The prefix strings above are emitted as ordinary C++ literals.
helper = helper.replace('LC_AUDIO_PREFIX', audio+'.layers.').replace('LC_TEXT_PREFIX', text+'.layers.')
def edit(path, old, new):
    p = root / path
    s = p.read_text()
    if s.count(old) != 1:
        raise RuntimeError(f"Expected exactly one patch anchor in {path}: {old[:100]}")
    p.write_text(s.replace(old, new))

p = "src/framework/assets/tensor_source.cpp"
edit(p, "struct GgufTensorInfo {", helper + "\nstruct GgufTensorInfo {")
edit(p, "                info.type = gguf_get_tensor_type(gguf, i);",
     """                if (logical_names_key < 0 &&
                    source_path_.filename() == "confucius4-r2t2-q3_k.gguf")
                    info.logical_name = lc_r2t2_alias(info.physical_name);
                info.type = gguf_get_tensor_type(gguf, i);""")
p = "src/community_models/confucius4_r2t2/assets.cpp"
edit(p, "std::array<std::string_view, 7> kSupported", "std::array<std::string_view, 8> kSupported")
edit(p, '"f32", "f16", "bf16", "q8_0", "q2_k", "q4_k", "q6_k"}',
        '"f32", "f16", "bf16", "q8_0", "q2_k", "q3_k", "q4_k", "q6_k"}')
edit(p, "f32/f16/bf16/q8_0/q2_k/q4_k/q6_k weights",
        "f32/f16/bf16/q8_0/q2_k/q3_k/q4_k/q6_k weights")
print("Patched audio.cpp Q3 compatibility; inference still requires validation.")

# Android's vendored protobuf-lite uses __android_log_write. Link log after
# the static dependency archives, and keep the C ABI SONAME Android-compatible.
p = root / "CMakeLists.txt"
with p.open("a") as f:
    f.write("""
if(ANDROID AND TARGET audiocpp)
    target_link_libraries(audiocpp PRIVATE log)
    set_target_properties(audiocpp PROPERTIES NO_SONAME OFF VERSION "" SOVERSION "")
endif()
""")
