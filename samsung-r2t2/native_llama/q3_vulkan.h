#pragma once
#include <vulkan/vulkan.h>
#include <algorithm>
#include <cstring>
#include <stdexcept>
#include <string>
#include <vector>
#include <memory>
#include <cstdint>
#include <utility>
#include <future>
#include <unordered_map>
#include <chrono>
#include "q3_spv.h"

// Single queue, persistent coherent buffers, bounded immutable weight cache.
// Called exclusively by GGML worker zero; other workers wait at its barrier.
namespace lc_vk {
inline void check(VkResult r){if(r!=VK_SUCCESS)throw std::runtime_error("Q3 Vulkan error "+std::to_string(int(r)));}
struct Runtime {
 VkInstance instance{}; VkPhysicalDevice physical{}; VkDevice device{}; VkQueue queue{};
 VkDescriptorSetLayout layout{}; VkPipelineLayout pl{}; VkPipeline pipeline{};
 std::vector<std::pair<unsigned,VkPipeline>> pipelines;
 unsigned workgroup=0;
 VkDeviceSize host_alignment=0;
 PFN_vkGetMemoryHostPointerPropertiesEXT host_properties=nullptr;
 uint64_t imported_inputs=0,imported_outputs=0,buffer_serial=0,replays=0;
 VkSemaphore timeline{};
 PFN_vkWaitSemaphores wait_timeline=nullptr;
 uint64_t timeline_value=0;
 struct Recorded {uint64_t weight,input,output;VkPipeline pipeline;uint32_t rows,cols,stride,tokens;VkCommandBuffer command;VkDescriptorSet descriptors;};
 std::vector<Recorded> recorded;
 static constexpr uint32_t replay_limit=96;
 VkDescriptorPool pool{}; VkDescriptorSet set{}; VkCommandPool cp{}; VkCommandBuffer cmd{}; VkFence fence{};
 VkPhysicalDeviceMemoryProperties mem{}; VkPhysicalDeviceProperties props{};
 struct Buffer {
  VkDevice dev{}; VkBuffer buf{}; VkDeviceMemory memory{}; void* map{}; size_t bytes{}; uint64_t serial{};
  ~Buffer(){if(map)vkUnmapMemory(dev,memory);if(buf)vkDestroyBuffer(dev,buf,nullptr);if(memory)vkFreeMemory(dev,memory,nullptr);}
 };
 struct Entry {const void* key; size_t bytes; std::unique_ptr<Buffer> buffer; uint32_t stride;};
 bool align_weight_rows=false;
 std::vector<Entry> cache; size_t cached=0; static constexpr size_t limit=64*1024*1024;
 std::unique_ptr<Buffer> in,out,staging;
 struct Predicted {const void* key=nullptr;size_t bytes=0;};
 struct Stage {std::unique_ptr<Buffer> buffer;Predicted value;};
 Stage stages[2];int next_stage=0;
 std::unordered_map<const void*,Predicted> successors;
 const void* previous_weight=nullptr;
 std::future<void> prefetch;
 uint64_t prefetch_hits=0,prefetch_starts=0;
 bool overlap_enabled=true;
 ~Runtime(){
  wait_prefetch();
  if(device){vkDeviceWaitIdle(device);cache.clear();in.reset();out.reset();staging.reset();for(auto&stage:stages)stage.buffer.reset();
   if(timeline)vkDestroySemaphore(device,timeline,nullptr);if(fence)vkDestroyFence(device,fence,nullptr);if(cp)vkDestroyCommandPool(device,cp,nullptr);
   if(pool)vkDestroyDescriptorPool(device,pool,nullptr);for(auto &p:pipelines)if(p.second)vkDestroyPipeline(device,p.second,nullptr);
   if(pl)vkDestroyPipelineLayout(device,pl,nullptr);if(layout)vkDestroyDescriptorSetLayout(device,layout,nullptr);
   vkDestroyDevice(device,nullptr);}
  if(instance)vkDestroyInstance(instance,nullptr);
 }
 std::unique_ptr<Buffer> alloc(size_t n){
  auto b=std::make_unique<Buffer>();b->dev=device;b->bytes=n;b->serial=++buffer_serial;
  VkBufferCreateInfo bi{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};bi.size=n;bi.usage=VK_BUFFER_USAGE_STORAGE_BUFFER_BIT;bi.sharingMode=VK_SHARING_MODE_EXCLUSIVE;
  check(vkCreateBuffer(device,&bi,nullptr,&b->buf));VkMemoryRequirements req{};vkGetBufferMemoryRequirements(device,b->buf,&req);
  uint32_t type=UINT32_MAX;
  for(uint32_t i=0;i<mem.memoryTypeCount;i++)if((req.memoryTypeBits&(1u<<i))&&(mem.memoryTypes[i].propertyFlags&(VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT))==(VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)){type=i;break;}
  if(type==UINT32_MAX)throw std::runtime_error("No coherent Vulkan memory");
  VkMemoryAllocateInfo ai{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};ai.allocationSize=req.size;ai.memoryTypeIndex=type;
  check(vkAllocateMemory(device,&ai,nullptr,&b->memory));check(vkBindBufferMemory(device,b->buf,b->memory,0));check(vkMapMemory(device,b->memory,0,n,0,&b->map));return b;
 }
 // Import only a caller-owned, aligned CPU allocation of verified length.
 // Never import arbitrary unaligned tensor views or claim a copied buffer is zero-copy.
 std::unique_ptr<Buffer> import_host(void*ptr,size_t n,size_t span){
  if(!host_properties||!host_alignment||!ptr||!n||n>span||uintptr_t(ptr)%host_alignment)return {};
  auto b=std::make_unique<Buffer>();b->dev=device;b->bytes=n;b->serial=++buffer_serial;
  VkExternalMemoryBufferCreateInfo external{VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_BUFFER_CREATE_INFO};
  external.handleTypes=VK_EXTERNAL_MEMORY_HANDLE_TYPE_HOST_ALLOCATION_BIT_EXT;
  VkBufferCreateInfo bi{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};bi.pNext=&external;bi.size=n;bi.usage=VK_BUFFER_USAGE_STORAGE_BUFFER_BIT;bi.sharingMode=VK_SHARING_MODE_EXCLUSIVE;
  if(vkCreateBuffer(device,&bi,nullptr,&b->buf)!=VK_SUCCESS)return {};
  VkMemoryRequirements req{};vkGetBufferMemoryRequirements(device,b->buf,&req);
  if(req.size>span||req.size%host_alignment)return {};
  VkMemoryHostPointerPropertiesEXT hp{VK_STRUCTURE_TYPE_MEMORY_HOST_POINTER_PROPERTIES_EXT};
  if(host_properties(device,VK_EXTERNAL_MEMORY_HANDLE_TYPE_HOST_ALLOCATION_BIT_EXT,ptr,&hp)!=VK_SUCCESS)return {};
  uint32_t type=UINT32_MAX;const uint32_t allowed=req.memoryTypeBits&hp.memoryTypeBits;
  for(uint32_t i=0;i<mem.memoryTypeCount;i++)if((allowed&(1u<<i))&&
   (mem.memoryTypes[i].propertyFlags&(VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT))==(VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)){type=i;break;}
  if(type==UINT32_MAX)return {};
  VkImportMemoryHostPointerInfoEXT import{VK_STRUCTURE_TYPE_IMPORT_MEMORY_HOST_POINTER_INFO_EXT};
  import.handleType=VK_EXTERNAL_MEMORY_HANDLE_TYPE_HOST_ALLOCATION_BIT_EXT;import.pHostPointer=ptr;
  VkMemoryAllocateInfo ai{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};ai.pNext=&import;ai.allocationSize=req.size;ai.memoryTypeIndex=type;
  if(vkAllocateMemory(device,&ai,nullptr,&b->memory)!=VK_SUCCESS)return {};
  if(vkBindBufferMemory(device,b->buf,b->memory,0)!=VK_SUCCESS)return {};
  return b;
 }
 void init(){
  VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};app.apiVersion=VK_API_VERSION_1_0;
  auto version=reinterpret_cast<PFN_vkEnumerateInstanceVersion>(vkGetInstanceProcAddr(nullptr,"vkEnumerateInstanceVersion"));
  uint32_t api=VK_API_VERSION_1_0;if(version&&version(&api)==VK_SUCCESS&&api>=VK_API_VERSION_1_1)app.apiVersion=api>=VK_API_VERSION_1_2?VK_API_VERSION_1_2:VK_API_VERSION_1_1;
  VkInstanceCreateInfo ii{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};ii.pApplicationInfo=&app;check(vkCreateInstance(&ii,nullptr,&instance));
  uint32_t count=0;check(vkEnumeratePhysicalDevices(instance,&count,nullptr));std::vector<VkPhysicalDevice> ds(count);check(vkEnumeratePhysicalDevices(instance,&count,ds.data()));
  uint32_t family=0;
  for(auto d:ds){uint32_t n=0;vkGetPhysicalDeviceQueueFamilyProperties(d,&n,nullptr);std::vector<VkQueueFamilyProperties> q(n);vkGetPhysicalDeviceQueueFamilyProperties(d,&n,q.data());
   for(uint32_t i=0;i<n;i++)if(q[i].queueCount&&(q[i].queueFlags&VK_QUEUE_COMPUTE_BIT)){physical=d;family=i;break;}if(physical)break;}
  if(!physical)throw std::runtime_error("No Vulkan compute queue");
  vkGetPhysicalDeviceMemoryProperties(physical,&mem);vkGetPhysicalDeviceProperties(physical,&props);
  if(props.limits.maxComputeWorkGroupInvocations<32||props.limits.maxComputeWorkGroupSize[0]<32)throw std::runtime_error("Unsupported workgroup");
  float priority=1;VkDeviceQueueCreateInfo qi{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};qi.queueFamilyIndex=family;qi.queueCount=1;qi.pQueuePriorities=&priority;
  VkDeviceCreateInfo di{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};di.queueCreateInfoCount=1;di.pQueueCreateInfos=&qi;
  const char*host_ext=VK_EXT_EXTERNAL_MEMORY_HOST_EXTENSION_NAME;
  if(app.apiVersion>=VK_API_VERSION_1_1&&props.apiVersion>=VK_API_VERSION_1_1){
   uint32_t ext_count=0;
   if(vkEnumerateDeviceExtensionProperties(physical,nullptr,&ext_count,nullptr)==VK_SUCCESS){
    std::vector<VkExtensionProperties> exts(ext_count);
    if(vkEnumerateDeviceExtensionProperties(physical,nullptr,&ext_count,exts.data())==VK_SUCCESS&&
       std::any_of(exts.begin(),exts.end(),[&](const auto&e){return std::strcmp(e.extensionName,host_ext)==0;})){
     auto properties2=reinterpret_cast<PFN_vkGetPhysicalDeviceProperties2>(vkGetInstanceProcAddr(instance,"vkGetPhysicalDeviceProperties2"));
     auto external_props=reinterpret_cast<PFN_vkGetPhysicalDeviceExternalBufferProperties>(vkGetInstanceProcAddr(instance,"vkGetPhysicalDeviceExternalBufferProperties"));
     if(properties2&&external_props){
      VkPhysicalDeviceExternalBufferInfo info{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_BUFFER_INFO};
      info.usage=VK_BUFFER_USAGE_STORAGE_BUFFER_BIT;info.handleType=VK_EXTERNAL_MEMORY_HANDLE_TYPE_HOST_ALLOCATION_BIT_EXT;
      VkExternalBufferProperties ep{VK_STRUCTURE_TYPE_EXTERNAL_BUFFER_PROPERTIES};external_props(physical,&info,&ep);
      const auto flags=ep.externalMemoryProperties.externalMemoryFeatures;
      if((flags&VK_EXTERNAL_MEMORY_FEATURE_IMPORTABLE_BIT)&&!(flags&VK_EXTERNAL_MEMORY_FEATURE_DEDICATED_ONLY_BIT)){
       VkPhysicalDeviceExternalMemoryHostPropertiesEXT hp{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_MEMORY_HOST_PROPERTIES_EXT};
       VkPhysicalDeviceProperties2 p2{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2};p2.pNext=&hp;properties2(physical,&p2);
       host_alignment=hp.minImportedHostPointerAlignment;
       if(host_alignment){di.enabledExtensionCount=1;di.ppEnabledExtensionNames=&host_ext;}
      }
     }
    }
   }
  }
  VkPhysicalDeviceTimelineSemaphoreFeatures tf{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_TIMELINE_SEMAPHORE_FEATURES};
  if(app.apiVersion>=VK_API_VERSION_1_2&&props.apiVersion>=VK_API_VERSION_1_2){
   auto features2=reinterpret_cast<PFN_vkGetPhysicalDeviceFeatures2>(vkGetInstanceProcAddr(instance,"vkGetPhysicalDeviceFeatures2"));
   if(features2){VkPhysicalDeviceFeatures2 f2{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2};f2.pNext=&tf;features2(physical,&f2);if(tf.timelineSemaphore)di.pNext=&tf;}
  }
  VkResult created=vkCreateDevice(physical,&di,nullptr,&device);
  if(created!=VK_SUCCESS&&(di.enabledExtensionCount||di.pNext)){
   host_alignment=0;di.enabledExtensionCount=0;di.ppEnabledExtensionNames=nullptr;di.pNext=nullptr;created=vkCreateDevice(physical,&di,nullptr,&device);
  }
  check(created);vkGetDeviceQueue(device,family,0,&queue);
  if(host_alignment)host_properties=reinterpret_cast<PFN_vkGetMemoryHostPointerPropertiesEXT>(vkGetDeviceProcAddr(device,"vkGetMemoryHostPointerPropertiesEXT"));
  if(!host_properties)host_alignment=0;
  if(di.pNext){
   wait_timeline=reinterpret_cast<PFN_vkWaitSemaphores>(vkGetDeviceProcAddr(device,"vkWaitSemaphores"));
   if(wait_timeline){
    VkSemaphoreTypeCreateInfo type{VK_STRUCTURE_TYPE_SEMAPHORE_TYPE_CREATE_INFO};type.semaphoreType=VK_SEMAPHORE_TYPE_TIMELINE;type.initialValue=0;
    VkSemaphoreCreateInfo info{VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO};info.pNext=&type;
    if(vkCreateSemaphore(device,&info,nullptr,&timeline)!=VK_SUCCESS)timeline=VK_NULL_HANDLE;
   }
  }
  VkDescriptorSetLayoutBinding bindings[3]{};for(uint32_t i=0;i<3;i++){bindings[i].binding=i;bindings[i].descriptorType=VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;bindings[i].descriptorCount=1;bindings[i].stageFlags=VK_SHADER_STAGE_COMPUTE_BIT;}
  VkDescriptorSetLayoutCreateInfo li{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO};li.bindingCount=3;li.pBindings=bindings;check(vkCreateDescriptorSetLayout(device,&li,nullptr,&layout));
  VkPushConstantRange range{VK_SHADER_STAGE_COMPUTE_BIT,0,16};VkPipelineLayoutCreateInfo pi{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};pi.setLayoutCount=1;pi.pSetLayouts=&layout;pi.pushConstantRangeCount=1;pi.pPushConstantRanges=&range;check(vkCreatePipelineLayout(device,&pi,nullptr,&pl));
  auto add_pipeline=[&](unsigned key,unsigned wg,const uint32_t*code,size_t size){
   if(wg>props.limits.maxComputeWorkGroupInvocations||wg>props.limits.maxComputeWorkGroupSize[0])return;
   VkShaderModuleCreateInfo si{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};si.codeSize=size;si.pCode=code;VkShaderModule shader{};
   if(vkCreateShaderModule(device,&si,nullptr,&shader)!=VK_SUCCESS)return;
   VkComputePipelineCreateInfo ci{VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO};ci.layout=pl;ci.stage.sType=VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO;ci.stage.stage=VK_SHADER_STAGE_COMPUTE_BIT;ci.stage.module=shader;ci.stage.pName="main";
   VkPipeline candidate{};
   auto result=vkCreateComputePipelines(device,VK_NULL_HANDLE,1,&ci,nullptr,&candidate);vkDestroyShaderModule(device,shader,nullptr);
   if(result==VK_SUCCESS)pipelines.emplace_back(key,candidate);else if(candidate)vkDestroyPipeline(device,candidate,nullptr);
  };
  add_pipeline(32,32,lc_q3_spv_32,sizeof(lc_q3_spv_32));
  add_pipeline(64,64,lc_q3_spv_64,sizeof(lc_q3_spv_64));
  add_pipeline(128,128,lc_q3_spv_128,sizeof(lc_q3_spv_128));
  add_pipeline(164,64,lc_q3_spv_164,sizeof(lc_q3_spv_164));
  if(app.apiVersion>=VK_API_VERSION_1_1&&props.apiVersion>=VK_API_VERSION_1_1){
   auto properties2=reinterpret_cast<PFN_vkGetPhysicalDeviceProperties2>(vkGetInstanceProcAddr(instance,"vkGetPhysicalDeviceProperties2"));
   if(properties2){
    VkPhysicalDeviceSubgroupProperties sub{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SUBGROUP_PROPERTIES};
    VkPhysicalDeviceProperties2 p2{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2};p2.pNext=&sub;properties2(physical,&p2);
    if((sub.supportedStages&VK_SHADER_STAGE_COMPUTE_BIT)&&(sub.supportedOperations&VK_SUBGROUP_FEATURE_BASIC_BIT)&&(sub.supportedOperations&VK_SUBGROUP_FEATURE_ARITHMETIC_BIT))
     add_pipeline(264,64,lc_q3_spv_264,sizeof(lc_q3_spv_264));
   }
  }
  if(pipelines.empty())throw std::runtime_error("No working Q3 Vulkan pipeline");
  if(!select_workgroup(64))select_workgroup(pipelines.front().first);
  VkDescriptorPoolSize ps{VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,3*(replay_limit+1)};VkDescriptorPoolCreateInfo dpi{VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO};dpi.maxSets=replay_limit+1;dpi.flags=VK_DESCRIPTOR_POOL_CREATE_FREE_DESCRIPTOR_SET_BIT;dpi.poolSizeCount=1;dpi.pPoolSizes=&ps;check(vkCreateDescriptorPool(device,&dpi,nullptr,&pool));
  VkDescriptorSetAllocateInfo da{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO};da.descriptorPool=pool;da.descriptorSetCount=1;da.pSetLayouts=&layout;check(vkAllocateDescriptorSets(device,&da,&set));
  VkCommandPoolCreateInfo cpi{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};cpi.queueFamilyIndex=family;cpi.flags=VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT;check(vkCreateCommandPool(device,&cpi,nullptr,&cp));
  VkCommandBufferAllocateInfo ca{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};ca.commandPool=cp;ca.level=VK_COMMAND_BUFFER_LEVEL_PRIMARY;ca.commandBufferCount=1;check(vkAllocateCommandBuffers(device,&ca,&cmd));
  VkFenceCreateInfo fi{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};check(vkCreateFence(device,&fi,nullptr,&fence));
 }
 bool select_workgroup(unsigned wg){
  for(const auto &p:pipelines)if(p.first==wg){pipeline=p.second;workgroup=wg;return true;}
  return false;
 }
 void wait_prefetch(){if(prefetch.valid())prefetch.get();}
 // Only used for immutable model tensors. Caller must close this runtime
 // before releasing model memory. Training probes never register pointers.
 void prepare_next(const void* current,int busy_slot){
  if(!overlap_enabled)return;
  auto it=successors.find(current);if(it==successors.end())return;
  auto target=it->second;
  if(!target.key||target.key==current||!target.bytes)return;
  const size_t padded=(target.bytes+3)&~size_t(3);
  if(padded>limit||cached+padded<=limit)return;
  for(const auto&e:cache)if(e.key==target.key&&e.bytes==target.bytes)return;
  for(const auto&st:stages)if(st.value.key==target.key&&st.value.bytes==target.bytes)return;
  int slot=busy_slot>=0?1-busy_slot:next_stage;
  auto&st=stages[slot];
  try{
   if(!st.buffer||st.buffer->bytes<padded){clear_recorded();st.buffer=alloc(padded);}
   st.value=target;auto*dst=st.buffer->map;
   prefetch=std::async(std::launch::async,[dst,target,padded]{
    std::memcpy(dst,target.key,target.bytes);
    std::memset(static_cast<char*>(dst)+target.bytes,0,padded-target.bytes);
   });
   ++prefetch_starts;
  }catch(...){st.value={};}
 }
 bool run(const void* weights,const float* x,float* y,uint32_t rows,uint32_t cols,uint32_t stride,uint32_t tokens=1,size_t x_span=0,size_t y_span=0,bool immutable_model=false){
  wait_prefetch();
  size_t bytes=size_t(rows)*stride,padded=(bytes+3)&~size_t(3);
  if(!rows||!cols||!tokens||cols%256||rows>props.limits.maxComputeWorkGroupCount[0]||tokens>props.limits.maxComputeWorkGroupCount[1]||padded>limit||padded>props.limits.maxStorageBufferRange||size_t(cols)*tokens*4>props.limits.maxStorageBufferRange||size_t(rows)*tokens*4>props.limits.maxStorageBufferRange)return false;
  if(immutable_model){if(previous_weight&&successors.size()<4096)successors[previous_weight]={weights,bytes};previous_weight=weights;}
  auto it=std::find_if(cache.begin(),cache.end(),[&](const Entry&e){return e.key==weights&&e.bytes==bytes;});
  if(it==cache.end()){
   // A sequential transformer scan would thrash an LRU smaller than the model.
   // Keep the admitted immutable matrices resident; reuse a staging buffer for the rest.
   if(cached+padded>limit){
    if(immutable_model&&overlap_enabled){
     int slot=-1;
     for(int i=0;i<2;i++)if(stages[i].value.key==weights&&stages[i].value.bytes==bytes){slot=i;++prefetch_hits;break;}
     if(slot<0){
      slot=next_stage;auto&st=stages[slot];
      if(!st.buffer||st.buffer->bytes<padded){clear_recorded();st.buffer=alloc(padded);}
      std::memcpy(st.buffer->map,weights,bytes);std::memset(static_cast<char*>(st.buffer->map)+bytes,0,padded-bytes);
      st.value={weights,bytes};
     }
     next_stage=1-slot;
     prepare_next(weights,slot);
     return dispatch(*stages[slot].buffer,padded,x,y,rows,cols,stride,tokens,x_span,y_span);
    }
    if(!staging||staging->bytes<padded){clear_recorded();staging=alloc(padded);}
    std::memcpy(staging->map,weights,bytes);std::memset(static_cast<char*>(staging->map)+bytes,0,padded-bytes);
    return dispatch(*staging,padded,x,y,rows,cols,stride,tokens,x_span,y_span);
   }
   // Lossless row alignment: never change Q3 bytes, scales or dimensions.
   uint32_t resident_stride=stride;
   if(align_weight_rows&&stride<=UINT32_MAX-63){
    const uint32_t candidate=(stride+63u)&~63u;
    const size_t candidate_size=size_t(rows)*candidate;
    if(candidate_size<=limit-cached&&candidate_size<=props.limits.maxStorageBufferRange)resident_stride=candidate;
   }
   const size_t resident_bytes=(size_t(rows)*resident_stride+3)&~size_t(3);
   auto b=alloc(resident_bytes);
   std::memset(b->map,0,resident_bytes);
   if(resident_stride==stride)std::memcpy(b->map,weights,bytes);
   else for(uint32_t row=0;row<rows;row++)std::memcpy(static_cast<char*>(b->map)+size_t(row)*resident_stride,static_cast<const char*>(weights)+size_t(row)*stride,stride);
   cached+=resident_bytes;
   cache.push_back({weights,bytes,std::move(b),resident_stride});it=cache.end()-1;
  }
  // Frequently reused matrices stay mapped; no per-token weight upload on hits.
  if(immutable_model)prepare_next(weights,-1);
  return dispatch(*it->buffer,it->buffer->bytes,x,y,rows,cols,it->stride,tokens,x_span,y_span);
 }
 void clear_recorded(){
  for(auto&r:recorded){vkFreeCommandBuffers(device,cp,1,&r.command);vkFreeDescriptorSets(device,pool,1,&r.descriptors);}
  recorded.clear();
 }
 bool dispatch(Buffer&w,size_t padded,const float*x,float*y,uint32_t rows,uint32_t cols,uint32_t stride,uint32_t tokens,size_t x_span,size_t y_span){
  const size_t x_bytes=size_t(cols)*tokens*4,y_bytes=size_t(rows)*tokens*4;
  const uintptr_t xp=uintptr_t(x),yp=uintptr_t(y);
  // Do not create overlapping external memory imports.
  if((xp<=yp&&yp-xp<x_span)||(yp<=xp&&xp-yp<y_span)){x_span=0;y_span=0;}
  auto shared_in=import_host(const_cast<float*>(x),x_bytes,x_span);
  auto shared_out=import_host(y,y_bytes,y_span);
  if(!shared_in){if(!in||in->bytes<x_bytes){clear_recorded();in=alloc(x_bytes);}std::memcpy(in->map,x,x_bytes);}
  if(!shared_out){if(!out||out->bytes<y_bytes){clear_recorded();out=alloc(y_bytes);}}
  const auto input_buffer=shared_in?shared_in->buf:in->buf;
  const auto output_buffer=shared_out?shared_out->buf:out->buf;
  VkCommandBuffer command=cmd;VkDescriptorSet descriptors=set;
  bool replay=false;
  const bool reusable=!shared_in&&!shared_out;
  if(reusable){
   auto it=std::find_if(recorded.begin(),recorded.end(),[&](const Recorded&r){
    return r.weight==w.serial&&r.input==in->serial&&r.output==out->serial&&r.pipeline==pipeline&&r.rows==rows&&r.cols==cols&&r.stride==stride&&r.tokens==tokens;
   });
   if(it!=recorded.end()){command=it->command;descriptors=it->descriptors;replay=true;++replays;}
   else if(recorded.size()<replay_limit){
    VkDescriptorSetAllocateInfo da{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO};da.descriptorPool=pool;da.descriptorSetCount=1;da.pSetLayouts=&layout;
    VkDescriptorSet ds{};
    if(vkAllocateDescriptorSets(device,&da,&ds)==VK_SUCCESS){
     VkCommandBufferAllocateInfo ca{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};ca.commandPool=cp;ca.level=VK_COMMAND_BUFFER_LEVEL_PRIMARY;ca.commandBufferCount=1;
     VkCommandBuffer cb{};
     if(vkAllocateCommandBuffers(device,&ca,&cb)==VK_SUCCESS){
      recorded.push_back({w.serial,in->serial,out->serial,pipeline,rows,cols,stride,tokens,cb,ds});command=cb;descriptors=ds;
     }else vkFreeDescriptorSets(device,pool,1,&ds);
    }
   }
  }
  if(!replay){
  VkDescriptorBufferInfo infos[3]={{w.buf,0,padded},{input_buffer,0,x_bytes},{output_buffer,0,y_bytes}};
  VkWriteDescriptorSet writes[3]{};for(uint32_t i=0;i<3;i++){writes[i].sType=VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;writes[i].dstSet=descriptors;writes[i].dstBinding=i;writes[i].descriptorCount=1;writes[i].descriptorType=VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;writes[i].pBufferInfo=&infos[i];}vkUpdateDescriptorSets(device,3,writes,0,nullptr);
  check(vkResetCommandBuffer(command,0));VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};begin.flags=command==cmd?VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT:0;check(vkBeginCommandBuffer(command,&begin));
  vkCmdBindPipeline(command,VK_PIPELINE_BIND_POINT_COMPUTE,pipeline);vkCmdBindDescriptorSets(command,VK_PIPELINE_BIND_POINT_COMPUTE,pl,0,1,&descriptors,0,nullptr);
  uint32_t push[]={rows,cols,stride,tokens};vkCmdPushConstants(command,pl,VK_SHADER_STAGE_COMPUTE_BIT,0,sizeof(push),push);vkCmdDispatch(command,rows,tokens,1);
  VkMemoryBarrier barrier{VK_STRUCTURE_TYPE_MEMORY_BARRIER};barrier.srcAccessMask=VK_ACCESS_SHADER_WRITE_BIT;barrier.dstAccessMask=VK_ACCESS_HOST_READ_BIT;
  vkCmdPipelineBarrier(command,VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,VK_PIPELINE_STAGE_HOST_BIT,0,1,&barrier,0,nullptr,0,nullptr);
  check(vkEndCommandBuffer(command));}
  VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};submit.commandBufferCount=1;submit.pCommandBuffers=&command;
  if(timeline&&wait_timeline){
   ++timeline_value;
   VkTimelineSemaphoreSubmitInfo values{VK_STRUCTURE_TYPE_TIMELINE_SEMAPHORE_SUBMIT_INFO};values.signalSemaphoreValueCount=1;values.pSignalSemaphoreValues=&timeline_value;
   submit.pNext=&values;submit.signalSemaphoreCount=1;submit.pSignalSemaphores=&timeline;
   check(vkQueueSubmit(queue,1,&submit,VK_NULL_HANDLE));
   VkSemaphoreWaitInfo wait{VK_STRUCTURE_TYPE_SEMAPHORE_WAIT_INFO};wait.semaphoreCount=1;wait.pSemaphores=&timeline;wait.pValues=&timeline_value;
   check(wait_timeline(device,&wait,UINT64_MAX));
  }else{
   check(vkResetFences(device,1,&fence));check(vkQueueSubmit(queue,1,&submit,fence));check(vkWaitForFences(device,1,&fence,VK_TRUE,UINT64_MAX));
  }
  if(shared_in)++imported_inputs;
  if(shared_out)++imported_outputs;else std::memcpy(y,out->map,y_bytes);
  return true;
 }
};
}
