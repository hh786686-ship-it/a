#include "llama.h"
#include "ggml-cpu.h"
#include "ggml-backend.h"
#include "device_perf.h"
#include <sched.h>
#include <algorithm>
#include <future>
#include <chrono>
#include <atomic>
#include <thread>
#include <mutex>
#include <condition_variable>
#include <fstream>
#include <cmath>
#include <limits>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>
#define LC_EXPORT extern "C" __attribute__((visibility("default")))
static thread_local std::string last_error;
extern "C" int lc_projection_open(int,int);
extern "C" void lc_projection_close();
extern "C" const char* lc_projection_error();
extern "C" unsigned long lc_projection_calls();
extern "C" unsigned long lc_projection_packed_calls();
extern "C" unsigned long lc_projection_runtime_calls();
extern "C" void lc_projection_set_overlap(int);
using OpenAudio=void*(*)(const char*,int);
using EncodeAudio=float*(*)(void*,const float*,int,int*,int*);
using FreeAudio=void(*)(void*);
using ThreadsAudio=void(*)(void*,int);
struct Engine {
    void *lib=nullptr,*audio=nullptr;
    EncodeAudio encode=nullptr;
    FreeAudio free_audio=nullptr;
    ThreadsAudio set_audio_threads=nullptr;
    int total_threads=4,initial_audio_threads=2;
    std::atomic<int> requested_audio_threads{2};
    bool verified_prefix=false;
    llama_model *model=nullptr;
    llama_context *ctx=nullptr;
    const llama_vocab *vocab=nullptr;
    int dim=0,nv=0,pos=0;
    bool started=false;
    int projection=0;
    bool parallel_head=false, pipeline=false, ended=false, adaptive=false, speculative=false;
    int chosen_threads=4,chosen_layers=0;
    std::atomic<int> thermal_status{-1};
    int applied_threads=0;
    int cool_checks=0, speculative_cooldown=0;
    double draft_gain=0.0, single_ms=0.0;
    unsigned draft_trials=0;
    std::chrono::steady_clock::time_point last_thermal_check{};
    llama_batch token_batch{}, embedding_batch{};
    bool token_batch_allocated=false, embedding_batch_allocated=false;
    std::atomic<unsigned long> draft_attempts{0},draft_accepted{0};
    ggml_threadpool_t tuned_pool=nullptr;
    std::atomic<int64_t> graph_reuses{0};
    llama_sampler* sampler=nullptr;
    int last_samples=-1;
    std::atomic<double> encoder_ms{0},prefill_ms{0},generate_ms{0};
    struct Encoded { std::vector<float> data; int frames=0, samples=0; };
    std::mutex mutex;
    std::condition_variable cv;
    std::thread encoder_thread, decoder_thread;
    bool closing=false, cancelled=false, encoder_done=false;
    int requested=0, encoded_samples=0;
    std::unique_ptr<Encoded> ready, last_encoded;
    std::string snapshot, pipeline_error;
    std::atomic<unsigned long> overlaps{0};
    std::atomic<bool> decoding{false};
    std::vector<float> pcm,old_emb;
    std::vector<llama_token> head,tail,previous;
    std::vector<llama_token> suffix_scratch,ids_scratch;
    std::vector<float> snapshot_scratch;
    std::string current,published;
    ~Engine(){
        stop_pipeline(false);
        if(token_batch_allocated)llama_batch_free(token_batch);
        if(embedding_batch_allocated)llama_batch_free(embedding_batch);
        if(ctx){if(tuned_pool)llama_detach_threadpool(ctx);llama_free(ctx);}
        if(tuned_pool)ggml_threadpool_free(tuned_pool);
        if(sampler)llama_sampler_free(sampler);
        if(projection)lc_projection_close();
        if(model)llama_model_free(model);
        if(audio&&free_audio)free_audio(audio);
        if(lib)dlclose(lib);
    }
    std::vector<llama_token> tokens(const std::string &s){
        int n=llama_tokenize(vocab,s.data(),int(s.size()),nullptr,0,false,true);
        if(n>=0)throw std::runtime_error("tokenizer length");
        std::vector<llama_token> result(-n);
        n=llama_tokenize(vocab,s.data(),int(s.size()),result.data(),int(result.size()),false,true);
        if(n<0)throw std::runtime_error("tokenizer failed");
        result.resize(n);return result;
    }
    std::string piece(llama_token id){
        static thread_local std::vector<char> b(256);
        if(b.size()<256)b.resize(256);
        int n=llama_token_to_piece(vocab,id,b.data(),int(b.size()),0,true);
        if(n<0){b.resize(-n);n=llama_token_to_piece(vocab,id,b.data(),int(b.size()),0,true);}
        return n>0?std::string(b.data(),n):std::string();
    }
    std::string decode_text(const std::vector<llama_token>&ids){
        std::string s;for(auto id:ids)s+=piece(id);
        const auto tag=s.find("<asr_text>");
        if(tag!=std::string::npos)s=s.substr(tag+10);
        else if(s.rfind("language ",0)==0)return {};
        const auto pipe=s.find('|');if(pipe!=std::string::npos)s.resize(pipe);
        // Avoid publishing a partial UTF-8 sequence.
        size_t i=0;
        while(i<s.size()){
            unsigned char c=s[i];size_t n=c<128?1:(c&0xe0)==0xc0?2:(c&0xf0)==0xe0?3:(c&0xf8)==0xf0?4:0;
            if(!n||i+n>s.size())break;
            bool valid=true;for(size_t j=1;j<n;j++)if((static_cast<unsigned char>(s[i+j])&0xc0)!=0x80)valid=false;
            if(!valid)break;i+=n;
        }
        s.resize(i);return s;
    }
    void batch(const llama_token *ids,const float *emb,int count,bool logits,bool all_logits=false){
        for(int start=0;start<count;start+=128){
            int n=std::min(128,count-start);
            auto &b=emb?embedding_batch:token_batch;
            auto &allocated=emb?embedding_batch_allocated:token_batch_allocated;
            if(!allocated){b=llama_batch_init(128,emb?dim:0,1);allocated=true;}
            b.n_tokens=n;
            for(int i=0;i<n;i++){
                if(emb)std::copy_n(emb+size_t(start+i)*dim,dim,b.embd+size_t(i)*dim);
                else b.token[i]=ids[start+i];
                b.pos[i]=pos+i;b.n_seq_id[i]=1;b.seq_id[i][0]=0;
                b.logits[i]=logits&&(all_logits||start+i==count-1);
            }
            int rc=llama_decode(ctx,b);
            if(projection && *lc_projection_error())throw std::runtime_error(lc_projection_error());
            if(rc)throw std::runtime_error("llama decode failed: "+std::to_string(rc));
            pos+=n;
        }
    }
    void reset(){
        // The system prompt is invariant across utterances. Keep its exact KV rows.
        if(pos>=int(head.size()) && llama_memory_seq_rm(llama_get_memory(ctx),0,int(head.size()),-1))pos=int(head.size());
        else {llama_memory_clear(llama_get_memory(ctx),false);pos=0;}
        pcm.clear();old_emb.clear();previous.clear();current.clear();published.clear();started=true;ended=false;last_samples=-1;
    }
    using Clock=std::chrono::steady_clock;
    static double elapsed(Clock::time_point t){return std::chrono::duration<double,std::milli>(Clock::now()-t).count();}
    Encoded encode_snapshot(const std::vector<float>& input){
        auto t=Clock::now();
        int frames=0,ed=0;
        if(set_audio_threads)set_audio_threads(audio,requested_audio_threads.load());
        std::unique_ptr<float,decltype(&std::free)> e(encode(audio,input.data(),int(input.size()),&frames,&ed),std::free);
        encoder_ms.store(elapsed(t));
        if(!e||frames<=0||ed!=dim)throw std::runtime_error("audio encoder failed");
        Encoded result;result.frames=frames;result.samples=int(input.size());
        result.data.assign(e.get(),e.get()+size_t(frames)*dim);return result;
    }
    int temperature_status(){
        // Android's public thermal API; tolerate unavailable API/permissions.
        void* lib=dlopen("libandroid.so",RTLD_NOW|RTLD_LOCAL);
        if(!lib)return -1;
        using Acquire=void*(*)();using Get=int(*)(void*);using Release=void(*)(void*);
        auto acquire=reinterpret_cast<Acquire>(dlsym(lib,"AThermal_acquireManager"));
        auto get=reinterpret_cast<Get>(dlsym(lib,"AThermal_getCurrentThermalStatus"));
        auto release=reinterpret_cast<Release>(dlsym(lib,"AThermal_releaseManager"));
        int status=-1;
        if(acquire&&get&&release){auto mgr=acquire();if(mgr){status=get(mgr);release(mgr);}}
        dlclose(lib);return status;
    }
    void attach_tuned_pool(){
        if(!adaptive||!ctx||chosen_threads<1)return;
        cpu_set_t allowed;CPU_ZERO(&allowed);
        if(sched_getaffinity(0,sizeof(allowed),&allowed))return;
        std::vector<std::pair<int,int>> ranked;
        std::map<int,double> measured;
        for(const auto&sample:lc_perf::probe())measured[sample.cpu]=sample.dot_ns+sample.large_ns*4;
        for(int i=0;i<std::min(int(GGML_MAX_N_THREADS),int(CPU_SETSIZE));i++){
            if(!CPU_ISSET(i,&allowed))continue;
            int cap=0;
            std::ifstream capacity("/sys/devices/system/cpu/cpu"+std::to_string(i)+"/cpu_capacity");
            if(!(capacity>>cap)){
                std::ifstream freq("/sys/devices/system/cpu/cpu"+std::to_string(i)+"/cpufreq/cpuinfo_max_freq");
                freq>>cap;
            }
            ranked.emplace_back(cap,i);
        }
        if(ranked.empty())return;
        std::sort(ranked.begin(),ranked.end(),[&](auto a,auto b){
            // Respect OS capacity first; use measured Q3 and memory latency within each cluster.
            if(a.first!=b.first)return a.first>b.first;
            if(measured.count(a.second)&&measured.count(b.second))return measured.at(a.second)<measured.at(b.second);
            return a.second<b.second;
        });
        int n=std::min(chosen_threads,int(ranked.size()));
        auto pp=ggml_threadpool_params_default(n);
        for(int j=0;j<n;j++)pp.cpumask[ranked[j].second]=true;
        pp.strict_cpu=true;pp.poll=20;
        tuned_pool=ggml_threadpool_new(&pp);
        if(tuned_pool){chosen_threads=n;llama_attach_threadpool(ctx,tuned_pool,tuned_pool);llama_set_n_threads(ctx,n,n);applied_threads=n;}
    }
    void tune_thermal(){
        if(!adaptive)return;
        auto now=Clock::now();
        if(now-last_thermal_check<std::chrono::seconds(2))return;
        last_thermal_check=now;
        thermal_status.store(temperature_status());
        const int status=thermal_status.load();
        if(projection)lc_projection_set_overlap(status<3&&chosen_threads<=2?1:0);
        int n=applied_threads>0?applied_threads:chosen_threads;
        if(status>=3){cool_checks=0;n=std::max(1,chosen_threads/2);}
        else if(status>=0&&status<=1){if(++cool_checks>=3){n=std::min(chosen_threads,n+1);cool_checks=0;}}
        else cool_checks=0;
        if(pipeline&&set_audio_threads&&status<3){
            const double a=encoder_ms.load(),d=prefill_ms.load()+generate_ms.load();
            if(a>0&&d>0){
                const int preferred=a>1.5*d?std::max(1,n-1):n;
                n=preferred;
            }
        }
        if(pipeline&&set_audio_threads)requested_audio_threads.store(std::max(1,std::min(initial_audio_threads+1,(status>=3?std::max(2,total_threads/2):total_threads)-n)));
        if(n!=applied_threads){llama_set_n_threads(ctx,n,n);applied_threads=n;}
    }
    llama_token greedy(int row=-1){
        llama_token id=-1;
        if(sampler)id=llama_get_sampled_token_ith(ctx,row);
        if(id<0){
            const float* lg=llama_get_logits_ith(ctx,row);
            if(!lg)throw std::runtime_error("missing decoder logits");
            id=llama_token(std::max_element(lg,lg+nv)-lg);
        }
        if(id<0||id>=nv)throw std::runtime_error("invalid token");
        return id;
    }
    bool stop_token(llama_token id){
        if(llama_vocab_is_eog(vocab,id))return true;
        const auto part=piece(id);
        return part=="<|im_end|>"||part=="<|endoftext|>"||part.find('|')!=std::string::npos;
    }
    // Only propose a second token when the first is already verified. The
    // second must match the same model's logits at the first proposed token.
    // On mismatch remove its KV row and decode the actual greedy token.
    llama_token draft_next(const std::vector<llama_token>&ids,llama_token first){
        if(ids.size()+1<previous.size()&&previous[ids.size()]==first)
            return previous[ids.size()+1];
        if(ids.size()>=2)for(size_t i=ids.size()-2;i>0;--i){
            if(i+2<ids.size()&&ids[i-1]==ids[ids.size()-2]&&
               ids[i]==ids.back()&&ids[i+1]==first)return ids[i+2];
        }
        return -1;
    }
    void decode_encoded(const Encoded&enc,bool final){
        tune_thermal();
        if(final && ended && last_samples==enc.samples){
            if(current.rfind(published,0)==0)published=current;
            return;
        }
        auto ms=[](auto t){return elapsed(t);};
        const auto projection_before=lc_projection_calls();
        auto prefill_start=Clock::now();
        const int frames=enc.frames;const float* e=enc.data.data();
        if(!e||frames<=0)throw std::runtime_error("audio encoder failed");
        int keep=0;
        while(keep<frames&&size_t(keep+1)*dim<=old_emb.size()&&
              std::memcmp(e+size_t(keep)*dim,old_emb.data()+size_t(keep)*dim,size_t(dim)*4)==0)keep++;
        int retained=int(head.size())+keep;
        if(pos==0||!llama_memory_seq_rm(llama_get_memory(ctx),0,retained,-1)){
            llama_memory_clear(llama_get_memory(ctx),false);pos=0;keep=0;
            batch(head.data(),nullptr,int(head.size()),false);
        }else pos=retained;
        if(frames>keep)batch(nullptr,e+size_t(keep)*dim,frames-keep,false);
        old_emb.assign(e,e+size_t(frames)*dim);
        auto&suffix=suffix_scratch;suffix.assign(tail.begin(),tail.end());
        auto&ids=ids_scratch;ids.assign(previous.begin(),previous.end());
        // Reference R2T2 rollback: keep prior stable prefix, regenerate the
        // provisional tail. Keep two tokens to tolerate UTF-8 boundary changes.
        if(ids.size()>2)ids.resize(ids.size()-2);else ids.clear();
        bool prefix_ended=false;
        if(verified_prefix&&!ids.empty()){
            auto proposed=std::move(ids);ids.clear();
            batch(suffix.data(),nullptr,int(suffix.size()),true);
            // Verify batches of prior tokens using the current audio, not stale KV.
            // A rejected suffix never enters the accepted transcript.
            for(size_t off=0;off<proposed.size();){
                const int count=int(std::min(size_t(16),proposed.size()-off));
                auto expected=greedy();
                if(expected!=proposed[off]){
                    if(stop_token(expected))prefix_ended=true;
                    else{ids.push_back(expected);batch(&expected,nullptr,1,true);}
                    break;
                }
                const int start=pos;
                batch(proposed.data()+off,nullptr,count,true,true);
                int accepted=1;
                for(;accepted<count;accepted++){
                    expected=greedy(accepted-1);
                    if(expected!=proposed[off+accepted])break;
                }
                ids.insert(ids.end(),proposed.begin()+off,proposed.begin()+off+accepted);
                if(accepted<count){
                    if(!llama_memory_seq_rm(llama_get_memory(ctx),0,start+accepted,-1))
                        throw std::runtime_error("verified prefix rollback failed");
                    pos=start+accepted;
                    if(stop_token(expected))prefix_ended=true;
                    else{ids.push_back(expected);batch(&expected,nullptr,1,true);}
                    break;
                }
                off+=count;
            }
        }else{
            suffix.insert(suffix.end(),ids.begin(),ids.end());
            batch(suffix.data(),nullptr,int(suffix.size()),true);
        }
        prefill_ms.store(prefill_ms.load()+ms(prefill_start));
        auto generation_start=Clock::now();
        ended=prefix_ended;
        for(int i=0;i<32&&!ended;){
            const auto id=greedy();
            if(stop_token(id)){ended=true;break;}
            const bool probe=speculative_cooldown==0;
            if(speculative_cooldown>0)--speculative_cooldown;
            const auto next=speculative&&probe&&i<31?draft_next(ids,id):-1;
            if(next>=0&&next<nv&&!stop_token(next)){
                const int start=pos;
                llama_token draft[]={id,next};
                const auto draft_start=Clock::now();
                batch(draft,nullptr,2,true,true);
                ++draft_attempts;
                const auto actual=greedy(0);
                ids.push_back(id);++i;
                if(actual==next){
                    ++draft_accepted;ids.push_back(next);++i;
                    const double gain=single_ms>0?2*single_ms-elapsed(draft_start):1;
                    draft_gain=0.8*draft_gain+0.2*gain;
                    if(++draft_trials>=4&&draft_gain<0)speculative_cooldown=24;
                    continue;
                }
                if(!llama_memory_seq_rm(llama_get_memory(ctx),0,start+1,-1))
                    throw std::runtime_error("speculative KV rollback failed");
                pos=start+1;
                if(stop_token(actual)){ended=true;break;}
                ids.push_back(actual);++i;batch(&actual,nullptr,1,true);
                const double gain=single_ms>0?2*single_ms-elapsed(draft_start):-1;
                draft_gain=0.8*draft_gain+0.2*gain;
                if(++draft_trials>=4&&draft_gain<0)speculative_cooldown=24;
                continue;
            }
            ids.push_back(id);++i;const auto single_start=Clock::now();batch(&id,nullptr,1,true);
            const double measured=elapsed(single_start);single_ms=single_ms>0?0.8*single_ms+0.2*measured:measured;
        }
        if(projection && lc_projection_calls()==projection_before)throw std::runtime_error("Selected projection backend did not execute");
        generate_ms=ms(generation_start);last_samples=enc.samples;
        graph_reuses.store(llama_perf_context(ctx).n_reused);
        previous=ids;current=decode_text(ids);
        if(final){if(current.rfind(published,0)==0)published=current;return;}
        if(ids.size()>2)ids.resize(ids.size()-2);else ids.clear();
        auto stable=decode_text(ids);
        if(stable.rfind(published,0)==0)published=stable;
    }
    void recognize(bool final){
        if(pcm.empty())return;
        if(final&&ended&&last_samples==int(pcm.size())){
            if(current.rfind(published,0)==0)published=current;return;
        }
        prefill_ms=0;
        Encoded enc;
        if(pos==0&&parallel_head){
            auto job=std::async(std::launch::async,[&](){return encode_snapshot(pcm);});
            auto t=Clock::now();
            batch(head.data(),nullptr,int(head.size()),false);
            prefill_ms=elapsed(t);enc=job.get();
        }else enc=encode_snapshot(pcm);
        decode_encoded(enc,final);
    }
    void fail_pipeline(const char* message){
        std::lock_guard<std::mutex> lock(mutex);
        pipeline_error=message;cancelled=true;cv.notify_all();
    }
    void start_pipeline(){
        stop_pipeline(false);reset();
        if(!pipeline)return;
        {std::lock_guard<std::mutex> lock(mutex);
         closing=false;cancelled=false;encoder_done=false;requested=0;encoded_samples=0;
         ready.reset();last_encoded.reset();snapshot.clear();pipeline_error.clear();overlaps=0;}
        encoder_thread=std::thread([this]{
            lc_perf::Hint hint(180000000,adaptive);
            try{
                while(true){
                    std::vector<float> input;
                    {std::unique_lock<std::mutex> lock(mutex);
                     cv.wait(lock,[&]{return cancelled||closing||requested>encoded_samples;});
                     if(cancelled)break;
                     if(requested<=encoded_samples&&closing)break;
                     input=pcm;}
                    if(decoding.load())++overlaps;
                    auto result=std::make_unique<Encoded>(encode_snapshot(input));
                    hint.report(encoder_ms.load());
                    {std::lock_guard<std::mutex> lock(mutex);
                     if(cancelled)break;
                     encoded_samples=result->samples;ready=std::move(result);cv.notify_all();}
                }
            }catch(const std::exception&ex){fail_pipeline(ex.what());}
            {std::lock_guard<std::mutex> lock(mutex);encoder_done=true;cv.notify_all();}
        });
        decoder_thread=std::thread([this]{
            lc_perf::Hint hint(220000000,adaptive);
            try{
                // The invariant text prefix may run while the first audio snapshot encodes.
                if(pos==0){auto t=Clock::now();batch(head.data(),nullptr,int(head.size()),false);prefill_ms=elapsed(t);}
                while(true){
                    std::unique_ptr<Encoded> enc;
                    {std::unique_lock<std::mutex> lock(mutex);
                     cv.wait(lock,[&]{return cancelled||ready||encoder_done;});
                     if(cancelled)break;
                     if(!ready&&encoder_done)break;
                     enc=std::move(ready);}
                    decoding=true;prefill_ms=0;
                    auto decode_start=Clock::now();
                    decode_encoded(*enc,false);
                    hint.report(elapsed(decode_start));
                    decoding=false;
                    {std::lock_guard<std::mutex> lock(mutex);
                     last_encoded=std::move(enc);snapshot=published;}
                }
                // Flush the final complete snapshot only after the encoder has drained.
                bool finalize=false;
                {std::lock_guard<std::mutex> lock(mutex);finalize=closing&&!cancelled;}
                if(finalize&&last_encoded){prefill_ms=0;decode_encoded(*last_encoded,true);
                    std::lock_guard<std::mutex> lock(mutex);snapshot=published;}
            }catch(const std::exception&ex){decoding=false;fail_pipeline(ex.what());}
        });
    }
    void stop_pipeline(bool drain){
        if(!pipeline)return;
        {std::lock_guard<std::mutex> lock(mutex);closing=true;if(!drain)cancelled=true;cv.notify_all();}
        if(encoder_thread.joinable())encoder_thread.join();
        if(decoder_thread.joinable())decoder_thread.join();
    }
    std::string push_pipeline(const float* input,int n){
        std::lock_guard<std::mutex> lock(mutex);
        if(!pipeline_error.empty())throw std::runtime_error(pipeline_error);
        if(!started||closing||n<0||pcm.size()+size_t(n)>16000*12)throw std::runtime_error("invalid pipeline stream");
        pcm.insert(pcm.end(),input,input+n);
        requested=int(pcm.size());cv.notify_all();
        return snapshot;
    }
    std::string finish_pipeline(){
        stop_pipeline(true);
        std::lock_guard<std::mutex> lock(mutex);
        if(!pipeline_error.empty())throw std::runtime_error(pipeline_error);
        return snapshot;
    }

};
LC_EXPORT const char* lc_llama_cpu_probe(){
    static thread_local std::string report;
    try{report=lc_perf::report();}catch(const std::exception&e){report=e.what();}
    return report.c_str();
}
LC_EXPORT const char* lc_llama_error(){return last_error.c_str();}
LC_EXPORT void* lc_llama_open(const char* path,int threads,int gpu_layers){
    try{
        auto e=std::make_unique<Engine>();
        e->lib=dlopen("libcrispasr.so",RTLD_NOW|RTLD_LOCAL);
        if(!e->lib)throw std::runtime_error("Crisp audio library unavailable");
        auto open=reinterpret_cast<OpenAudio>(dlsym(e->lib,"lc_audio_open"));
        e->encode=reinterpret_cast<EncodeAudio>(dlsym(e->lib,"lc_audio_encode"));
        e->free_audio=reinterpret_cast<FreeAudio>(dlsym(e->lib,"lc_audio_free"));
        e->set_audio_threads=reinterpret_cast<ThreadsAudio>(dlsym(e->lib,"lc_audio_set_threads"));
        if(!open||!e->encode||!e->free_audio)throw std::runtime_error("Crisp audio API unavailable");
        setenv("CRISP_AUDIO_WINDOWED_ATTN","1",1);
        setenv("LIVECHINESE_ACOUSTIC_CACHE","1",1);
        const bool speculative_stream=gpu_layers==1015;
        const bool resident_stream=gpu_layers==1016;
        const bool projection_auto=gpu_layers==1017;
        const bool full_gpu=gpu_layers==1018;
        const bool fixed_cpu=gpu_layers==1019;
        const bool fixed_gpu=gpu_layers==1020;
        const bool native_ops=gpu_layers==1021;
        const bool verified_stream=gpu_layers==1022;
        const bool nnapi_stream=gpu_layers==1023;
        e->verified_prefix=verified_stream;
        const bool fixed_graph=fixed_cpu||fixed_gpu;
        const bool full_resident=full_gpu||fixed_gpu;
        e->speculative=speculative_stream||resident_stream||projection_auto||full_resident||fixed_cpu||native_ops||verified_stream||nnapi_stream;
        const bool combined=gpu_layers==1007;
        const bool fused_repacked=gpu_layers==1012;
        const bool vulkan_stream=gpu_layers==1013;
        const bool sdot_stream=gpu_layers==1014;
        const bool auto_layers=gpu_layers==1003||combined||resident_stream||native_ops;
        const bool sdot=gpu_layers==1002||sdot_stream;
        const bool packed=gpu_layers==1008;
        const bool vulkan_q3=gpu_layers==1009||vulkan_stream;
        const bool fused_stream=gpu_layers==1010;
        const bool repacked_stream=gpu_layers==1011||fused_repacked;
        e->adaptive=auto_layers||fused_repacked||vulkan_stream||sdot_stream||speculative_stream||projection_auto||full_resident||fixed_cpu||native_ops||verified_stream||nnapi_stream;
        const bool sampler_mode=gpu_layers==1004||combined||fused_repacked||vulkan_stream;
        const bool fusion=gpu_layers==1005||fused_stream||fused_repacked;
        const bool mel=gpu_layers==1006||combined||fused_stream||repacked_stream||vulkan_stream||sdot_stream||speculative_stream||resident_stream||projection_auto||full_resident||fixed_cpu||native_ops||verified_stream||nnapi_stream;
        setenv("LIVECHINESE_Q3_FUSED",fusion?"1":"0",1);
        setenv("LIVECHINESE_INCREMENTAL_MEL",mel?"1":"0",1);
        setenv("LIVECHINESE_SIMD_MEL",mel?"1":"0",1);
        setenv("LIVECHINESE_ACOUSTIC_GRAPH_CACHE",mel?"1":"0",1);
        setenv("LIVECHINESE_INCREMENTAL_CONV",mel?"1":"0",1);
        setenv("LIVECHINESE_FIXED_KV_GRAPH",fixed_graph?"1":"0",1);
        if(fusion||mel)gpu_layers=0;
        setenv("LIVECHINESE_Q3_SDOT",sdot?"1":"0",1);
        if(sdot||packed)gpu_layers=-4;
        if(vulkan_q3)gpu_layers=-5;
        if(repacked_stream)gpu_layers=-6;
        if(projection_auto)gpu_layers=-7;
        if(nnapi_stream)gpu_layers=-8;
        if(auto_layers||(!fused_repacked&&!vulkan_stream&&sampler_mode))gpu_layers=0;
        if(full_resident)gpu_layers=999;
        e->pipeline=gpu_layers==1001||combined||fused_stream||repacked_stream||vulkan_stream||sdot_stream||speculative_stream||resident_stream||projection_auto||full_resident||fixed_cpu||native_ops||verified_stream||nnapi_stream;
        e->parallel_head=(gpu_layers==1000||e->pipeline) && threads>=4;
        if(gpu_layers==1000||gpu_layers==1001)gpu_layers=0;
        e->total_threads=std::max(1,threads);
        e->initial_audio_threads=e->parallel_head?std::max(1,threads/2):e->total_threads;
        e->requested_audio_threads.store(e->initial_audio_threads);
        e->audio=open(path,e->initial_audio_threads);if(!e->audio)throw std::runtime_error("Q3 audio open failed");
        setenv("LLAMA_GRAPH_REUSE_DISABLE","0",1);
        llama_backend_init();
        if(full_resident){
            auto dev=ggml_backend_dev_by_type(GGML_BACKEND_DEVICE_TYPE_IGPU);
            if(!dev)dev=ggml_backend_dev_by_type(GGML_BACKEND_DEVICE_TYPE_GPU);
            if(!dev)throw std::runtime_error("No Vulkan GPU for resident inference");
            size_t free_bytes=0,total_bytes=0;ggml_backend_dev_memory(dev,&free_bytes,&total_bytes);
            std::ifstream file(path,std::ios::binary|std::ios::ate);
            const auto size=file.tellg();
            if(size<=0||free_bytes<size_t(size)+size_t(192)*1024*1024)throw std::runtime_error("Insufficient reported GPU memory for full resident decoder");
        }
        if(gpu_layers<0){
            e->projection=-gpu_layers;
            if(lc_projection_open(e->projection,threads))throw std::runtime_error(lc_projection_error());
            gpu_layers=0;
        }
        int loaded_layers=-1;
        auto load=[&](int layers,int nthreads,int policy=0){
            setenv("LIVECHINESE_NATIVE_OP_POLICY",std::to_string(policy).c_str(),1);
            if(e->ctx){llama_free(e->ctx);e->ctx=nullptr;}
            if(!e->model||loaded_layers!=layers){
                if(e->model){llama_model_free(e->model);e->model=nullptr;}
                auto mp=llama_model_default_params();mp.n_gpu_layers=layers;
                e->model=llama_model_load_from_file(path,mp);
                if(!e->model){loaded_layers=-1;return false;}
                loaded_layers=layers;
            }
            auto cp=llama_context_default_params();cp.offload_kqv=layers>0;cp.op_offload=layers>0;cp.flash_attn_type=LLAMA_FLASH_ATTN_TYPE_AUTO;cp.n_ctx=fixed_graph?512:1024;cp.n_batch=128;cp.n_threads=nthreads;cp.n_threads_batch=nthreads;cp.no_perf=false;
            e->ctx=llama_init_from_model(e->model,cp);return e->ctx!=nullptr;
        };
        int nthreads=std::max(1,e->parallel_head?threads-threads/2:threads);
        if(auto_layers){
            // Read available CPU capacities without hard-pinning the process.
            std::vector<int> caps;
            for(int i=0;i<64;i++){std::ifstream in("/sys/devices/system/cpu/cpu"+std::to_string(i)+"/cpu_capacity");int v=0;if(in>>v)caps.push_back(v);}
            int big=0;if(!caps.empty()){int peak=*std::max_element(caps.begin(),caps.end());for(int v:caps)if(v==peak)big++;}
            std::vector<int> counts={std::max(1,std::min(nthreads,big?big:2)),nthreads};
            std::sort(counts.begin(),counts.end());counts.erase(std::unique(counts.begin(),counts.end()),counts.end());
            double best=std::numeric_limits<double>::infinity();int best_l=0,best_t=nthreads,best_policy=0;
            std::vector<llama_token> reference;
            // Sequential loads of the same GGUF; no second checkpoint or simultaneous models.
            const std::vector<int> layer_options=native_ops?std::vector<int>{0,2,4,8}:resident_stream?std::vector<int>{0,1,2,4,6,8,12,16}:std::vector<int>{0,2,4};
            for(int layers:layer_options){
                const std::vector<int> policies=native_ops&&layers>0?std::vector<int>{0,1,2,4,8,5,10}:std::vector<int>{0};
                for(int policy:policies){
                if(!load(layers,nthreads,policy))continue;
                e->dim=llama_model_n_embd(e->model);
                std::vector<float> emb(size_t(e->dim)*4,0.01f);
                for(int n:counts){
                    llama_set_n_threads(e->ctx,n,n);llama_memory_clear(llama_get_memory(e->ctx),false);e->pos=0;
                    try{
                        e->batch(nullptr,emb.data(),4,true);
                        auto t=Engine::Clock::now();
                        std::vector<llama_token> signature;
                        const int vocab_size=llama_vocab_n_tokens(llama_model_get_vocab(e->model));
                        for(int k=0;k<3;k++){
                            e->batch(nullptr,emb.data(),1,true);
                            const float* lg=llama_get_logits_ith(e->ctx,-1);
                            if(!lg||vocab_size<=0||!std::all_of(lg,lg+vocab_size,[](float v){return std::isfinite(v);}))break;
                            signature.push_back(llama_token(std::max_element(lg,lg+vocab_size)-lg));
                        }
                        double elapsed=Engine::elapsed(t);
                        if(signature.size()!=3)continue;
                        if(reference.empty()&&layers==0)reference=signature;
                        if(signature==reference&&elapsed<best){best=elapsed;best_l=layers;best_t=n;best_policy=policy;}
                    }catch(const std::exception&){}
                }
            }
            }
            if(!std::isfinite(best)||!load(best_l,best_t,best_policy))throw std::runtime_error("auto calibration failed");
            e->chosen_layers=best_l;e->chosen_threads=best_t;
        }else{
            if(!load(gpu_layers,nthreads))throw std::runtime_error("Q3 decoder/context open failed");
            e->chosen_layers=gpu_layers;e->chosen_threads=nthreads;
        }
        e->attach_tuned_pool();
        e->pos=0;
        if(sampler_mode){
            e->sampler=llama_sampler_chain_init(llama_sampler_chain_default_params());
            llama_sampler_chain_add(e->sampler,llama_sampler_init_greedy());
            if(!llama_set_sampler(e->ctx,0,e->sampler)){llama_sampler_free(e->sampler);e->sampler=nullptr;}
        }
        e->vocab=llama_model_get_vocab(e->model);e->dim=llama_model_n_embd(e->model);e->nv=llama_vocab_n_tokens(e->vocab);
        e->head=e->tokens("<|im_start|>system\n<|im_end|>\n<|im_start|>user\n<|audio_start|>");
        e->tail=e->tokens("<|audio_end|><|im_end|>\n<|im_start|>assistant\nlanguage Chinese<asr_text>");
        return e.release();
    }catch(const std::exception&ex){last_error=ex.what();return nullptr;}
}
LC_EXPORT int lc_llama_start(void* p){
    try{static_cast<Engine*>(p)->start_pipeline();return 0;}catch(const std::exception&ex){last_error=ex.what();return -1;}
}
LC_EXPORT const char* lc_llama_feed(void*p,const float*pcm,int n){
    try{
        auto&e=*static_cast<Engine*>(p);
        if(e.pipeline){static thread_local std::string out;out=e.push_pipeline(pcm,n);return out.c_str();}
        if(!e.started||n<0||e.pcm.size()+size_t(n)>16000*12)throw std::runtime_error("invalid stream size");
        e.pcm.insert(e.pcm.end(),pcm,pcm+n);e.recognize(false);return e.published.c_str();
    }catch(const std::exception&ex){last_error=ex.what();return nullptr;}
}
LC_EXPORT const char* lc_llama_poll(void*p){
    try{
        auto&e=*static_cast<Engine*>(p);
        if(!e.pipeline)return e.published.c_str();
        std::lock_guard<std::mutex> lock(e.mutex);
        if(!e.pipeline_error.empty())throw std::runtime_error(e.pipeline_error);
        static thread_local std::string out;out=e.snapshot;return out.c_str();
    }catch(const std::exception&ex){last_error=ex.what();return nullptr;}
}
LC_EXPORT const char* lc_llama_finish(void*p){
    try{auto&e=*static_cast<Engine*>(p);if(e.pipeline){static thread_local std::string out;out=e.finish_pipeline();return out.c_str();}e.recognize(true);return e.published.c_str();}
    catch(const std::exception&ex){last_error=ex.what();return nullptr;}
}
LC_EXPORT void lc_llama_close(void*p){delete static_cast<Engine*>(p);}
LC_EXPORT unsigned long lc_llama_projection_calls(){return lc_projection_calls();}
LC_EXPORT unsigned long lc_llama_packed_calls(){return lc_projection_packed_calls();}
LC_EXPORT unsigned long lc_llama_runtime_calls(){return lc_projection_runtime_calls();}

LC_EXPORT double lc_llama_timing(void*p,int stage){auto&e=*static_cast<Engine*>(p);return stage==0?e.encoder_ms.load():stage==1?e.prefill_ms.load():stage==2?e.generate_ms.load():stage==3?double(e.overlaps.load()):stage==4?double(e.graph_reuses.load()):stage==5?e.chosen_layers:stage==6?e.chosen_threads:stage==7?e.thermal_status.load():stage==8?double(e.draft_attempts.load()):double(e.draft_accepted.load());}
LC_EXPORT void lc_llama_cancel(void*p){static_cast<Engine*>(p)->stop_pipeline(false);}
