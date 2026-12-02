#include "llama.h"
#include <cmath>
#include <cstdio>
#include <vector>
int main(int argc,char **argv) {
    if(argc!=2) return 2;
    llama_backend_init();
    auto mp=llama_model_default_params(); mp.n_gpu_layers=0;
    auto *m=llama_model_load_from_file(argv[1],mp);
    if(!m) return 3;
    auto cp=llama_context_default_params(); cp.n_ctx=256; cp.n_batch=64; cp.n_threads=4; cp.n_threads_batch=4;
    auto *c=llama_init_from_model(m,cp);
    if(!c) { llama_model_free(m); return 4; }
    const int dim=llama_model_n_embd(m);
    auto b=llama_batch_init(2,dim,1);
    b.n_tokens=2;
    for(int i=0;i<2;i++){
        for(int j=0;j<dim;j++) b.embd[i*dim+j]=float((j%17)-8)*0.001f;
        b.pos[i]=i; b.n_seq_id[i]=1; b.seq_id[i][0]=0; b.logits[i]=(i==1);
    }
    int rc=llama_decode(c,b);
    auto *logits=rc==0?llama_get_logits_ith(c,-1):nullptr;
    const int vocab=llama_vocab_n_tokens(llama_model_get_vocab(m));
    bool ok=logits && vocab>0;
    if(ok) for(int i=0;i<vocab;i++) if(!std::isfinite(logits[i])) {ok=false;break;}
    std::printf("Embedding-input decoder smoke test: %s; vocab=%d dim=%d\n",ok?"PASS":"FAIL",vocab,dim);
    llama_batch_free(b);llama_free(c);llama_model_free(m);llama_backend_free();
    return ok?0:5;
}
