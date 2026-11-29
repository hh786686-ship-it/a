#include "q3_vulkan.h"
#include "packed_q3.h"
#include <random>
#include <iostream>
#include <cmath>
#include <vector>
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
    std::cout<<4020*tested<<" GPU projections match CPU reference across "<<tested<<" workgroup sizes\n";
}
