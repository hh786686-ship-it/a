#include "voxtral4b.h"
#include <fstream>
#include <iostream>
#include <vector>
#include <chrono>
#include <algorithm>
#include <cstdlib>
int main(int argc,char** argv){
 if(argc!=4)return 2;
 setenv("CRISPASR_VOXTRAL4B_FUSED_QKV","0",1);
 setenv("CRISPASR_VOXTRAL4B_STREAM_CHUNK_MS","960",1);
 auto p=voxtral4b_context_default_params();p.n_threads=4;p.use_gpu=false;p.flash_attn=false;
 auto* c=voxtral4b_init_from_file(argv[1],p);if(!c)return 3;
 std::ifstream f(argv[2],std::ios::binary);std::vector<float> pcm;int16_t x;
 while(f.read(reinterpret_cast<char*>(&x),2))pcm.push_back(x/32768.f);
 if(pcm.empty())return 4;
 auto t=std::chrono::steady_clock::now();
 auto* s=voxtral4b_stream_open(c,960,8000);if(!s)return 5;
 auto warm=std::chrono::steady_clock::now();
 std::string text;char out[32768];
 auto collect=[&](){int n=voxtral4b_stream_get_text(s,out,sizeof(out),nullptr,nullptr,nullptr);if(n>0)text.append(out,n);return n;};
 for(size_t i=0;i<pcm.size();i+=15360){int n=std::min<size_t>(15360,pcm.size()-i);int rc=voxtral4b_stream_feed(s,pcm.data()+i,n);if(rc<0){std::cerr<<"feed "<<rc;return 6;}if(collect()<0)return 7;}
 if(voxtral4b_stream_flush(s)<0)return 8;
 if(collect()<0)return 9;
 auto end=std::chrono::steady_clock::now();
 std::ofstream(argv[3],std::ios::binary)<<text;
 std::cout<<"audio_s="<<pcm.size()/16000.0<<" warm_s="<<std::chrono::duration<double>(warm-t).count()<<" decode_s="<<std::chrono::duration<double>(end-warm).count()<<" bytes="<<text.size()<<std::endl;
 voxtral4b_stream_close(s);voxtral4b_free(c);
 return text.empty()?10:0;
}
