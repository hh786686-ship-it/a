import 'dart:ffi' as f;
import 'dart:typed_data';
import 'package:ffi/ffi.dart';

typedef H = f.Pointer<f.Void>;
typedef O = f.Pointer<H>;
typedef S = f.Pointer<Utf8>;
final class ModelConfig extends f.Struct {
  external S family;
  external S config;
  external S weight;
  external S spec;
}
final class BackendConfig extends f.Struct {
  external S backend;
  @f.Int32()
  external int device;
  @f.Int32()
  external int threads;
}

/// Owns one alternate engine session. All methods run in the recognition isolate.
abstract interface class CalibrationCadence { int get calibrationStepMs; }

abstract class CaptionEngine {
  void start();
  String feed(Float32List pcm);
  String finish();
  void close();
}
class AlternativeR2T2 implements CaptionEngine {
  final f.DynamicLibrary lib;
  H _registry = f.nullptr, _model = f.nullptr, _session = f.nullptr;
  int samples = 0;
  String text = '';
  AlternativeR2T2._(this.lib);
  static AlternativeR2T2 open(String directory, String backend, int threads) {
    final a = AlternativeR2T2._(f.DynamicLibrary.open('libaudiocpp.so'));
    final out = calloc<H>();
    final path = directory.toNativeUtf8();
    final family = 'confucius4_r2t2'.toNativeUtf8();
    final task = 'asr'.toNativeUtf8(), mode = 'streaming'.toNativeUtf8();
    final be = backend.toNativeUtf8();
    final cfg = calloc<ModelConfig>(), bc = calloc<BackendConfig>();
    final opts = a.lib.lookupFunction<H Function(), H Function()>('audiocpp_options_create')();
    try {
      if (opts == f.nullptr) throw StateError('Cannot allocate audio.cpp options');
      a._check(a.lib.lookupFunction<f.Int32 Function(S,O), int Function(S,O)>('audiocpp_registry_create')(f.nullptr,out));
      a._registry = out.value;
      cfg.ref.family = family;
      out.value = f.nullptr;
      a._check(a.lib.lookupFunction<f.Int32 Function(H,S,f.Pointer<ModelConfig>,H,O), int Function(H,S,f.Pointer<ModelConfig>,H,O)>('audiocpp_model_load')(a._registry,path,cfg,f.nullptr,out));
      a._model = out.value;
      final set = a.lib.lookupFunction<f.Int32 Function(H,S,S), int Function(H,S,S)>('audiocpp_options_set');
      for (final pair in {'confucius4_r2t2.chunk_size_ms':'800','confucius4_r2t2.thinker_weight_type':'native','confucius4_r2t2.audio_encoder_weight_type':'native'}.entries) {
        final k=pair.key.toNativeUtf8(), v=pair.value.toNativeUtf8();
        try { a._check(set(opts,k,v)); } finally { calloc.free(k); calloc.free(v); }
      }
      bc.ref.backend=be; bc.ref.device=0; bc.ref.threads=threads;
      out.value=f.nullptr;
      a._check(a.lib.lookupFunction<f.Int32 Function(H,S,S,f.Pointer<BackendConfig>,H,O),int Function(H,S,S,f.Pointer<BackendConfig>,H,O)>('audiocpp_session_create')(a._model,task,mode,bc,opts,out));
      a._session=out.value;
      return a;
    } catch (_) { a.close(); rethrow; }
    finally {
      a._free('audiocpp_options_free',opts);
      for(final ptr in <f.Pointer>[out,path,family,task,mode,be,cfg,bc]) { calloc.free(ptr); }
    }
  }
  void _check(int status) {
    if(status == 0) return;
    final error=lib.lookupFunction<S Function(),S Function()>('audiocpp_last_error')();
    throw StateError('audio.cpp status $status: ${error == f.nullptr ? "" : error.toDartString()}');
  }
  void _free(String name,H handle) {
    if(handle != f.nullptr) lib.lookupFunction<f.Void Function(H),void Function(H)>(name)(handle);
  }
  void start() {
    final req=lib.lookupFunction<H Function(),H Function()>('audiocpp_request_create')();
    if(req == f.nullptr) throw StateError('Cannot allocate audio.cpp request');
    final empty=''.toNativeUtf8(), lang='Chinese'.toNativeUtf8();
    try {
      _check(lib.lookupFunction<f.Int32 Function(H,S,S),int Function(H,S,S)>('audiocpp_request_set_text')(req,empty,lang));
      _check(lib.lookupFunction<f.Int32 Function(H,H),int Function(H,H)>('audiocpp_stream_start')(_session,req));
      samples=0; text='';
    } finally { _free('audiocpp_request_free',req); calloc.free(empty); calloc.free(lang); }
  }
  String _readText(H result) {
    if(result==f.nullptr) return '';
    final out=calloc<S>();
    try {
      final status=lib.lookupFunction<f.Int32 Function(H,f.Pointer<S>,f.Pointer<S>),int Function(H,f.Pointer<S>,f.Pointer<S>)>('audiocpp_result_text')(result,out,f.nullptr);
      return status==0 && out.value!=f.nullptr ? out.value.toDartString() : '';
    } finally { calloc.free(out); }
  }
  void _consume(H event) {
    if(event==f.nullptr) return;
    try { text+=_readText(lib.lookupFunction<H Function(H),H Function(H)>('audiocpp_event_as_result')(event)); }
    finally { _free('audiocpp_event_free',event); }
  }
  String feed(Float32List pcm) {
    final data=calloc<f.Float>(pcm.length), out=calloc<H>();
    try {
      data.asTypedList(pcm.length).setAll(0,pcm);
      _check(lib.lookupFunction<f.Int32 Function(H,f.Pointer<f.Float>,f.UintPtr,f.Int32,f.Int32,f.Int64,O),int Function(H,f.Pointer<f.Float>,int,int,int,int,O)>('audiocpp_stream_push')(_session,data,pcm.length,16000,1,samples,out));
      samples+=pcm.length;
      _consume(out.value);
      final next=lib.lookupFunction<f.Int32 Function(H,O),int Function(H,O)>('audiocpp_stream_next_event');
      while(true) { out.value=f.nullptr; _check(next(_session,out)); if(out.value==f.nullptr) break; _consume(out.value); }
      return text;
    } finally { calloc.free(data); calloc.free(out); }
  }
  String finish() {
    final out=calloc<H>();
    try {
      _check(lib.lookupFunction<f.Int32 Function(H,O),int Function(H,O)>('audiocpp_stream_finish')(_session,out));
      final finalText=_readText(out.value);
      if(finalText.isNotEmpty) text=finalText;
      return text;
    } finally { _free('audiocpp_result_free',out.value); calloc.free(out); }
  }
  void close() {
    _free('audiocpp_session_free',_session); _session=f.nullptr;
    _free('audiocpp_model_free',_model); _model=f.nullptr;
    _free('audiocpp_registry_free',_registry); _registry=f.nullptr;
  }
}

