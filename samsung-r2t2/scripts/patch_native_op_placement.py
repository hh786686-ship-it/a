#!/usr/bin/env python3
"""Opt-in native graph placement candidates for supported non-weight ops.
Compare complete decoder workloads, not isolated GPU kernel timings."""
import pathlib,sys
p=pathlib.Path(sys.argv[1])/"src/llama-context.cpp"
s=p.read_text()
anchor="        const bool full_offload = model.n_gpu_layers() > model.hparams.n_layer_all;"
assert s.count(anchor)==1
s=s.replace(anchor,"""        const char* lc_policy_env=std::getenv("LIVECHINESE_NATIVE_OP_POLICY");
        const int lc_policy=lc_policy_env?std::atoi(lc_policy_env):0;
        if(lc_policy && il>=0 && !cur->view_src && model.n_gpu_layers()>0){
            const auto op=cur->op;
            const bool elementwise=op==GGML_OP_NORM||op==GGML_OP_RMS_NORM||op==GGML_OP_ADD||
                op==GGML_OP_MUL||op==GGML_OP_UNARY;
            const bool attention=op==GGML_OP_ROPE||op==GGML_OP_SOFT_MAX||op==GGML_OP_FLASH_ATTN_EXT;
            const bool prefer_cpu=(elementwise&&(lc_policy&1))||(attention&&(lc_policy&4));
            const bool prefer_gpu=(elementwise&&(lc_policy&2))||(attention&&(lc_policy&8));
            if(prefer_cpu||prefer_gpu){
                for(const auto&backend:backends){
                    const auto type=ggml_backend_dev_type(ggml_backend_get_device(backend.get()));
                    const bool match=prefer_cpu?type==GGML_BACKEND_DEVICE_TYPE_CPU:
                        (type==GGML_BACKEND_DEVICE_TYPE_GPU||type==GGML_BACKEND_DEVICE_TYPE_IGPU);
                    if(match&&ggml_backend_supports_op(backend.get(),cur)){
                        ggml_backend_sched_set_tensor_backend(sched.get(),cur,backend.get());
                        return;
                    }
                }
            }
        }
"""+anchor)
p.write_text("#include <cstdlib>\n"+s)
