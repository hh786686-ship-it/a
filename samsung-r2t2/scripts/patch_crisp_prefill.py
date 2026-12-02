#!/usr/bin/env python3
from pathlib import Path
import sys
root=Path(sys.argv[1])/"src"
def edit(path,old,new):
    p=root/path;s=p.read_text()
    assert s.count(old)==1,(path,old,s.count(old))
    p.write_text(s.replace(old,new))
for name in ["core/attention.h","core/ffn.h"]:
    p=root/name;s=p.read_text()
    p.write_text('#include "lc_q3_prefill.h"\n'+s.replace("ggml_mul_mat(", "lc_prefill::mul("))
p=root/"qwen3_asr.cpp"
p.write_text('#include "core/lc_q3_prefill.h"\n'+p.read_text())
edit("qwen3_asr.cpp",
    "    ggml_cgraph* gf = qwen3_asr_build_graph_llm_kv(ctx, n_past, n_tokens,true,false,greedy_id!=nullptr);",
    """    const char* batch_opt=std::getenv("LIVECHINESE_Q3_BATCH_PREFILL");
    lc_prefill::enabled=!ctx->params.use_gpu&&batch_opt&&*batch_opt=='1'&&lc_prefill::supported();
    const char* tile_opt=std::getenv("LIVECHINESE_Q3_PREFILL_TILE8");
    lc_prefill::wide=tile_opt&&*tile_opt=='1';
    lc_prefill::planned=0;
    ggml_cgraph* gf = qwen3_asr_build_graph_llm_kv(ctx, n_past, n_tokens,true,false,greedy_id!=nullptr);
    lc_prefill::enabled=false;""")
edit("qwen3_asr.cpp","    lc_decoder_stats[4]+=1;","    lc_prefill::executed+=lc_prefill::planned;\n    lc_decoder_stats[4]+=1;")
edit("qwen3_asr.cpp",'extern "C" double lc_qwen3_decoder_stat(int i){return i>=0&&i<7?lc_decoder_stats[i]:0;}',
    'extern "C" double lc_qwen3_decoder_stat(int i){return i==10?lc_prefill::block_calls.load(std::memory_order_relaxed):i==7?lc_prefill::decoder_calls.load(std::memory_order_relaxed):i>=0&&i<7?lc_decoder_stats[i]:0;}')
edit("crispasr_c_api.cpp","if(i>=7&&i<14)return lc_qwen3_decoder_stat(i-7);","if(i>=7&&i<15)return lc_qwen3_decoder_stat(i-7);")
edit("qwen3_asr.cpp","if (!ctx->params.use_gpu && ctx->lc_prompt_dim == dim) {",
    """const char* gpu_prefix=std::getenv("LIVECHINESE_GPU_PREFIX");
    if ((!ctx->params.use_gpu || (gpu_prefix&&*gpu_prefix=='1')) && ctx->lc_prompt_dim == dim) {""")

# Honor explicit placement for the separate audio tower.
edit("qwen3_asr.cpp","    p.use_gpu = ctx->params.use_gpu;",
    """    const char* encoder_gpu=std::getenv("LIVECHINESE_ENCODER_GPU");
    const char* isolated=std::getenv("LIVECHINESE_ENCODER_INDEPENDENT");
    p.use_gpu = isolated&&*isolated=='1'&&encoder_gpu ? *encoder_gpu=='1' : ctx->params.use_gpu && (!encoder_gpu || *encoder_gpu!='0');""")

# Apply the same lossless packed Q3 matrix kernel to eligible encoder
# projections only. Other quantization types and opaque/GPU weights fall back.
p=root/"../crisp_audio/src/audio_tower.cpp"
s=p.read_text()
s='#include "core/lc_q3_prefill.h"\n'+s.replace("ggml_mul_mat(", "lc_prefill::audio_mul(")
s+='\nextern "C" __attribute__((visibility("default"))) unsigned long lc_audio_q3_calls(){return lc_prefill::audio_calls.load(std::memory_order_relaxed);}\n'
p.write_text(s)
edit("crispasr_c_api.cpp",'extern "C" double lc_qwen3_decoder_stat(int);',
    'extern "C" double lc_qwen3_decoder_stat(int);\nextern "C" unsigned long lc_audio_q3_calls();')
edit("crispasr_c_api.cpp","if(i>=7&&i<15)return lc_qwen3_decoder_stat(i-7);",
    "if(i>=7&&i<15)return lc_qwen3_decoder_stat(i-7);\n    if(i==15)return lc_audio_q3_calls();")

edit("crispasr_c_api.cpp","    if(i==15)return lc_audio_q3_calls();","    if(i==15)return lc_audio_q3_calls();\n    if(i==18)return lc_qwen3_decoder_stat(10);")
