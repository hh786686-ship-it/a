// Optional ONNX encoder for the Confucius Q3/Q4 decoder.
// Runtime is loaded lazily; CPU remains the default if no encoder is selected.
#include <onnxruntime_c_api.h>
#include <dlfcn.h>
#include <cstdlib>
#include <cstring>
#include <cstdio>
#include <mutex>
#include <string>
#include <vector>
#include <algorithm>
#include <stdexcept>
namespace lcort {
struct Encoder {
    void* lib=nullptr;
    const OrtApi* api=nullptr;
    OrtEnv* env=nullptr;
    OrtSession* session=nullptr;
    OrtMemoryInfo* memory=nullptr;
    std::string path;
    bool requested_nnapi=false, enabled_nnapi=false;
    ~Encoder(){ reset(); if(lib) dlclose(lib); }
    void check(OrtStatus* s) {
        if(!s) return;
        std::string msg=api->GetErrorMessage(s);
        api->ReleaseStatus(s);
        throw std::runtime_error(msg);
    }
    void reset(){
        if(!api)return;
        if(session)api->ReleaseSession(session);
        if(memory)api->ReleaseMemoryInfo(memory);
        if(env)api->ReleaseEnv(env);
        session=nullptr;memory=nullptr;env=nullptr;path.clear();requested_nnapi=false;enabled_nnapi=false;
    }
    void open(const char* p,int threads){
        const char* flag=std::getenv("LIVECHINESE_ONNX_NNAPI");
        const bool want=flag && *flag=='1';
        if(session && path==p && requested_nnapi==want)return;
        reset();
        if(!lib)lib=dlopen("libonnxruntime.so",RTLD_NOW|RTLD_LOCAL);
        if(!lib)throw std::runtime_error("ONNX Runtime unavailable");
        auto base=reinterpret_cast<const OrtApiBase*(*)()>(dlsym(lib,"OrtGetApiBase"));
        if(!base || !(api=base()->GetApi(ORT_API_VERSION)))throw std::runtime_error("ONNX API mismatch");
        OrtSessionOptions* opts=nullptr;
        try{
            check(api->CreateEnv(ORT_LOGGING_LEVEL_WARNING,"LiveChinese",&env));
            check(api->CreateSessionOptions(&opts));
            check(api->SetIntraOpNumThreads(opts,std::max(1,threads)));
            check(api->SetInterOpNumThreads(opts,1));
            check(api->SetSessionGraphOptimizationLevel(opts,ORT_ENABLE_ALL));
            if(want){
                auto append=reinterpret_cast<OrtStatus*(*)(OrtSessionOptions*,uint32_t)>(dlsym(lib,"OrtSessionOptionsAppendExecutionProvider_Nnapi"));
                // CPU_DISABLED excludes the NNAPI reference device, not ORT CPU fallback.
                // USE_FP16 is intentionally not enabled: it may alter recognition accuracy.
                if(append){ OrtStatus* st=append(opts,4); if(!st)enabled_nnapi=true; else api->ReleaseStatus(st); }
            }
            OrtStatus* st=api->CreateSession(env,p,opts,&session);
            if(st && enabled_nnapi){
                api->ReleaseStatus(st); if(session){api->ReleaseSession(session);session=nullptr;}
                api->ReleaseSessionOptions(opts);opts=nullptr;enabled_nnapi=false;
                check(api->CreateSessionOptions(&opts));
                check(api->SetIntraOpNumThreads(opts,std::max(1,threads)));
                check(api->SetInterOpNumThreads(opts,1));
                check(api->SetSessionGraphOptimizationLevel(opts,ORT_ENABLE_ALL));
                st=api->CreateSession(env,p,opts,&session);
            }
            check(st); requested_nnapi=want;
            check(api->CreateCpuMemoryInfo(OrtArenaAllocator,OrtMemTypeDefault,&memory));
            path=p;
            api->ReleaseSessionOptions(opts);
        }catch(...){if(opts)api->ReleaseSessionOptions(opts);reset();throw;}
    }
    std::vector<float> run(const float* data,int frames,int& rows){
        int64_t dims[]={1,128,frames};
        OrtValue *input=nullptr,*output=nullptr;
        OrtTensorTypeAndShapeInfo* info=nullptr;
        try{
            check(api->CreateTensorWithDataAsOrtValue(memory,const_cast<float*>(data),size_t(128)*frames*sizeof(float),dims,3,ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT,&input));
            const char* in[]={"mel"};const char* out[]={"audio_features"};
            const OrtValue* inputs[]={input};
            check(api->Run(session,nullptr,in,inputs,1,out,1,&output));
            check(api->GetTensorTypeAndShape(output,&info));
            size_t rank=0;check(api->GetDimensionsCount(info,&rank));
            if(rank!=3)throw std::runtime_error("ONNX output rank mismatch");
            int64_t shape[3];check(api->GetDimensions(info,shape,3));
            if(shape[0]!=1||shape[1]<=0||shape[1]>104||shape[2]!=2048)throw std::runtime_error("ONNX output dimensions mismatch");
            ONNXTensorElementDataType dtype;check(api->GetTensorElementType(info,&dtype));
            if(dtype!=ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT)throw std::runtime_error("ONNX output type mismatch");
            float* ptr=nullptr;check(api->GetTensorMutableData(output,reinterpret_cast<void**>(&ptr)));
            rows=int(shape[1]);std::vector<float> result(ptr,ptr+size_t(rows)*2048);
            api->ReleaseTensorTypeAndShapeInfo(info);api->ReleaseValue(output);api->ReleaseValue(input);
            return result;
        }catch(...){if(info)api->ReleaseTensorTypeAndShapeInfo(info);if(output)api->ReleaseValue(output);if(input)api->ReleaseValue(input);throw;}
    }
};
static std::mutex mutex;
static Encoder encoder;
static std::vector<float> previous_mel,previous_embeddings;
static std::string previous_path;
static int previous_frames=0;
static int previous_rows=0;
static bool used=false;
static bool previous_nnapi=false;
static float* encode(const char* path,const float* mel,int frames,int threads,int* rows,int* dim){
    std::lock_guard<std::mutex> lock(mutex);
    used=false;
    try{
        encoder.open(path,threads);
        std::vector<float> all;
        int total=0;
        // Reuse only the exact identical sealed prefix of mel features.
        // Never assume normalization is unchanged as audio grows.
        for(int start=0;start<frames;start+=800){
            int n=std::min(800,frames-start);
            std::vector<float> chunk(size_t(128)*n);
            for(int f=0;f<128;f++)std::memcpy(chunk.data()+size_t(f)*n,mel+size_t(f)*frames+start,size_t(n)*sizeof(float));
            bool hit=start==0 && n==800 && previous_frames==800 && previous_path==path && previous_nnapi==encoder.enabled_nnapi && previous_mel==chunk;
            int r=0;std::vector<float> y;
            if(hit){y=previous_embeddings;r=previous_rows;}
            else y=encoder.run(chunk.data(),n,r);
            if(start==0 && n==800){previous_mel=chunk;previous_embeddings=y;previous_rows=r;previous_frames=n;previous_path=path;previous_nnapi=encoder.enabled_nnapi;}
            all.insert(all.end(),y.begin(),y.end());total+=r;
        }
        auto* out=static_cast<float*>(std::malloc(all.size()*sizeof(float)));
        if(!out)throw std::bad_alloc();
        std::memcpy(out,all.data(),all.size()*sizeof(float));if(rows)*rows=total;if(dim)*dim=2048;used=true;return out;
    }catch(const std::exception& e){std::fprintf(stderr,"LiveChinese ONNX encoder: %s\n",e.what());return nullptr;}
}
}
extern "C" __attribute__((visibility("default"))) int livechinese_onnx_nnapi_enabled(){std::lock_guard<std::mutex> lock(lcort::mutex);return lcort::encoder.enabled_nnapi?1:0;}
extern "C" __attribute__((visibility("default"))) int livechinese_onnx_used(){std::lock_guard<std::mutex> lock(lcort::mutex);return lcort::used?1:0;}
extern "C" __attribute__((visibility("default"))) int livechinese_onnx_prepare(const char* path,int threads){
    std::lock_guard<std::mutex> lock(lcort::mutex);
    try{lcort::encoder.open(path,threads);return 1;}catch(const std::exception& e){std::fprintf(stderr,"ONNX prepare: %s\n",e.what());return 0;}
}

