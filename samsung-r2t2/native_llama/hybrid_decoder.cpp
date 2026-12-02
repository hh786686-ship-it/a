#include "llama.h"
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <string>
#include <vector>
#include <stdexcept>
#include <memory>
static std::vector<llama_token> tokenize(const llama_vocab *v,const std::string &s) {
    int n=llama_tokenize(v,s.data(),int(s.size()),nullptr,0,false,true);
    if(n>=0) return {};
    std::vector<llama_token> tokens(-n);
    n=llama_tokenize(v,s.data(),int(s.size()),tokens.data(),int(tokens.size()),false,true);
    if(n<0) throw std::runtime_error("tokenization failed");
    tokens.resize(n);return tokens;
}
static std::string piece(const llama_vocab *v,llama_token id) {
    std::vector<char> buf(256);
    int n=llama_token_to_piece(v,id,buf.data(),int(buf.size()),0,true);
    if(n<0){buf.resize(-n);n=llama_token_to_piece(v,id,buf.data(),int(buf.size()),0,true);}
    return n>0?std::string(buf.data(),n):std::string();
}
int main(int argc,char **argv) {
    if(argc<4||argc>5){std::fprintf(stderr,"usage: decoder model.gguf embeddings.bin result.txt [assistant-prefix]\n");return 2;}
    try {
        std::ifstream in(argv[2],std::ios::binary);int32_t frames=0,dim=0;
        in.read(reinterpret_cast<char*>(&frames),4);in.read(reinterpret_cast<char*>(&dim),4);
        if(!in || frames<=0||frames>512||dim<=0||dim>4096) return 3;
        std::vector<float> e(size_t(frames)*dim);
        if(!in.read(reinterpret_cast<char*>(e.data()),e.size()*sizeof(float))) return 3;
        llama_backend_init();
        auto mp=llama_model_default_params();mp.n_gpu_layers=0;
        std::unique_ptr<llama_model,decltype(&llama_model_free)> m(llama_model_load_from_file(argv[1],mp),llama_model_free);
        if(!m||llama_model_n_embd(m.get())!=dim) return 4;
        auto cp=llama_context_default_params();cp.n_ctx=1024;cp.n_batch=128;cp.n_threads=4;cp.n_threads_batch=4;
        std::unique_ptr<llama_context,decltype(&llama_free)> c(llama_init_from_model(m.get(),cp),llama_free);
        if(!c) return 5;
        const auto *v=llama_model_get_vocab(m.get()); const int nv=llama_vocab_n_tokens(v);
        int pos=0;
        auto decode=[&](const llama_token *tokens,const float *emb,int count,bool logits){
            for(int start=0;start<count;start+=128){
                const int n=std::min(128,count-start);
                auto b=llama_batch_init(n,emb?dim:0,1);b.n_tokens=n;
                for(int i=0;i<n;i++){
                    if(emb) std::copy_n(emb+size_t(start+i)*dim,dim,b.embd+size_t(i)*dim);
                    else b.token[i]=tokens[start+i];
                    b.pos[i]=pos+i;b.n_seq_id[i]=1;b.seq_id[i][0]=0;
                    b.logits[i]=logits&&(start+i==count-1);
                }
                const int rc=llama_decode(c.get(),b);llama_batch_free(b);
                if(rc) throw std::runtime_error("llama decode error "+std::to_string(rc));
                pos+=n;
            }
        };
        auto head=tokenize(v,"<|im_start|>system\n<|im_end|>\n<|im_start|>user\n<|audio_start|>");
        auto tail=tokenize(v,std::string("<|audio_end|><|im_end|>\n<|im_start|>assistant\n")+(argc==5?argv[4]:""));
        if(head.empty()||tail.empty()) return 6;
        decode(head.data(),nullptr,int(head.size()),false);
        decode(nullptr,e.data(),frames,false);
        decode(tail.data(),nullptr,int(tail.size()),true);
        std::string bytes=argc==5?argv[4]:"";
        for(int i=0;i<64;i++){
            const float *lg=llama_get_logits_ith(c.get(),-1);
            if(!lg) return 7;
            const auto id=llama_token(std::max_element(lg,lg+nv)-lg);
            if(llama_vocab_is_eog(v,id)) break;
            const auto s=piece(v,id);
            if(s=="<|im_end|>"||s=="<|endoftext|>") break;
            const auto pipe=s.find('|');
            if(pipe!=std::string::npos){bytes+=s.substr(0,pipe);break;}
            bytes+=s;
            decode(&id,nullptr,1,true);
        }
        std::ofstream out(argv[3],std::ios::binary);out<<bytes;
        std::fprintf(stderr,"generated %zu bytes\n",bytes.size());
        return out&&!bytes.empty()?0:8;
    }catch(const std::exception &e){std::fprintf(stderr,"%s\n",e.what());return 9;}
}
