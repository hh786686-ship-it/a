#!/usr/bin/env python3
"""Split the independent CNN frontend from encoder attention, caching each
unchanged padded mel chunk exactly. Opt-in CPU only; original graph fallback."""
import pathlib,sys
p=pathlib.Path(sys.argv[1])/"crisp_audio/src/audio_tower.cpp"
s=p.read_text()
def replace(a,b):
    global s
    assert s.count(a)==1,a
    s=s.replace(a,b)
replace("    unsigned long lc_graph_hits=0;","""    unsigned long lc_graph_hits=0;
    bool lc_graph_frontend=false;
    ggml_backend_sched_t lc_conv_sched=nullptr;
    ggml_cgraph* lc_conv_graph=nullptr;
    std::vector<uint8_t> lc_conv_meta;
    std::vector<float> lc_conv_mel, lc_conv_features;
    unsigned long lc_conv_hits=0;
""")
replace("int N_keep, int window_frames = 0) {","int N_keep, int window_frames = 0, bool cached_frontend=false, bool frontend_only=false) {")
replace("""    ggml_tensor* mel = ggml_new_tensor_4d(g, GGML_TYPE_F32, T_chunk, n_mels, 1, num_chunks);
    ggml_set_name(mel, "mel_batched");
    ggml_set_input(mel);

    ggml_tensor* pe_in = ggml_new_tensor_3d(g, GGML_TYPE_F32, d, T_chunk_out_expected, 1);
    ggml_set_name(pe_in, "pe_input");
    ggml_set_input(pe_in);""","""    ggml_tensor* mel=nullptr;
    ggml_tensor* pe_in=nullptr;
    if(!cached_frontend){
        mel=ggml_new_tensor_4d(g,GGML_TYPE_F32,T_chunk,n_mels,1,num_chunks);
        ggml_set_name(mel,"mel_batched");ggml_set_input(mel);
        pe_in=ggml_new_tensor_3d(g,GGML_TYPE_F32,d,T_chunk_out_expected,1);
        ggml_set_name(pe_in,"pe_input");ggml_set_input(pe_in);
    }""")
replace("    if (window_frames <= 0) {","    if (window_frames <= 0 && !frontend_only) {")
replace("    ggml_tensor* cur = ggml_conv_2d(g, w.conv1_w, mel, 2, 2, 1, 1, 1, 1);","""    ggml_tensor* cur=nullptr;
    if(cached_frontend){
        cur=ggml_new_tensor_3d(g,GGML_TYPE_F32,d,T_chunk_out_expected,num_chunks);
        ggml_set_name(cur,"lc_conv_input");ggml_set_input(cur);
    }else{
    cur = ggml_conv_2d(g, w.conv1_w, mel, 2, 2, 1, 1, 1, 1);""")
replace("""    cur = ggml_add(g, cur, pe_in);

    cur = ggml_cont(g, cur);""","""    cur = ggml_add(g, cur, pe_in);
    }
    cur = ggml_cont(g, cur);
    if(frontend_only){
        ggml_set_name(cur,"lc_conv_output");
        ggml_build_forward_expand(gf,cur);ggml_free(g);return gf;
    }""")
