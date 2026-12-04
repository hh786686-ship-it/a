#include <jni.h>
#include "voxtral4b.h"
#include <vector>
#include <stdexcept>
#include <cstdlib>
#include <string>
static void fail(JNIEnv* e,const char* msg){e->ThrowNew(e->FindClass("java/io/IOException"),msg);}
static jbyteArray output(JNIEnv* e,voxtral4b_stream* s){char buf[32768];int n=voxtral4b_stream_get_text(s,buf,sizeof(buf),nullptr,nullptr,nullptr);if(n<0){fail(e,"Text read failed");return nullptr;}jbyteArray a=e->NewByteArray(n);if(n)e->SetByteArrayRegion(a,0,n,reinterpret_cast<jbyte*>(buf));return a;}
#define JNI_FN(name) Java_org_livechinese_x2offline_MainActivity_##name
extern "C" JNIEXPORT jlong JNICALL JNI_FN(open)(JNIEnv* e,jobject,jstring path){const char* p=e->GetStringUTFChars(path,nullptr);auto params=voxtral4b_context_default_params();params.use_gpu=false;params.n_threads=4;params.flash_attn=false;setenv("CRISPASR_VOXTRAL4B_FUSED_QKV","0",1);setenv("CRISPASR_GGUF_MMAP","1",1);setenv("CRISPASR_GGUF_PRELOAD","0",1);setenv("CRISPASR_VOXTRAL4B_STREAM_CHUNK_MS","960",1);auto* c=voxtral4b_init_from_file(p,params);e->ReleaseStringUTFChars(path,p);return reinterpret_cast<jlong>(c);}
extern "C" JNIEXPORT jlong JNICALL JNI_FN(start)(JNIEnv*,jobject,jlong c){return reinterpret_cast<jlong>(voxtral4b_stream_open(reinterpret_cast<voxtral4b_context*>(c),240,8000));}
extern "C" JNIEXPORT jbyteArray JNICALL JNI_FN(feed)(JNIEnv* e,jobject,jlong p,jshortArray pcm,jint n){auto* s=reinterpret_cast<voxtral4b_stream*>(p);std::vector<jshort> raw(n);e->GetShortArrayRegion(pcm,0,n,raw.data());std::vector<float> f(n);for(int i=0;i<n;i++)f[i]=raw[i]/32768.f;int rc=voxtral4b_stream_feed(s,f.data(),n);if(rc<0){std::string msg="Native feed failed: "+std::to_string(rc);fail(e,msg.c_str());return nullptr;}return output(e,s);}
extern "C" JNIEXPORT jbyteArray JNICALL JNI_FN(finish)(JNIEnv* e,jobject,jlong p){auto* s=reinterpret_cast<voxtral4b_stream*>(p);if(voxtral4b_stream_flush(s)<0){fail(e,"Native flush failed");return nullptr;}return output(e,s);}
extern "C" JNIEXPORT void JNICALL JNI_FN(closeStream)(JNIEnv*,jobject,jlong p){voxtral4b_stream_close(reinterpret_cast<voxtral4b_stream*>(p));}
extern "C" JNIEXPORT void JNICALL JNI_FN(closeModel)(JNIEnv*,jobject,jlong p){voxtral4b_free(reinterpret_cast<voxtral4b_context*>(p));}
