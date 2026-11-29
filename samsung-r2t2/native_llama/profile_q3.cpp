#include "packed_q3.h"
#include <chrono>
#include <cstdint>
#include <iostream>
#include <vector>
#include <cmath>
#include <random>
#include <algorithm>
int main(){
    std::mt19937 gen(1701);
    std::uniform_real_distribution<float> values(-1,1);
    double checksum=0,max_error=0;
    auto start=std::chrono::steady_clock::now();
    for(int k:{1024,2048,3072,6144}){
        constexpr int rows=128;
        const size_t stride=size_t(k/256)*110;
        std::vector<uint8_t>w(rows*stride);
        for(auto&v:w)v=uint8_t(gen());
        for(size_t i=0;i<w.size();i+=110){w[i+108]=0;w[i+109]=0x24;}
        std::vector<float>x(size_t(k)*4),y(4);
        std::vector<lc_q3::Activation16> qa(k/16);
        std::vector<lc_q3::RepackedBlock> repacked(size_t(rows)*k/256);
        lc_q3::repack(w.data(),repacked.data(),int(repacked.size()));
        for(int pass=0;pass<6;pass++){
            for(auto&v:x)v=values(gen);
            lc_q3::quantize(x.data(),qa.data(),k);
            for(int r=0;r<rows;r+=4){
                lc_q3::dot4(w.data()+r*stride,stride,x.data(),k,y.data());
                for(int j=0;j<4;j++){
                    const auto*p=w.data()+(r+j)*stride;
                    const float ref=lc_q3::dot(p,x.data(),k);
                    float packed=lc_q3::repacked_dot(repacked.data()+size_t(r+j)*k/256,x.data(),k);
                    const float error=std::max(std::fabs(ref-y[j]),std::fabs(ref-packed));
                    max_error=std::max(max_error,double(error));
                    if(!std::isfinite(error)||error>0.003f+0.00003f*std::fabs(ref))return 2;
                    checksum+=ref+packed+lc_q3::dot_sdot(p,qa.data(),k);
                }
                lc_q3::panel_dot(w.data()+r*stride,x.data(),y.data(),k,4,1);
                for(auto a:y)checksum+=a;
            }
        }
    }
    std::cout.precision(16);
    std::cout<<"checksum="<<checksum<<" max_error="<<max_error<<" ms="<<
        std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-start).count()<<"\n";
    return std::isfinite(checksum)?0:3;
}
