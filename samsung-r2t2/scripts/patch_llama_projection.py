#!/usr/bin/env python3
"""Route eligible decoder projections to selected Android-native backend.
Attention, KV state and normalization remain in llama.cpp; original GGUF
weights are decoded in bounded tiles. No new checkpoint or requantization.
"""
import pathlib,sys
p=pathlib.Path(sys.argv[1])/"ggml/src/ggml-cpu/ggml-cpu.c"
s=p.read_text()
marker="void ggml_compute_forward_mul_mat("
assert s.count(marker)==1
s=s.replace(marker,'''extern int lc_projection_active(void);
extern int lc_projection_q3_only(void);
extern int lc_projection_gpu_active(void);
extern int lc_projection_adaptive(void);
extern void lc_projection_plan_begin(const struct ggml_tensor *,const struct ggml_tensor *);
extern int lc_projection_plan_choice(void);
extern void lc_projection_plan_end(const struct ggml_tensor *,const struct ggml_tensor *,const struct ggml_tensor *);
extern int lc_projection_gpu_succeeded(void);
extern int lc_projection_gpu_run(const struct ggml_tensor *,const struct ggml_tensor *,struct ggml_tensor *);
extern int lc_projection_run(const struct ggml_tensor *,const struct ggml_tensor *,struct ggml_tensor *);
extern void lc_projection_prepare(const struct ggml_tensor *);
extern void lc_projection_packed_run(const struct ggml_tensor *,const struct ggml_tensor *,struct ggml_tensor *,int,int);
'''+marker)
start=s.index(marker)
anchor="    const int32_t hint = ggml_get_op_params_i32(dst, 1);"
at=s.index(anchor,start)
s=s[:at]+'''    // All worker threads take the same branch. The selected backend owns
    // the projection; its internal worker pool is independent of GGML's.
    const struct ggml_type_traits * lc_traits = ggml_get_type_traits(src0->type);
    if (lc_projection_active() && !params->use_ref &&
        (!lc_projection_q3_only() || src0->type == GGML_TYPE_Q3_K) &&
        (src0->type == GGML_TYPE_F32 || lc_traits->to_float) &&
        src1->type == GGML_TYPE_F32 && dst->type == GGML_TYPE_F32 &&
        src0->ne[2] == 1 && src0->ne[3] == 1 &&
        src1->ne[2] == 1 && src1->ne[3] == 1 &&
        src0->ne[0] >= 256 && src0->ne[1] >= 64 &&
        ggml_is_contiguous(src0) && ggml_is_contiguous(src1) && ggml_is_contiguous(dst)) {
        if (src0->type == GGML_TYPE_Q3_K && src0->ne[0] % 256 == 0) {
            if (params->ith == 0) lc_projection_prepare(src1);
            ggml_barrier(params->threadpool);
            if (lc_projection_adaptive() && src1->ne[1] <= 16) {
                if (params->ith == 0) lc_projection_plan_begin(src0,src1);
                ggml_barrier(params->threadpool);
                const int choice=lc_projection_plan_choice();
                if(choice==1){
                    if(params->ith==0)lc_projection_gpu_run(src0,src1,dst);
                    ggml_barrier(params->threadpool);
                    if(!lc_projection_gpu_succeeded())lc_projection_packed_run(src0,src1,dst,params->ith,params->nth);
                }else{
                    lc_projection_packed_run(src0,src1,dst,params->ith,params->nth);
                    if(choice==2){
                        ggml_barrier(params->threadpool);
                        if(params->ith==0)lc_projection_plan_end(src0,src1,dst);
                    }
                }
            } else if (lc_projection_gpu_active() && src1->ne[1] <= 16) {
                // One worker owns the queue. Synchronize the result so all CPU
                // workers can share fallback work if the GPU cannot run it.
                if (params->ith == 0) lc_projection_gpu_run(src0,src1,dst);
                ggml_barrier(params->threadpool);
                if (!lc_projection_gpu_succeeded())
                    lc_projection_packed_run(src0,src1,dst,params->ith,params->nth);
            } else {
                lc_projection_packed_run(src0,src1,dst,params->ith,params->nth);
            }
        } else if (params->ith == 0) lc_projection_run(src0,src1,dst);
        ggml_barrier(params->threadpool);
        return;
    }

'''+s[at:]
p.write_text(s)
