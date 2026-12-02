#pragma once
#include "packed_q3.h"
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <dlfcn.h>
#include <iomanip>
#include <map>
#include <mutex>
#include <random>
#include <sched.h>
#include <sstream>
#include <sys/syscall.h>
#include <unistd.h>
#include <vector>
namespace lc_perf {
// API 31+ public scheduling hint, optional on vendor devices. Report actual
// coordinator work; don't pretend that the other GGML threads are included.
struct Hint {
    using Manager=void*(*)();
    using Create=void*(*)(void*,const int32_t*,size_t,int64_t);
    using Report=int(*)(void*,int64_t);
    using Close=void(*)(void*);
    void*lib=nullptr,*session=nullptr;
    Report report_fn=nullptr;Close close_fn=nullptr;
    explicit Hint(int64_t target,bool enabled){
        if(!enabled)return;
        lib=dlopen("libandroid.so",RTLD_NOW|RTLD_LOCAL);if(!lib)return;
        auto manager=reinterpret_cast<Manager>(dlsym(lib,"APerformanceHint_getManager"));
        auto create=reinterpret_cast<Create>(dlsym(lib,"APerformanceHint_createSession"));
        report_fn=reinterpret_cast<Report>(dlsym(lib,"APerformanceHint_reportActualWorkDuration"));
        close_fn=reinterpret_cast<Close>(dlsym(lib,"APerformanceHint_closeSession"));
        if(manager&&create&&report_fn&&close_fn){
            auto mgr=manager();int32_t tid=int32_t(syscall(SYS_gettid));
            if(mgr&&tid>0)session=create(mgr,&tid,1,target);
        }
    }
    ~Hint(){if(session&&close_fn)close_fn(session);if(lib)dlclose(lib);}
    void report(double ms){if(session&&report_fn&&ms>0)report_fn(session,int64_t(ms*1000000.0));}
    bool active()const{return session!=nullptr;}
    Hint(const Hint&)=delete;Hint&operator=(const Hint&)=delete;
};
struct Sample{int cpu;double dot_ns,l2_ns,large_ns;};
inline std::vector<Sample> probe(){
    static std::mutex mu;static std::vector<Sample> cache;static cpu_set_t cached_affinity{};
    std::lock_guard<std::mutex>lock(mu);
    cpu_set_t original;CPU_ZERO(&original);
    if(sched_getaffinity(0,sizeof(original),&original))return {};
    if(!cache.empty()&&CPU_EQUAL(&original,&cached_affinity))return cache;
    struct Restore{cpu_set_t mask;~Restore(){sched_setaffinity(0,sizeof(mask),&mask);}}restore{original};
    std::vector<Sample> result;
    constexpr int k=2048;
    std::vector<uint8_t>w(k/256*110,0x91);
    for(size_t i=0;i<w.size();i+=110){w[i+108]=0;w[i+109]=0x24;}
    std::vector<float>x(k);for(int i=0;i<k;i++)x[i]=float(i%19-9)/9;
    std::vector<lc_q3::Activation16>q(k/16);lc_q3::quantize(x.data(),q.data(),k);
    auto chain=[](size_t bytes){
        const size_t n=bytes/sizeof(uint32_t);std::vector<uint32_t>order(n),next(n);
        for(size_t i=0;i<n;i++)order[i]=uint32_t(i);
        std::mt19937 gen(17);std::shuffle(order.begin(),order.end(),gen);
        for(size_t i=0;i<n;i++)next[order[i]]=order[(i+1)%n];
        return next;
    };
    auto small=chain(128*1024),large=chain(2*1024*1024);
    using Clock=std::chrono::steady_clock;
    auto latency=[](const std::vector<uint32_t>&a){
        volatile uint32_t index=0;
        for(size_t i=0;i<a.size();i++)index=a[index];
        auto start=Clock::now();
        for(int i=0;i<65536;i++)index=a[index];
        return std::chrono::duration<double,std::nano>(Clock::now()-start).count()/65536.0;
    };
    for(int cpu=0;cpu<CPU_SETSIZE;cpu++){
        if(!CPU_ISSET(cpu,&original))continue;
        cpu_set_t one;CPU_ZERO(&one);CPU_SET(cpu,&one);
        if(sched_setaffinity(0,sizeof(one),&one))continue;
        volatile float sum=0;
        for(int i=0;i<16;i++)sum+=lc_q3::dot_sdot(w.data(),q.data(),k);
        auto start=Clock::now();
        for(int i=0;i<128;i++){x[0]=float(i%11);lc_q3::quantize(x.data(),q.data(),k);sum+=lc_q3::dot_sdot(w.data(),q.data(),k);}
        auto dot=std::chrono::duration<double,std::nano>(Clock::now()-start).count()/128.0;
        result.push_back({cpu,dot,latency(small),latency(large)});
    }
    cache=result;cached_affinity=original;return result;
}
inline std::string report(){
    std::ostringstream out;out<<"CPU microbenchmark (not speech latency)\n";
#if defined(__ARM_FEATURE_DOTPROD)
    out<<"SDOT compiled: yes\n";
#else
    out<<"SDOT compiled: no\n";
#endif
    for(auto s:probe())out<<std::fixed<<std::setprecision(1)<<"CPU "<<s.cpu<<": Q3 dot + quant "<<s.dot_ns/1000<<" us; 128 KiB "<<s.l2_ns<<" ns; 2 MiB "<<s.large_ns<<" ns\n";
    return out.str();
}
}