#include <chrono>
#include <cmath>
#include <sstream>
#include <cstdint>
#include <android/NeuralNetworks.h>
// Explicit device selection: a successful execution cannot silently use NNAPI CPU.
extern "C" __attribute__((visibility("default"))) const char* livechinese_nnapi_probe(int mode){
    static thread_local std::string result;
    std::ostringstream out;
    void* lib=dlopen("libneuralnetworks.so",RTLD_NOW|RTLD_LOCAL);
    if(!lib){result="NNAPI library unavailable";return result.c_str();}
    // Keep system NNAPI library loaded; vendor driver threads may outlive calls.
#define LC_FN(name) auto name##_p=reinterpret_cast<decltype(&name)>(dlsym(lib,#name)); if(!name##_p){result=std::string("Missing NNAPI API: ")+#name;return result.c_str();}
    LC_FN(ANeuralNetworks_getDeviceCount)
    LC_FN(ANeuralNetworks_getDevice)
    LC_FN(ANeuralNetworksDevice_getName)
    LC_FN(ANeuralNetworksDevice_getType)
    LC_FN(ANeuralNetworksDevice_getFeatureLevel)
    LC_FN(ANeuralNetworksModel_create)
    LC_FN(ANeuralNetworksModel_free)
    LC_FN(ANeuralNetworksModel_addOperand)
    LC_FN(ANeuralNetworksModel_setOperandValue)
    LC_FN(ANeuralNetworksModel_addOperation)
    LC_FN(ANeuralNetworksModel_identifyInputsAndOutputs)
    LC_FN(ANeuralNetworksModel_finish)
    LC_FN(ANeuralNetworksModel_getSupportedOperationsForDevices)
    LC_FN(ANeuralNetworksCompilation_createForDevices)
    LC_FN(ANeuralNetworksCompilation_finish)
    LC_FN(ANeuralNetworksCompilation_free)
    LC_FN(ANeuralNetworksExecution_create)
    LC_FN(ANeuralNetworksExecution_setInput)
    LC_FN(ANeuralNetworksExecution_setOutput)
    LC_FN(ANeuralNetworksExecution_compute)
    LC_FN(ANeuralNetworksExecution_free)
#undef LC_FN
    uint32_t count=0;
    if(ANeuralNetworks_getDeviceCount_p(&count)!=0){result="NNAPI enumeration failed";return result.c_str();}
    out<<"NNAPI devices: "<<count<<"\n";
    if(mode==0){
        for(uint32_t i=0;i<count;i++){
            ANeuralNetworksDevice* dev=nullptr;
            if(ANeuralNetworks_getDevice_p(i,&dev)!=0||!dev)continue;
            const char* name=nullptr;int32_t type=-1;int64_t level=0;
            ANeuralNetworksDevice_getName_p(dev,&name);
            ANeuralNetworksDevice_getType_p(dev,&type);
            ANeuralNetworksDevice_getFeatureLevel_p(dev,&level);
            out<<"Device "<<i<<": "<<(name?name:"unnamed")<<" type="<<type<<" feature="<<level<<"\n";
        }
        out<<"Types: 2 CPU, 3 GPU, 4 accelerator. Enumeration only; no model loaded.";
        result=out.str();return result.c_str();
    }
    // A 64x64 constant-weight dense layer, representative of a supported
    // linear operation, not a benchmark of the complete ASR model.
    const uint32_t N = mode==2?256:mode==3?512:mode==4?1024:mode==5?2048:64;
    out<<"FP32 dense "<<N<<" x "<<N<<" batch=1\n";
    uint32_t inDims[]={1,N}, weightDims[]={N,N}, biasDims[]={N};
    ANeuralNetworksOperandType inType{ANEURALNETWORKS_TENSOR_FLOAT32,2,inDims,0,0};
    ANeuralNetworksOperandType wType{ANEURALNETWORKS_TENSOR_FLOAT32,2,weightDims,0,0};
    ANeuralNetworksOperandType bType{ANEURALNETWORKS_TENSOR_FLOAT32,1,biasDims,0,0};
    ANeuralNetworksOperandType actType{ANEURALNETWORKS_INT32,0,nullptr,0,0};
    std::vector<float> weights(N*N,1.0f/N),bias(N,0.0f),input(N,2.0f),output(N,0.0f);
    for(uint32_t i=0;i<N;i++) for(uint32_t j=0;j<N;j++) weights[i*N+j]=((i+j)%2?0.5f:1.5f)/N;
    int32_t act=ANEURALNETWORKS_FUSED_NONE;
    uint32_t opInputs[]={0,1,2,3},opOutputs[]={4},modelInputs[]={0},modelOutputs[]={4};
    ANeuralNetworksModel* model=nullptr;
    int rc=ANeuralNetworksModel_create_p(&model);
    if(rc||!model){result="NNAPI model creation failed";return result.c_str();}
    auto cleanup=[&](){ANeuralNetworksModel_free_p(model);};
    rc=ANeuralNetworksModel_addOperand_p(model,&inType);
    if(!rc)rc=ANeuralNetworksModel_addOperand_p(model,&wType);
    if(!rc)rc=ANeuralNetworksModel_addOperand_p(model,&bType);
    if(!rc)rc=ANeuralNetworksModel_addOperand_p(model,&actType);
    if(!rc)rc=ANeuralNetworksModel_addOperand_p(model,&inType);
    if(!rc)rc=ANeuralNetworksModel_setOperandValue_p(model,1,weights.data(),weights.size()*sizeof(float));
    if(!rc)rc=ANeuralNetworksModel_setOperandValue_p(model,2,bias.data(),bias.size()*sizeof(float));
    if(!rc)rc=ANeuralNetworksModel_setOperandValue_p(model,3,&act,sizeof(act));
    if(!rc)rc=ANeuralNetworksModel_addOperation_p(model,ANEURALNETWORKS_FULLY_CONNECTED,4,opInputs,1,opOutputs);
    if(!rc)rc=ANeuralNetworksModel_identifyInputsAndOutputs_p(model,1,modelInputs,1,modelOutputs);
    if(!rc)rc=ANeuralNetworksModel_finish_p(model);
    if(rc){cleanup();result="NNAPI test graph construction failed: "+std::to_string(rc);return result.c_str();}
    for(uint32_t i=0;i<count;i++){
        ANeuralNetworksDevice* dev=nullptr;
        if(ANeuralNetworks_getDevice_p(i,&dev)!=0||!dev)continue;
        const char* name=nullptr;int32_t type=-1;int64_t level=0;
        ANeuralNetworksDevice_getName_p(dev,&name);
        ANeuralNetworksDevice_getType_p(dev,&type);
        ANeuralNetworksDevice_getFeatureLevel_p(dev,&level);
        out<<(name?name:"unnamed")<<" type="<<type<<" feature="<<level;
        const ANeuralNetworksDevice* devices[]={dev};
        bool supported=false;
        rc=ANeuralNetworksModel_getSupportedOperationsForDevices_p(model,devices,1,&supported);
        if(rc||!supported){out<<" dense unsupported ("<<rc<<")\n";continue;}
        ANeuralNetworksCompilation* comp=nullptr;
        rc=ANeuralNetworksCompilation_createForDevices_p(model,devices,1,&comp);
        if(!rc)rc=ANeuralNetworksCompilation_finish_p(comp);
        if(rc){if(comp)ANeuralNetworksCompilation_free_p(comp);out<<" compile failed "<<rc<<"\n";continue;}
        double ms=0;bool correct=true; int completed=0;
        for(int n=0;n<11;n++){
            auto t=std::chrono::steady_clock::now();
            ANeuralNetworksExecution* exec=nullptr;
            rc=ANeuralNetworksExecution_create_p(comp,&exec);
            if(!rc)rc=ANeuralNetworksExecution_setInput_p(exec,0,nullptr,input.data(),input.size()*sizeof(float));
            if(!rc)rc=ANeuralNetworksExecution_setOutput_p(exec,0,nullptr,output.data(),output.size()*sizeof(float));
            if(!rc)rc=ANeuralNetworksExecution_compute_p(exec);
            if(exec)ANeuralNetworksExecution_free_p(exec);
            if(rc){correct=false;break;}
            if(n>0){ms+=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-t).count(); ++completed;}
            for(float v:output)if(!std::isfinite(v)||std::abs(v-2.0f)>0.02f)correct=false;
        }
        ANeuralNetworksCompilation_free_p(comp);
        out<<" explicit-device dense "<<(correct?"PASS":"FAIL")<<" avg "<<(completed?ms/completed:0)<<" ms (setup+compute+free, samples="<<completed<<") rc="<<rc<<"\n";
    }
    cleanup();
    out<<"Types: 2 CPU, 3 GPU, 4 accelerator. Dense test only; full ASR placement not proven.";
    result=out.str();return result.c_str();
}

