#!/usr/bin/env python3
"""Reuse CPU acoustic encoder graph allocations for identical shapes."""
import pathlib,sys
p=pathlib.Path(sys.argv[1])/"crisp_audio/src/audio_tower.cpp"
s=p.read_text()
def replace(a,b):
    global s
    assert s.count(a)==1,a
    s=s.replace(a,b)
replace("struct crisp_audio_context {","""struct crisp_audio_context {
    ggml_cgraph* lc_acoustic_graph=nullptr;
    int lc_graph_chunks=0, lc_graph_seq=0, lc_graph_window=0;
    unsigned long lc_graph_hits=0;
""")
replace("""    ggml_cgraph* gf = build_graph_qwen_omni(*ctx, chunk_T, num_chunks, T_chunk_out, N_seq, window_frames);
    ggml_backend_sched_reset(ctx->sched);
    if (!ggml_backend_sched_alloc_graph(ctx->sched, gf)) {
        fprintf(stderr, "crisp_audio: failed to alloc encoder graph\\n");
        return nullptr;
    }""","""    const char* opt=getenv("LIVECHINESE_ACOUSTIC_GRAPH_CACHE");
    const bool cache=opt && *opt=='1' && core_cpu_backend::is_cpu(ctx->backend) &&
                      !getenv("CRISP_AUDIO_DUMP_STAGES");
    ggml_cgraph* gf=nullptr;
    if(cache && ctx->lc_acoustic_graph && ctx->lc_graph_chunks==num_chunks &&
       ctx->lc_graph_seq==N_seq && ctx->lc_graph_window==window_frames){
        gf=ctx->lc_acoustic_graph;++ctx->lc_graph_hits;
    }else{
        ctx->lc_acoustic_graph=nullptr;
        ggml_backend_sched_reset(ctx->sched);
        gf=build_graph_qwen_omni(*ctx,chunk_T,num_chunks,T_chunk_out,N_seq,window_frames);
        if(!ggml_backend_sched_alloc_graph(ctx->sched,gf)){
            fprintf(stderr,"crisp_audio: failed to alloc encoder graph\\n");return nullptr;
        }
        if(cache){
            ctx->lc_acoustic_graph=gf;ctx->lc_graph_chunks=num_chunks;
            ctx->lc_graph_seq=N_seq;ctx->lc_graph_window=window_frames;
        }
    }""")
replace('        fprintf(stderr, "crisp_audio: graph compute failed\\n");','        ctx->lc_acoustic_graph=nullptr;\n        fprintf(stderr, "crisp_audio: graph compute failed\\n");')
p.write_text(s)
