#include "voxtral4b.h"
#include <fstream>
#include <vector>
#include <iostream>
#include <chrono>
int main(int argc,char**argv){
 if(argc!=3)return 2;
 auto p=voxtral4b_context_default_params();p.use_gpu=false;p.n_threads=4;
 auto* c=voxtral4b_init_from_file(argv[1],p);if(!c)return 3;
 auto* s=voxtral4b_stream_open(c,240,15000);if(!s)return 4;
 std::ifstream in(argv[2],std::ios::binary);std::vector<float> x(3840);
 auto start=std::chrono::steady_clock::now();bool first=false;
 auto read=[&](){char buf[16384]={};double a,b;int64_t n;
 if(voxtral4b_stream_get_text(s,buf,sizeof(buf),&a,&b,&n)>0 && buf[0]){
 if(!first){std::cerr<<"first_ms="<<std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now()-start).count()<<"\n";first=true;}
 std::cout<<buf<<std::flush;}};
 while(in.read((char*)x.data(),x.size()*sizeof(float)),in.gcount()>0){
 if(voxtral4b_stream_feed(s,x.data(),in.gcount()/sizeof(float))<0)return 5;read();}
 if(voxtral4b_stream_flush(s)<0)return 6;read();std::cout<<"\n";
 voxtral4b_stream_close(s);voxtral4b_free(c);return first?0:7;
}
