#include "q3_vulkan.h"
#include "packed_q3.h"
#include <random>
#include <iostream>
#include <cmath>
#include <vector>
#include <cstdlib>
#include <memory>
int main(){
    lc_vk::Runtime gpu;gpu.init();
    std::mt19937 gen(713);
    std::uniform_int_distribution<int> bytes(0,255);
    std::uniform_real_distribution<float> values(-1,1);
    unsigned tested=0;
    for(unsigned wg:{32u,64u,128u,164u,264u}){
    if(!gpu.select_workgroup(wg))continue;
    ++tested;
    for(uint32_t cols:{256u,512u,2048u,6144u}){
        const uint32_t rows=67,stride=cols/256*110;
        std::vector<uint8_t>w(size_t(rows)*stride);
        std::vector<float>x(size_t(cols)*8),y(size_t(rows)*8);
        for(auto&b:w)b=uint8_t(bytes(gen));
        for(size_t i=0;i<w.size();i+=110){w[i+108]=uint8_t(bytes(gen));w[i+109]=0x24;}
        for(int pass=0;pass<4;pass++){
            for(auto&a:x)a=values(gen);
            const uint32_t tokens=pass==0?1:pass==1?2:pass==2?4:8;
            if(!gpu.run(w.data(),x.data(),y.data(),rows,cols,stride,tokens))return 2;
            for(uint32_t t=0;t<tokens;t++)for(uint32_t r=0;r<rows;r++){
                const float ref=lc_q3::dot(w.data()+size_t(r)*stride,x.data()+size_t(t)*cols,cols);
                if(!std::isfinite(y[size_t(t)*rows+r])||std::fabs(y[size_t(t)*rows+r]-ref)>0.003f+0.00003f*std::fabs(ref)){
                    std::cerr<<"Mismatch: "<<cols<<" "<<r<<" "<<ref<<" "<<y[size_t(t)*rows+r]<<"\n";return 3;
                }
            }
        }
        gpu.cache.clear();gpu.cached=0;
    }
    }
    if(!tested)return 4;
    {
        gpu.clear_recorded();
        std::vector<uint8_t>w(110*64,0x91);
        for(size_t i=0;i<w.size();i+=110){w[i+108]=0;w[i+109]=0x24;}
        std::vector<float>x(256),y(64);
        const auto before=gpu.replays;
        for(int pass=0;pass<3;pass++){
            for(auto&a:x)a=values(gen);
            if(!gpu.run(w.data(),x.data(),y.data(),64,256,110))return 9;
            for(int r=0;r<64;r++){const float ref=lc_q3::dot(w.data()+size_t(r)*110,x.data(),256);if(std::fabs(y[r]-ref)>0.003f+0.00003f*std::fabs(ref))return 10;}
        }
        if(gpu.replays-before!=2)return 11;
        gpu.clear_recorded();gpu.cache.clear();gpu.cached=0;
        std::cout<<"Verified command replay on changing activations\n";
    }
    if(gpu.host_alignment){
        const size_t align=std::max(size_t(gpu.host_alignment),size_t(64));
        const size_t count=std::max(size_t(1024),align/sizeof(float));
        void* ip=nullptr;void*op=nullptr;
        if(posix_memalign(&ip,align,count*4)||posix_memalign(&op,align,count*4)){std::free(ip);std::free(op);return 5;}
        std::unique_ptr<void,decltype(&std::free)> ib(ip,std::free),ob(op,std::free);
        auto*x=static_cast<float*>(ip);auto*y=static_cast<float*>(op);
        std::vector<uint8_t>w(440*1024,0x91);
        for(size_t i=0;i<w.size();i+=110){w[i+108]=0;w[i+109]=0x24;}
        for(size_t i=0;i<count;i++)x[i]=values(gen);
        if(!gpu.run(w.data(),x,y,1024,1024,440,1,count*4,count*4))return 6;
        for(int r=0;r<1024;r++){float ref=lc_q3::dot(w.data()+size_t(r)*440,x,1024);if(!std::isfinite(y[r])||std::fabs(y[r]-ref)>0.003f+0.00003f*std::fabs(ref))return 7;}
        gpu.cache.clear();gpu.cached=0;
    }
    {
        // Simulate a full resident cache to exercise the two staging slots
        // without allocating 64MB in a tiny numerical test.
        gpu.clear_recorded();gpu.cache.clear();gpu.cached=gpu.limit;
        std::vector<uint8_t>a(110*64,0x31),b(110*64,0x91),c(110*64,0x62);
        for(auto*w:{&a,&b,&c})for(size_t i=0;i<w->size();i+=110){(*w)[i+108]=0;(*w)[i+109]=0x24;}
        std::vector<float>x(256),y(64);
        for(int repeat=0;repeat<4;repeat++)for(auto*w:{&a,&b,&c}){
            for(auto&v:x)v=values(gen);
            if(!gpu.run(w->data(),x.data(),y.data(),64,256,110,1,0,0,true))return 12;
            for(int r=0;r<64;r++){float ref=lc_q3::dot(w->data()+size_t(r)*110,x.data(),256);if(std::fabs(y[r]-ref)>0.003f+0.00003f*std::fabs(ref))return 13;}
        }
        gpu.wait_prefetch();
        if(!gpu.prefetch_hits||!gpu.prefetch_starts)return 14;
        gpu.successors.clear();gpu.previous_weight=nullptr;gpu.cached=0;
        for(auto&st:gpu.stages)st.value={};
        std::cout<<"Double-buffer weight prefetch hits: "<<gpu.prefetch_hits<<" of "<<gpu.prefetch_starts<<" started\n";
    }
    {
        gpu.wait_prefetch();gpu.clear_recorded();gpu.cache.clear();gpu.cached=0;gpu.align_weight_rows=true;
        std::vector<uint8_t>w(110*64,0x91);
        for(size_t i=0;i<w.size();i+=110){w[i+108]=0;w[i+109]=0x24;}
        std::vector<float>x(256),y(64);
        for(auto&v:x)v=values(gen);
        if(!gpu.run(w.data(),x.data(),y.data(),64,256,110))return 15;
        if(gpu.cache.empty()||gpu.cache.back().stride!=128)return 16;
        for(int r=0;r<64;r++){float ref=lc_q3::dot(w.data()+size_t(r)*110,x.data(),256);if(std::fabs(y[r]-ref)>0.003f+0.00003f*std::fabs(ref))return 17;}
        gpu.clear_recorded();gpu.cache.clear();gpu.cached=0;gpu.align_weight_rows=false;
        std::cout<<"Losslessly aligned Q3 row layout matches reference\n";
    }
    std::cout<<"Timeline semaphore submissions: "<<gpu.timeline_value<<" (0 means fence fallback)\n";
    std::cout<<"External host memory imports: input="<<gpu.imported_inputs<<" output="<<gpu.imported_outputs<<" (zero means copied fallback)\n";
    std::cout<<4020*tested<<" GPU projections match CPU reference across "<<tested<<" workgroup sizes\n";
}
