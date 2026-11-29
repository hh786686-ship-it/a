#include "ggml.h"
#include "ggml-backend.h"
#include "packed_q3.h"
#include "q3_vulkan.h"
#include "nnapi_projection.h"
#include "onnxruntime_c_api.h"
#include "lc_gemm_model.h"
#include <MNN/expr/ExprCreator.hpp>
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <cstdlib>
#include <dlfcn.h>
#include <memory>
#include <mutex>
#include <array>
#include <chrono>
#include <limits>
#include <unordered_map>
#include <stdexcept>
#include <string>
#include <vector>

extern "C" int lc_tvm_mm(const float*,const float*,float*,int,int,int);
namespace {
int selected=0,threads=4;
std::atomic<unsigned long> calls{0},packed_calls{0},runtime_calls{0};
std::string failure;
struct OrtProjection {
    void *lib=nullptr;
    const OrtApi *api=nullptr;
    OrtEnv* env=nullptr;
    OrtSession* session=nullptr;
    OrtMemoryInfo* memory=nullptr;
    void check(OrtStatus* status){
        if(!status)return;
        std::string error=api->GetErrorMessage(status);
        api->ReleaseStatus(status);throw std::runtime_error(error);
    }
    ~OrtProjection(){
        if(api){if(session)api->ReleaseSession(session);if(memory)api->ReleaseMemoryInfo(memory);if(env)api->ReleaseEnv(env);}
        if(lib)dlclose(lib);
    }
    void init(){
        lib=dlopen("libonnxruntime.so",RTLD_NOW|RTLD_LOCAL);
        if(!lib)throw std::runtime_error("ONNX Runtime unavailable");
        auto base=reinterpret_cast<const OrtApiBase*(*)()>(dlsym(lib,"OrtGetApiBase"));
        if(!base||!(api=base()->GetApi(ORT_API_VERSION)))throw std::runtime_error("ORT API mismatch");
        check(api->CreateEnv(ORT_LOGGING_LEVEL_WARNING,"Q3Decoder",&env));
        OrtSessionOptions *opts=nullptr;check(api->CreateSessionOptions(&opts));
        try{
            check(api->SetIntraOpNumThreads(opts,threads));
            check(api->SetInterOpNumThreads(opts,1));
            check(api->SetSessionGraphOptimizationLevel(opts,ORT_ENABLE_ALL));
            check(api->CreateSessionFromArray(env,lc_gemm_model,sizeof(lc_gemm_model),opts,&session));
            check(api->CreateCpuMemoryInfo(OrtArenaAllocator,OrtMemTypeDefault,&memory));
        }catch(...){api->ReleaseSessionOptions(opts);throw;}
        api->ReleaseSessionOptions(opts);
    }
    void run(const float*a,const float*b,float*c,int m,int n,int k){
        int64_t ashape[]={m,k},bshape[]={n,k},cshape[]={m,n};
        OrtValue *av=nullptr,*bv=nullptr,*cv=nullptr;
        auto clean=[&](){if(av)api->ReleaseValue(av);if(bv)api->ReleaseValue(bv);if(cv)api->ReleaseValue(cv);};
        try{
            check(api->CreateTensorWithDataAsOrtValue(memory,const_cast<float*>(a),size_t(m)*k*4,ashape,2,ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT,&av));
            check(api->CreateTensorWithDataAsOrtValue(memory,const_cast<float*>(b),size_t(n)*k*4,bshape,2,ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT,&bv));
            check(api->CreateTensorWithDataAsOrtValue(memory,c,size_t(m)*n*4,cshape,2,ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT,&cv));
            const char* in[]={"a","b"};const char*out[]={"y"};const OrtValue* values[]={av,bv};
            check(api->Run(session,nullptr,in,values,2,out,1,&cv));
        }catch(...){clean();throw;}
        clean();
    }
};
std::unique_ptr<OrtProjection> ort;
std::unique_ptr<lc_vk::Runtime> gpu;
std::unique_ptr<lc_nn::Runtime> nnapi;
std::vector<float> nn_weights,nn_output;
unsigned gpu_single_wg=64,gpu_batch_wg=64;
struct Placement {int trials=0;bool valid=true,use_gpu=false;double cpu_ms=0,gpu_ms=0;};
std::unordered_map<const void*,std::array<Placement,17>> placement;
std::atomic<int> placement_choice{0};
std::chrono::steady_clock::time_point placement_start;
std::vector<float> placement_scratch;
std::atomic<bool> gpu_succeeded{false};
using Repacked=std::vector<lc_q3::RepackedBlock>;
std::mutex repack_mutex;
std::vector<float> shared_activation;
std::vector<lc_q3::Activation16> shared_quant;
bool shared_quant_valid=false;
std::unordered_map<const void*,std::shared_ptr<const Repacked>> repacked;
size_t repacked_bytes=0;
constexpr size_t repack_budget=32*1024*1024;
std::shared_ptr<const Repacked> get_repacked(const ggml_tensor*w){
    std::lock_guard<std::mutex> guard(repack_mutex);
    auto it=repacked.find(w->data);if(it!=repacked.end())return it->second;
    size_t blocks=size_t(w->ne[0]/256)*w->ne[1];
    if(!blocks||blocks>(repack_budget-repacked_bytes)/sizeof(lc_q3::RepackedBlock))return {};
    try{
        auto p=std::make_shared<Repacked>(blocks);
        lc_q3::repack(static_cast<const uint8_t*>(w->data),p->data(),int(blocks));
        repacked.emplace(w->data,p);repacked_bytes+=blocks*sizeof(lc_q3::RepackedBlock);return p;
    }catch(const std::bad_alloc&){return {};}
}
void multiply(const float*a,const float*b,float*c,int m,int n,int k){
    if(selected==1){ort->run(a,b,c,m,n,k);return;}
    if(selected==2){
        using namespace MNN::Express;
        auto aa=_Const(a,{m,k},NCHW,halide_type_of<float>());
        auto bb=_Const(b,{n,k},NCHW,halide_type_of<float>());
        auto out=_MatMul(aa,bb,false,true);
        auto data=out->readMap<float>();
        if(!data)throw std::runtime_error("MNN projection failed");
        std::memcpy(c,data,size_t(m)*n*4);return;
    }
    if(selected==3){
        if(lc_tvm_mm(a,b,c,m,n,k))throw std::runtime_error("TVM projection failed");
        return;
    }
    throw std::runtime_error("Invalid projection backend");
}
}
extern "C" int lc_projection_active(){return selected!=0;}
extern "C" int lc_projection_q3_only(){return selected>=4&&selected<=8;}
extern "C" const char* lc_projection_error(){return failure.c_str();}
extern "C" unsigned long lc_projection_calls(){return calls.load();}
extern "C" unsigned long lc_projection_packed_calls(){return packed_calls.load();}
extern "C" unsigned long lc_projection_runtime_calls(){return runtime_calls.load();}
extern "C" int lc_projection_gpu_active(){return selected==5||selected==7||selected==8;}
extern "C" int lc_projection_adaptive(){return selected==7||selected==8;}
static bool nnapi_project(const ggml_tensor*w,const ggml_tensor*x,float*dst){
    if(!nnapi||w->type!=GGML_TYPE_Q3_K)return false;
    const int k=int(w->ne[0]),n=int(w->ne[1]),m=int(x->ne[1]);
    // Bound dequantized weights to 4 MiB. Do not create another checkpoint.
    const int tile=std::max(1,std::min(512,int((4*1024*1024)/std::max(4,k*4))));
    nn_weights.resize(size_t(tile)*k);nn_output.resize(size_t(tile)*m);
    const auto traits=ggml_get_type_traits(w->type);
    for(int j=0;j<n;j+=tile){
        const int rows=std::min(tile,n-j);
        for(int i=0;i<rows;i++)traits->to_float(static_cast<const char*>(w->data)+size_t(j+i)*w->nb[1],nn_weights.data()+size_t(i)*k,k);
        nnapi->run(static_cast<const float*>(x->data),nn_weights.data(),nn_output.data(),m,rows,k);
        for(int t=0;t<m;t++)std::memcpy(dst+size_t(t)*n+j,nn_output.data()+size_t(t)*rows,size_t(rows)*4);
    }
    return true;
}
extern "C" void lc_projection_plan_begin(const ggml_tensor*w,const ggml_tensor*x){
    placement_choice.store(0);
    if((!gpu&&!nnapi)||x->ne[1]<1||x->ne[1]>16)return;
    try{
        auto&p=placement[w->data][x->ne[1]];
        if(!p.valid)return;
        if(p.trials>=2){placement_choice.store(p.use_gpu?1:0);return;}
        placement_start=std::chrono::steady_clock::now();placement_choice.store(2);
    }catch(const std::exception&){}
}
extern "C" int lc_projection_plan_choice(){return placement_choice.load();}
extern "C" void lc_projection_plan_end(const ggml_tensor*w,const ggml_tensor*x,const ggml_tensor*y){
    if(placement_choice.load()!=2||(!gpu&&!nnapi))return;
    try{
        auto&p=placement.at(w->data)[x->ne[1]];
        const auto ms=[](auto t){return std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-t).count();};
        p.cpu_ms+=ms(placement_start);
        const size_t n=size_t(y->ne[0])*y->ne[1];
        placement_scratch.resize(n);
        if(gpu)gpu->select_workgroup(x->ne[1]==1?gpu_single_wg:gpu_batch_wg);
        auto start=std::chrono::steady_clock::now();
        const bool ok=nnapi?nnapi_project(w,x,placement_scratch.data()):gpu->run(w->data,static_cast<const float*>(x->data),placement_scratch.data(),uint32_t(w->ne[1]),uint32_t(w->ne[0]),uint32_t(w->nb[1]),uint32_t(x->ne[1]));
        p.gpu_ms+=ms(start);++p.trials;
        const auto*ref=static_cast<const float*>(y->data);
        p.valid=ok;
        for(size_t j=0;j<n&&p.valid;j++){
            const float v=placement_scratch[j];
            if(!std::isfinite(v)||!std::isfinite(ref[j])||std::fabs(v-ref[j])>0.003f+0.00003f*std::fabs(ref[j]))p.valid=false;
        }
        p.use_gpu=p.valid&&p.trials>=2&&p.gpu_ms<0.9*p.cpu_ms;
    }catch(const std::exception&){gpu.reset();nnapi.reset();}
}
extern "C" int lc_projection_gpu_succeeded(){return gpu_succeeded.load()?1:0;}
// Only import memory from a host GGML buffer, and never extend beyond the
// tensor or its backing allocation. Ineligible tensors use the copy path.
static size_t lc_host_span(const ggml_tensor*t){
    if(!t||!t->buffer||!t->data||!ggml_backend_buffer_is_host(t->buffer))return 0;
    const uintptr_t base=uintptr_t(ggml_backend_buffer_get_base(t->buffer));
    const uintptr_t ptr=uintptr_t(t->data);
    const size_t size=ggml_backend_buffer_get_size(t->buffer);
    if(!base||ptr<base||ptr-base>=size)return 0;
    return std::min(ggml_nbytes(t),size-size_t(ptr-base));
}
extern "C" int lc_projection_gpu_run(const ggml_tensor*w,const ggml_tensor*x,ggml_tensor*y){
    gpu_succeeded.store(false);
    if((!gpu&&!nnapi)||x->ne[1]<1||x->ne[1]>16)return 0;
    if(gpu)gpu->select_workgroup(x->ne[1]==1?gpu_single_wg:gpu_batch_wg);
    try{
        if(nnapi?nnapi_project(w,x,static_cast<float*>(y->data)):gpu->run(w->data,static_cast<const float*>(x->data),static_cast<float*>(y->data),uint32_t(w->ne[1]),uint32_t(w->ne[0]),uint32_t(w->nb[1]),uint32_t(x->ne[1]),lc_host_span(x),lc_host_span(y),true)){gpu_succeeded.store(true);++calls;++packed_calls;++runtime_calls;return 1;}
    }catch(const std::exception&){gpu.reset();nnapi.reset();}
    return 0;
}
extern "C" void lc_projection_set_overlap(int enabled){
    if(gpu){gpu->wait_prefetch();gpu->overlap_enabled=enabled!=0;}
}
extern "C" void lc_projection_prepare(const ggml_tensor*x){
    shared_quant_valid=false;
    const char*opt=std::getenv("LIVECHINESE_Q3_SDOT");
    if(!opt||*opt!='1')return;
    const auto n=size_t(x->ne[0])*x->ne[1];
    if(!n||n%16||n>1024*1024)return;
    const auto*src=static_cast<const float*>(x->data);
    try{
        if(shared_activation.size()!=n||std::memcmp(shared_activation.data(),src,n*sizeof(float))!=0){
            shared_activation.assign(src,src+n);
            shared_quant.resize(n/16);lc_q3::quantize(src,shared_quant.data(),int(n));
        }
        shared_quant_valid=true;
    }catch(const std::bad_alloc&){shared_activation.clear();shared_quant.clear();}
}
extern "C" void lc_projection_packed_run(const ggml_tensor*w,const ggml_tensor*x,ggml_tensor*y,int ith,int nth){
    const int k=int(w->ne[0]),n=int(w->ne[1]),m=int(x->ne[1]);
    const auto*src=static_cast<const float*>(x->data);auto*dst=static_cast<float*>(y->data);
    const int begin=int(int64_t(n)*ith/nth),end=int(int64_t(n)*(ith+1)/nth);
    const char* opt=std::getenv("LIVECHINESE_Q3_SDOT");
    const bool sdot=opt&&*opt=='1';
    static thread_local std::vector<lc_q3::Activation16> qa;
    if(sdot&&!shared_quant_valid){qa.resize(size_t(m)*k/16);lc_q3::quantize(src,qa.data(),m*k);}
    const auto*quant=shared_quant_valid?shared_quant.data():qa.data();
    auto rp=(selected==6&&m==1&&!sdot)?get_repacked(w):std::shared_ptr<const Repacked>{};
    int j=begin;
    if(!sdot&&!rp&&m==1){
        for(;j+4<=end;j+=4)lc_q3::dot4(static_cast<const uint8_t*>(w->data)+size_t(j)*w->nb[1],w->nb[1],src,k,dst+j);
    }
    for(;j<end;j++){
#if defined(__GNUC__) || defined(__clang__)
        if(j+2<end)__builtin_prefetch(static_cast<const uint8_t*>(w->data)+size_t(j+2)*w->nb[1],0,1);
#endif
        const auto*row=static_cast<const uint8_t*>(w->data)+size_t(j)*w->nb[1];
        if(rp)dst[j]=lc_q3::repacked_dot(rp->data()+size_t(j)*(k/256),src,k);
        else if(sdot){for(int i=0;i<m;i++)dst[size_t(i)*n+j]=lc_q3::dot_sdot(row,quant+size_t(i)*k/16,k);}
        else if(m>=4)lc_q3::panel_dot(row,src,dst+j,k,m,n);
        else for(int i=0;i<m;i++)dst[size_t(i)*n+j]=lc_q3::dot(row,src+size_t(i)*k,k);
    }
    if(ith==0){++packed_calls;++calls;}
}
extern "C" void lc_projection_close(){selected=0;gpu.reset();nnapi.reset();nn_weights.clear();nn_output.clear();ort.reset();repacked.clear();repacked_bytes=0;placement.clear();placement_scratch.clear();shared_activation.clear();shared_quant.clear();shared_quant_valid=false;failure.clear();}
extern "C" int lc_projection_open(int mode,int nthreads){
    lc_projection_close();calls=0;packed_calls=0;runtime_calls=0;threads=std::max(1,nthreads);selected=mode;
    try{
        if(mode<1||mode>8)throw std::runtime_error("Invalid backend");
        if(mode==8){
            nnapi=std::make_unique<lc_nn::Runtime>();nnapi->init();
            constexpr int k=256,n=64;
            std::vector<float> x(k),weights(n*k),y(n);
            for(int i=0;i<k;i++)x[i]=float(i%17-8)/8;
            for(int i=0;i<n*k;i++)weights[i]=float(i%13-6)/16;
            nnapi->run(x.data(),weights.data(),y.data(),1,n,k);
            for(int r=0;r<n;r++){float ref=0;for(int i=0;i<k;i++)ref+=x[i]*weights[r*k+i];if(!std::isfinite(y[r])||std::fabs(y[r]-ref)>0.001f)throw std::runtime_error("NNAPI device numerical self-test mismatch");}
            return 0;
        }
        if(mode==5||mode==7){
            gpu=std::make_unique<lc_vk::Runtime>();gpu->init();
            // Exercise actual shader against the scalar/NEON reference before accepting the backend.
            std::vector<uint8_t> w(110*2,0x91);for(int i=0;i<2;i++){w[i*110+108]=0;w[i*110+109]=0x30;}
            float x[256],y[2];for(int i=0;i<256;i++)x[i]=float(i%17-8)/8;
            if(!gpu->run(w.data(),x,y,2,256,110))throw std::runtime_error("Q3 Vulkan self-test unavailable");
            for(int i=0;i<2;i++){float ref=lc_q3::dot(w.data()+i*110,x,256);if(!std::isfinite(y[i])||std::fabs(y[i]-ref)>0.002f+0.00002f*std::fabs(ref))throw std::runtime_error("Q3 Vulkan numerical mismatch");}
            gpu->cache.clear();gpu->cached=0;
            // Compare workgroup sizes on representative Q3 geometry, using real
            // dispatch timings and verifying all output rows against CPU.
            auto tune=[&](unsigned tokens){
                constexpr unsigned rows=128,cols=1024,stride=cols/256*110;
                std::vector<uint8_t> weights(rows*stride);
                for(size_t i=0;i<weights.size();i++)weights[i]=uint8_t((i*73u+19u)&255u);
                for(size_t i=0;i<weights.size();i+=110){weights[i+108]=0;weights[i+109]=0x24;}
                std::vector<float> input(cols*tokens),result(rows*tokens),reference(rows*tokens);
                for(size_t i=0;i<input.size();i++)input[i]=float(int(i%29)-14)/14;
                for(unsigned t=0;t<tokens;t++)for(unsigned j=0;j<rows;j++)
                    reference[t*rows+j]=lc_q3::dot(weights.data()+j*stride,input.data()+t*cols,cols);
                double best=std::numeric_limits<double>::infinity();unsigned chosen=0;bool best_aligned=false;
                for(bool aligned:{false,true}){
                gpu->clear_recorded();gpu->cache.clear();gpu->cached=0;gpu->align_weight_rows=aligned;
                for(unsigned wg:{32u,64u,128u,164u,264u}){
                    if(!gpu->select_workgroup(wg))continue;
                    if(!gpu->run(weights.data(),input.data(),result.data(),rows,cols,stride,tokens))continue;
                    bool valid=true;
                    for(size_t j=0;j<result.size();j++)
                        if(!std::isfinite(result[j])||std::fabs(result[j]-reference[j])>0.003f+0.00003f*std::fabs(reference[j])){valid=false;break;}
                    if(!valid)continue;
                    auto start=std::chrono::steady_clock::now();
                    for(int i=0;i<3;i++)if(!gpu->run(weights.data(),input.data(),result.data(),rows,cols,stride,tokens)){valid=false;break;}
                    const double ms=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-start).count();
                    if(valid&&ms<best){best=ms;chosen=wg;best_aligned=aligned;}
                }
                }
                gpu->clear_recorded();gpu->cache.clear();gpu->cached=0;gpu->align_weight_rows=best_aligned;
                if(!chosen)throw std::runtime_error("No numerically valid Vulkan workgroup");
                return chosen;
            };
            gpu_single_wg=tune(1);gpu_batch_wg=tune(4);gpu->select_workgroup(gpu_single_wg);return 0;
        }
        if(mode==4||mode==6)return 0; // packed Q3 only; other types use native GGML
        if(mode==1){ort=std::make_unique<OrtProjection>();ort->init();}
        // Fail closed if the selected runtime cannot execute a known matrix.
        float a[]={1,2,3,4,5,6}, b[]={1,0,1,0,1,0}, c[4]={};
        multiply(a,b,c,2,2,3);
        if(c[0]!=4||c[1]!=2||c[2]!=10||c[3]!=5)throw std::runtime_error("Projection self-test mismatch");
        return 0;
    }catch(const std::exception& e){failure=e.what();selected=0;gpu.reset();nnapi.reset();ort.reset();return -1;}
}
extern "C" int lc_projection_run(const ggml_tensor*w,const ggml_tensor*x,ggml_tensor*y){
    try{
        if(!failure.empty())throw std::runtime_error(failure);
        const int k=int(w->ne[0]),n=int(w->ne[1]),m=int(x->ne[1]);
        // Amortize runtime calls while bounding temporary FP32 expansion to 8 MiB.
        const int tile=std::max(128,std::min(2048,int((8*1024*1024)/std::max(4,k*4))));
        static thread_local std::vector<float> weights,output;
        weights.resize(size_t(tile)*k);output.resize(size_t(m)*tile);
        auto traits=ggml_get_type_traits(w->type);
        auto src=static_cast<const float*>(x->data);
        auto dst=static_cast<float*>(y->data);
        for(int j=0;j<n;j+=tile){
            const int rows=std::min(tile,n-j);
            for(int r=0;r<rows;r++){
                const auto* p=static_cast<const char*>(w->data)+size_t(j+r)*w->nb[1];
                if(w->type==GGML_TYPE_F32)std::memcpy(weights.data()+size_t(r)*k,p,size_t(k)*4);
                else traits->to_float(p,weights.data()+size_t(r)*k,k);
            }
            multiply(src,weights.data(),output.data(),m,rows,k);
            for(int r=0;r<m;r++)std::memcpy(dst+size_t(r)*n+j,output.data()+size_t(r)*rows,size_t(rows)*4);
        }
        ++calls;++runtime_calls;return 0;
    }catch(const std::exception& e){
        failure=e.what();
        std::memset(y->data,0,ggml_nbytes(y));
        return -1;
    }
}