extern "C" __attribute__((visibility("default"))) const char* livechinese_onnx_probe(const char* path,const char* profile_prefix){
    static thread_local std::string result;
    std::lock_guard<std::mutex> lock(lcort::mutex);
    std::ostringstream out;
    lcort::Encoder e;
    OrtSessionOptions* opts=nullptr;
    try{
        e.lib=dlopen("libonnxruntime.so",RTLD_NOW|RTLD_LOCAL);
        if(!e.lib)throw std::runtime_error("ORT unavailable");
        auto base=reinterpret_cast<const OrtApiBase*(*)()>(dlsym(e.lib,"OrtGetApiBase"));
        if(!base || !(e.api=base()->GetApi(ORT_API_VERSION)))throw std::runtime_error("ORT API unavailable");
        auto append=reinterpret_cast<OrtStatus*(*)(OrtSessionOptions*,uint32_t)>(dlsym(e.lib,"OrtSessionOptionsAppendExecutionProvider_Nnapi"));
        if(!append)throw std::runtime_error("NNAPI provider not exported by Android runtime");
        e.open(path,4);
        std::vector<float> mel(128*100,0.0f);
        int rows=0;
        auto baseline=e.run(mel.data(),100,rows);
        auto t=std::chrono::steady_clock::now();
        for(int i=0;i<3;i++)e.run(mel.data(),100,rows);
        out<<"CPU encoder avg "<<std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-t).count()/3<<" ms\n";
        e.reset();
        e.check(e.api->CreateEnv(ORT_LOGGING_LEVEL_WARNING,"LCProbe",&e.env));
        e.check(e.api->CreateSessionOptions(&opts));
        e.check(e.api->SetIntraOpNumThreads(opts,4));
        e.check(e.api->SetInterOpNumThreads(opts,1));
        e.check(e.api->SetSessionGraphOptimizationLevel(opts,ORT_ENABLE_ALL));
        // NNAPI_FLAG_CPU_DISABLED = 0x004. ORT CPU fallback remains allowed.
        e.check(append(opts,4));
        e.check(e.api->EnableProfiling(opts,profile_prefix));
        e.check(e.api->CreateSession(e.env,path,opts,&e.session));
        e.api->ReleaseSessionOptions(opts);opts=nullptr;
        e.check(e.api->CreateCpuMemoryInfo(OrtArenaAllocator,OrtMemTypeDefault,&e.memory));
        auto actual=e.run(mel.data(),100,rows);
        t=std::chrono::steady_clock::now();
        for(int i=0;i<3;i++)e.run(mel.data(),100,rows);
        out<<"NNAPI + CPU encoder avg "<<std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-t).count()/3<<" ms\n";
        double dot=0,a=0,b=0;
        if(actual.size()!=baseline.size())throw std::runtime_error("Output shape mismatch");
        for(size_t i=0;i<actual.size();i++){dot+=double(actual[i])*baseline[i];a+=double(actual[i])*actual[i];b+=double(baseline[i])*baseline[i];}
        out<<"Output cosine "<<dot/(std::sqrt(a*b)+1e-12)<<"\n";
        OrtAllocator* alloc=nullptr;char* profile=nullptr;
        e.check(e.api->GetAllocatorWithDefaultOptions(&alloc));
        e.check(e.api->SessionEndProfiling(e.session,alloc,&profile));
        out<<"PROFILE="<<(profile?profile:"")<<"\n";
        if(profile)alloc->Free(alloc,profile);
    }catch(const std::exception& ex){if(opts&&e.api)e.api->ReleaseSessionOptions(opts);out<<"Hybrid test failed: "<<ex.what()<<"\n";}
    result=out.str();return result.c_str();
}
