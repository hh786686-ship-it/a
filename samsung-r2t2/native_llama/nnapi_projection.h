#pragma once
// Public Android NNAPI, explicitly compiled for an accelerator device.
// Weights are supplied as bounded transient F32 tiles from the original Q3.
#include <android/NeuralNetworks.h>
#include <cstdint>
#include <map>
#include <memory>
#include <stdexcept>
#include <tuple>
#include <vector>
#include <string>
#include <algorithm>
namespace lc_nn {
inline void check(int code){if(code!=ANEURALNETWORKS_NO_ERROR)throw std::runtime_error("NNAPI error "+std::to_string(code));}
struct Graph {
 ANeuralNetworksModel* model=nullptr;
 ANeuralNetworksCompilation* compilation=nullptr;
 std::vector<float> bias;
 ~Graph(){if(compilation)ANeuralNetworksCompilation_free(compilation);if(model)ANeuralNetworksModel_free(model);}
 void init(const ANeuralNetworksDevice* device,uint32_t m,uint32_t n,uint32_t k){
  check(ANeuralNetworksModel_create(&model));
  uint32_t xs[]={m,k},ws[]={n,k},bs[]={n},ys[]={m,n};
  auto add=[&](int32_t type,uint32_t rank,const uint32_t*dims){
   ANeuralNetworksOperandType t{};t.type=type;t.dimensionCount=rank;t.dimensions=dims;
   check(ANeuralNetworksModel_addOperand(model,&t));
  };
  add(ANEURALNETWORKS_TENSOR_FLOAT32,2,xs);add(ANEURALNETWORKS_TENSOR_FLOAT32,2,ws);
  add(ANEURALNETWORKS_TENSOR_FLOAT32,1,bs);add(ANEURALNETWORKS_INT32,0,nullptr);
  add(ANEURALNETWORKS_TENSOR_FLOAT32,2,ys);
  bias.assign(n,0);int32_t activation=ANEURALNETWORKS_FUSED_NONE;
  check(ANeuralNetworksModel_setOperandValue(model,2,bias.data(),bias.size()*sizeof(float)));
  check(ANeuralNetworksModel_setOperandValue(model,3,&activation,sizeof(activation)));
  uint32_t inputs[]={0,1,2,3},outputs[]={4},external[]={0,1};
  check(ANeuralNetworksModel_addOperation(model,ANEURALNETWORKS_FULLY_CONNECTED,4,inputs,1,outputs));
  check(ANeuralNetworksModel_identifyInputsAndOutputs(model,2,external,1,outputs));
  check(ANeuralNetworksModel_finish(model));
  bool supported=false;
  check(ANeuralNetworksModel_getSupportedOperationsForDevices(model,&device,1,&supported));
  if(!supported)throw std::runtime_error("Accelerator does not support dynamic-weight fully connected");
  check(ANeuralNetworksCompilation_createForDevices(model,&device,1,&compilation));
  check(ANeuralNetworksCompilation_setPreference(compilation,ANEURALNETWORKS_PREFER_FAST_SINGLE_ANSWER));
  check(ANeuralNetworksCompilation_finish(compilation));
 }
 void run(const float*x,const float*w,float*y,int m,int n,int k){
  ANeuralNetworksExecution* exec=nullptr;check(ANeuralNetworksExecution_create(compilation,&exec));
  std::unique_ptr<ANeuralNetworksExecution,decltype(&ANeuralNetworksExecution_free)> owner(exec,ANeuralNetworksExecution_free);
  check(ANeuralNetworksExecution_setInput(exec,0,nullptr,x,size_t(m)*k*4));
  check(ANeuralNetworksExecution_setInput(exec,1,nullptr,w,size_t(n)*k*4));
  check(ANeuralNetworksExecution_setOutput(exec,0,nullptr,y,size_t(m)*n*4));
  check(ANeuralNetworksExecution_compute(exec));
 }
};
struct Runtime {
 const ANeuralNetworksDevice* device=nullptr;
 std::string name;
 std::map<std::tuple<int,int,int>,std::unique_ptr<Graph>> graphs;
 void init(){
  uint32_t count=0;check(ANeuralNetworks_getDeviceCount(&count));
  for(uint32_t i=0;i<count;i++){
   ANeuralNetworksDevice* candidate=nullptr;int32_t type=0;
   if(ANeuralNetworks_getDevice(i,&candidate)!=ANEURALNETWORKS_NO_ERROR||!candidate)continue;
   if(ANeuralNetworksDevice_getType(candidate,&type)!=ANEURALNETWORKS_NO_ERROR||type!=ANEURALNETWORKS_DEVICE_ACCELERATOR)continue;
   const char* n=nullptr;ANeuralNetworksDevice_getName(candidate,&n);
   device=candidate;name=n?n:"unnamed accelerator";break;
  }
  if(!device)throw std::runtime_error("No NNAPI accelerator-class device exposed");
 }
 void run(const float*x,const float*w,float*y,int m,int n,int k){
  const auto key=std::make_tuple(m,n,k);
  auto it=graphs.find(key);
  if(it==graphs.end()){
   if(graphs.size()>=12)graphs.erase(graphs.begin());
   auto g=std::make_unique<Graph>();g->init(device,m,n,k);
   it=graphs.emplace(key,std::move(g)).first;
  }
  it->second->run(x,w,y,m,n,k);
 }
};
}
