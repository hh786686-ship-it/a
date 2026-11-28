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
        session=nullptr;memory=nullptr;env=nullptr;path.clear();
    }
    void open(const char* p,int threads){
        if(session && path==p)return;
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
            check(api->CreateSession(env,p,opts,&session));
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
            bool hit=start==0 && n==800 && previous_frames==800 && previous_path==path && previous_mel==chunk;
            int r=0;std::vector<float> y;
            if(hit){y=previous_embeddings;r=previous_rows;}
            else y=encoder.run(chunk.data(),n,r);
            if(start==0 && n==800){previous_mel=chunk;previous_embeddings=y;previous_rows=r;previous_frames=n;previous_path=path;}
            all.insert(all.end(),y.begin(),y.end());total+=r;
        }
        auto* out=static_cast<float*>(std::malloc(all.size()*sizeof(float)));
        if(!out)throw std::bad_alloc();
        std::memcpy(out,all.data(),all.size()*sizeof(float));if(rows)*rows=total;if(dim)*dim=2048;used=true;return out;
    }catch(const std::exception& e){std::fprintf(stderr,"LiveChinese ONNX encoder: %s\n",e.what());return nullptr;}
}
}
extern "C" __attribute__((visibility("default"))) int livechinese_onnx_used(){std::lock_guard<std::mutex> lock(lcort::mutex);return lcort::used?1:0;}
extern "C" __attribute__((visibility("default"))) int livechinese_onnx_prepare(const char* path,int threads){
    std::lock_guard<std::mutex> lock(lcort::mutex);
    try{lcort::encoder.open(path,threads);return 1;}catch(const std::exception& e){std::fprintf(stderr,"ONNX prepare: %s\n",e.what());return 0;}
}