class LlamaR2T2 implements CaptionEngine {
  final f.DynamicLibrary lib;
  H _handle=f.nullptr;
  f.Pointer<f.Float> _pcmBuffer=f.nullptr;
  int _pcmCapacity=0;
  late final _feedNative=lib.lookupFunction<S Function(H,f.Pointer<f.Float>,f.Int32),S Function(H,f.Pointer<f.Float>,int)>('lc_llama_feed');
  late final _pollNative=lib.lookupFunction<S Function(H),S Function(H)>('lc_llama_poll');
  final int mode;
  bool get asynchronous=>const {1001,1007,1010,1011,1012,1013,1014,1015,1016,1017,1018,1019,1020,1021,1022,1023}.contains(mode);
  LlamaR2T2._(this.lib,this.mode);
  static LlamaR2T2 open(String path, int threads, int gpuLayers) {
    final engine=LlamaR2T2._(f.DynamicLibrary.open('libllama_bridge.so'),gpuLayers);
    final p=path.toNativeUtf8();
    try {
      engine._handle=engine.lib.lookupFunction<H Function(S,f.Int32,f.Int32),H Function(S,int,int)>('lc_llama_open')(p,threads,gpuLayers);
      if(engine._handle==f.nullptr) throw engine._error();
      return engine;
    } finally { calloc.free(p); }
  }
  StateError _error() {
    final p=lib.lookupFunction<S Function(),S Function()>('lc_llama_error')();
    return StateError(p==f.nullptr?'llama.cpp failed':p.toDartString());
  }
  String _read(S p) {
    if(p==f.nullptr) throw _error();
    return p.toDartString();
  }
  @override
  void start() {
    if(lib.lookupFunction<f.Int32 Function(H),int Function(H)>('lc_llama_start')(_handle)!=0) throw _error();
  }
  @override
  String feed(Float32List pcm) {
    if(pcm.isEmpty) return '';
    if(pcm.length>_pcmCapacity){
      final next=calloc<f.Float>(pcm.length);
      if(_pcmBuffer!=f.nullptr)calloc.free(_pcmBuffer);
      _pcmBuffer=next;_pcmCapacity=pcm.length;
    }
    _pcmBuffer.asTypedList(pcm.length).setAll(0,pcm);
    return _read(_feedNative(_handle,_pcmBuffer,pcm.length));
  }
  String poll()=>_read(_pollNative(_handle));
  void cancel(){if(_handle!=f.nullptr)lib.lookupFunction<f.Void Function(H),void Function(H)>('lc_llama_cancel')(_handle);}
  String timing(){
    final t=lib.lookupFunction<f.Double Function(H,f.Int32),double Function(H,int)>('lc_llama_timing');
    return 'Encoder ${t(_handle,0).round()}ms · prefill ${t(_handle,1).round()}ms · generation ${t(_handle,2).round()}ms · overlaps ${t(_handle,3).round()} · graph reuse ${t(_handle,4).round()} · GPU layers ${t(_handle,5).round()} · threads ${t(_handle,6).round()} · speculative accepted ${t(_handle,9).round()}/${t(_handle,8).round()}';
  }
  @override
  String finish()=>_read(lib.lookupFunction<S Function(H),S Function(H)>('lc_llama_finish')(_handle));
  @override
  void close(){
    if(_handle!=f.nullptr) {
      lib.lookupFunction<f.Void Function(H),void Function(H)>('lc_llama_close')(_handle);
      _handle=f.nullptr;
    }
    if(_pcmBuffer!=f.nullptr){calloc.free(_pcmBuffer);_pcmBuffer=f.nullptr;_pcmCapacity=0;}
  }
}