anchor="} // namespace\n\n// ===========================================================================\n// Public C API"
assert s.count(anchor)==1
s=s.replace(anchor,r"""// Frontend graph is allocated independently of the main graph. Each CNN
// chunk has identical positional embeddings and no cross-chunk attention.
bool lc_cached_conv(crisp_audio_context*ctx,const std::vector<float>&mel,int chunk_T,int nm,int count,int frames){
    const size_t input_size=size_t(chunk_T)*nm;
    const size_t output_size=size_t(frames)*ctx->hp.d_model;
    if(!ctx->lc_conv_sched){
        auto backend=ctx->backend;
        ctx->lc_conv_sched=ggml_backend_sched_new(&backend,nullptr,1,16384,false,false);
        if(!ctx->lc_conv_sched)return false;
    }
    if(!ctx->lc_conv_graph){
        ctx->lc_conv_meta.resize(ctx->compute_meta.size());
        std::swap(ctx->compute_meta,ctx->lc_conv_meta);
        auto*gf=build_graph_qwen_omni(*ctx,chunk_T,1,frames,frames,0,false,true);
        std::swap(ctx->compute_meta,ctx->lc_conv_meta);
        ggml_backend_sched_reset(ctx->lc_conv_sched);
        if(!ggml_backend_sched_alloc_graph(ctx->lc_conv_sched,gf))return false;
        ctx->lc_conv_graph=gf;
    }
    const size_t old_count=ctx->lc_conv_mel.size()/input_size;
    ctx->lc_conv_features.resize(size_t(count)*output_size);
    auto*gf=ctx->lc_conv_graph;
    for(int c=0;c<count;c++){
        const float*src=mel.data()+size_t(c)*input_size;
        if(size_t(c)<old_count &&
           std::memcmp(src,ctx->lc_conv_mel.data()+size_t(c)*input_size,input_size*sizeof(float))==0){
            ++ctx->lc_conv_hits;continue;
        }
        ggml_backend_tensor_set(ggml_graph_get_tensor(gf,"mel_batched"),src,0,input_size*sizeof(float));
        ggml_backend_tensor_set(ggml_graph_get_tensor(gf,"pe_input"),ctx->sin_pe.data(),0,output_size*sizeof(float));
        if(ggml_backend_sched_graph_compute(ctx->lc_conv_sched,gf)!=GGML_STATUS_SUCCESS){
            ctx->lc_conv_graph=nullptr;ctx->lc_conv_mel.clear();ctx->lc_conv_features.clear();return false;
        }
        ggml_backend_tensor_get(ggml_graph_get_tensor(gf,"lc_conv_output"),ctx->lc_conv_features.data()+size_t(c)*output_size,0,output_size*sizeof(float));
    }
    ctx->lc_conv_mel=mel;
    return true;
}

"""+anchor)
replace("    if (ctx->sched)\n        ggml_backend_sched_free(ctx->sched);","    if(ctx->lc_conv_sched)ggml_backend_sched_free(ctx->lc_conv_sched);\n    if (ctx->sched)\n        ggml_backend_sched_free(ctx->sched);")
replace("    ggml_cgraph* gf=nullptr;\n    if(cache && ctx->lc_acoustic_graph", """    const char*conv_opt=getenv("LIVECHINESE_INCREMENTAL_CONV");
    const bool frontend=conv_opt&&*conv_opt=='1'&&core_cpu_backend::is_cpu(ctx->backend)&&
        !getenv("CRISP_AUDIO_DUMP_STAGES")&&lc_cached_conv(ctx,mel_padded,chunk_T,n_mels,num_chunks,T_chunk_out);
    ggml_cgraph* gf=nullptr;
    if(cache && ctx->lc_acoustic_graph&&ctx->lc_graph_frontend==frontend""")
replace("gf=build_graph_qwen_omni(*ctx,chunk_T,num_chunks,T_chunk_out,N_seq,window_frames);","gf=build_graph_qwen_omni(*ctx,chunk_T,num_chunks,T_chunk_out,N_seq,window_frames,frontend);")
replace("ctx->lc_graph_seq=N_seq;ctx->lc_graph_window=window_frames;","ctx->lc_graph_seq=N_seq;ctx->lc_graph_window=window_frames;ctx->lc_graph_frontend=frontend;")
replace("""    ggml_backend_tensor_set(ggml_graph_get_tensor(gf, "mel_batched"), mel_padded.data(), 0,
                            mel_padded.size() * sizeof(float));""","""    if(frontend){
        ggml_backend_tensor_set(ggml_graph_get_tensor(gf,"lc_conv_input"),ctx->lc_conv_features.data(),0,ctx->lc_conv_features.size()*sizeof(float));
    }else{
    ggml_backend_tensor_set(ggml_graph_get_tensor(gf, "mel_batched"), mel_padded.data(), 0,
                            mel_padded.size() * sizeof(float));""")
replace("""    if (!valid_idx.empty()) {
        ggml_backend_tensor_set""","""    }
    if (!valid_idx.empty()) {
        ggml_backend_tensor_set""")
replace("int crisp_audio_d_model(struct crisp_audio_context* ctx) {", """__attribute__((visibility("default"))) void lc_audio_set_threads(struct crisp_audio_context*ctx,int n){
    if(!ctx||n<1||n==ctx->n_threads)return;
    ctx->n_threads=n;
    core_cpu_backend::set_n_threads(ctx->backend_cpu?ctx->backend_cpu:ctx->backend,n);
}
unsigned long lc_conv_cache_hits(struct crisp_audio_context*ctx){
    return ctx?ctx->lc_conv_hits:0;
}
int crisp_audio_d_model(struct crisp_audio_context* ctx) {""")
p.write_text(s)
