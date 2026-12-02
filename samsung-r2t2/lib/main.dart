import 'dart:async';
import 'alternative_r2t2.dart';
import 'backend_calibration.dart';
import 'dart:convert';
import 'dart:collection';
import 'dart:ffi' as ffi;
import 'package:ffi/ffi.dart';
import 'dart:io';
import 'dart:isolate';
import 'dart:math' as math;
import 'dart:typed_data';
import 'package:crypto/crypto.dart';

import 'package:crispasr/crispasr.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:path_provider/path_provider.dart';
import 'package:record/record.dart';

const q4Url =
    'https://huggingface.co/cstr/confucius4-r2t2-GGUF/resolve/main/confucius4-r2t2-q4_k.gguf?download=true';
const q4File = 'confucius4-r2t2-q4_k.gguf';
const q4Bytes = 1490915264;
const q4Hash = 'a754788730d7b2a62542de295d37e431e79795d5bea418fa0e4f9618f0f8e3b3';
const q3Url = 'https://github.com/hh786686-ship-it/a/releases/download/samsung-r2t2-a16-v0.24.0/confucius4-r2t2-q3_k.gguf';
const q3File = 'confucius4-r2t2-q3_k.gguf';
const q3Bytes = 1221091264;
const q3Hash = '95f7fb5d4d2d52abbfbb86157a7cbdff0ac58be4c983a3fb40c89fbe0fcf86cb';

// Generated in the release workflow from the exact published encoder.
const onnxUrl = 'https://github.com/hh786686-ship-it/a/releases/download/samsung-r2t2-a16-v0.27.0/confucius-encoder.onnx';
const onnxFile = 'confucius-encoder.onnx';
const onnxBytes = 975387378; // LC_ONNX_BYTES
const onnxHash = '66cbcd4c854d7acdd3eb9dfd49aa118c9748ab15f5ad39fb2e7ab3473ef31262'; // LC_ONNX_HASH

String acceleratorProbe(List<String> paths) {
  if(paths[0]=='cpu-profile'){
    final lib=ffi.DynamicLibrary.open('libllama_bridge.so');
    final probe=lib.lookupFunction<ffi.Pointer<Utf8> Function(),ffi.Pointer<Utf8> Function()>('lc_llama_cpu_probe');
    return probe().toDartString();
  }
  final lib = ffi.DynamicLibrary.open('libcrispasr.so');
  final probe = lib.lookupFunction<ffi.Pointer<Utf8> Function(ffi.Int32), ffi.Pointer<Utf8> Function(int)>('livechinese_nnapi_probe');
  final mode = const {'dense':1,'256':2,'512':3,'1024':4,'2048':5}[paths[0]];
  var text = probe(mode ?? 0).toDartString();
  if (paths[0].isNotEmpty && mode == null) {
    final hybrid = lib.lookupFunction<ffi.Pointer<Utf8> Function(ffi.Pointer<Utf8>, ffi.Pointer<Utf8>), ffi.Pointer<Utf8> Function(ffi.Pointer<Utf8>, ffi.Pointer<Utf8>)>('livechinese_onnx_probe');
    final a = paths[0].toNativeUtf8(), b = paths[1].toNativeUtf8();
    try {
      final raw = hybrid(a,b).toDartString();
      text += '\n\n' + raw.split('PROFILE=').first;
      final match = RegExp(r'PROFILE=([^\n]+)').firstMatch(raw);
      if (match != null) {
        final file = File(match.group(1)!);
        try {
          final events = jsonDecode(file.readAsStringSync()) as List;
          final counts = <String,int>{};
          for (final e in events) {
            if (e is Map && e['cat'] == 'Node' && e['args'] is Map) {
              final provider = e['args']['provider'];
              if (provider is String) counts[provider] = (counts[provider] ?? 0) + 1;
            }
          }
          text += '\nProfile node events: $counts';
          text += counts.keys.any((k)=>k.toLowerCase().contains('nnapi')) ? '\nNNAPI placement observed; specific hardware not proven.' : '\nNo NNAPI node events observed; no accelerator speedup established.';
        } finally { if(file.existsSync()) file.deleteSync(); }
      }
    } finally { calloc.free(a); calloc.free(b); }
  }
  return text;
}

void acceleratorProbeWorker(List<Object> message) {
  final reply = message[0] as SendPort;
  try {
    final paths = (message[1] as List).cast<String>();
    reply.send(['ok', acceleratorProbe(paths)]);
  } catch (e) {
    reply.send(['error', e.toString()]);
  }
}

Future<String> runAcceleratorProbe(List<String> paths) async {
  final port = ReceivePort();
  Isolate? worker;
  try {
    worker = await Isolate.spawn(acceleratorProbeWorker, <Object>[port.sendPort, List<String>.of(paths)], onError: port.sendPort, onExit: port.sendPort);
    final result = await port.first.timeout(const Duration(minutes: 10));
    if (result is List && result.length == 2 && result[0] == 'ok') return result[1] as String;
    throw StateError(result is List ? result.join(': ') : 'Accelerator worker exited without a result');
  } finally {
    worker?.kill(priority: Isolate.immediate);
    port.close();
  }
}

void main() => runApp(const MaterialApp(
  home: LiveCaptions(), debugShowCheckedModeBanner: false,
));

void setNativeEnv(String key, String value) {
  final fn = ffi.DynamicLibrary.open('libc.so').lookupFunction<ffi.Int32 Function(ffi.Pointer<Utf8>, ffi.Pointer<Utf8>, ffi.Int32), int Function(ffi.Pointer<Utf8>, ffi.Pointer<Utf8>, int)>('setenv');
  final k = key.toNativeUtf8(), v = value.toNativeUtf8();
  try { if (fn(k, v, 1) != 0) throw StateError('Cannot set $key'); }
  finally { calloc.free(k); calloc.free(v); }
}

/// Read actual original engine counters on the same isolate as native inference.
class CrispProfile {
  static double Function(int)? _read;
  static List<double>? snapshot(){
    try{
      _read??=ffi.DynamicLibrary.open('libcrispasr.so').lookupFunction<ffi.Double Function(ffi.Int32),double Function(int)>('livechinese_stream_profile');
      return List<double>.generate(31,(i)=>_read!(i));
    }catch(_){return null;}
  }
  static String report(List<double>? before,List<double>? after){
    if(before==null||after==null)return 'Original native profiling unavailable';
    final d=List<double>.generate(31,(i)=>math.max(0.0,after[i]-before[i]));
    if(d[5]==0)return 'No new native model call in this audio chunk';
    return 'Mel ${d[0].round()}ms · encoder ${d[1].round()}ms · prefill ${d[2].round()}ms · generation ${d[3].round()}ms · ${d[4].round()} tokens / ${d[5].round()} calls · KV reused ${d[7].round()} / new ${d[8].round()} · graph setup ${d[9].round()}ms / compute ${d[10].round()}ms · fused greedy ${d[13].round()} · batched Q3 ${d[14].round()} · encoder Q3 ${d[15].round()} · final FFN ${d[16].round()} · native GQA ${d[17].round()} · block reuse ${d[18].round()} · folded Q3 ${d[19].round()} · last query ${d[20].round()} · exact encoder cache ${d[21].round()}/${d[22].round()} frames · GPU encoder ${d[24].round()} / decoder ${d[25].round()} matmuls · Q3 lane ${d[26].round()} · Q8 encoder ${d[27].round()} · natural stop reuse ${d[28].round()} · verified batches ${d[29].round()} / followups ${d[30].round()}';
  }
}

/// Optional public Android performance hint for the actual native caller.
class MobilePerformanceHint {
  ffi.Pointer<ffi.Void> _session=ffi.nullptr;
  int _tid=-1;
  bool _unavailable=false;
  void Function(ffi.Pointer<ffi.Void>)? _close;
  int Function(ffi.Pointer<ffi.Void>,int)? _report;
  void begin(int targetMs){
    if(!Platform.isAndroid||_unavailable)return;
    try{
      final tid=ffi.DynamicLibrary.open('libc.so').lookupFunction<ffi.Int32 Function(),int Function()>('gettid')();
      if(tid==_tid&&_session!=ffi.nullptr)return;
      close();
      final lib=ffi.DynamicLibrary.open('libandroid.so');
      final manager=lib.lookupFunction<ffi.Pointer<ffi.Void> Function(),ffi.Pointer<ffi.Void> Function()>('APerformanceHint_getManager')();
      if(manager==ffi.nullptr){_unavailable=true;return;}
      final create=lib.lookupFunction<ffi.Pointer<ffi.Void> Function(ffi.Pointer<ffi.Void>,ffi.Pointer<ffi.Int32>,ffi.UintPtr,ffi.Int64),ffi.Pointer<ffi.Void> Function(ffi.Pointer<ffi.Void>,ffi.Pointer<ffi.Int32>,int,int)>('APerformanceHint_createSession');
      _close=lib.lookupFunction<ffi.Void Function(ffi.Pointer<ffi.Void>),void Function(ffi.Pointer<ffi.Void>)>('APerformanceHint_closeSession');
      _report=lib.lookupFunction<ffi.Int32 Function(ffi.Pointer<ffi.Void>,ffi.Int64),int Function(ffi.Pointer<ffi.Void>,int)>('APerformanceHint_reportActualWorkDuration');
      final ids=calloc<ffi.Int32>();ids.value=tid;
      try{_session=create(manager,ids,1,targetMs*1000000);_tid=tid;}finally{calloc.free(ids);}
      if(_session==ffi.nullptr)_unavailable=true;
    }catch(_){_unavailable=true;close();}
  }
  void report(int micros){if(_session!=ffi.nullptr&&micros>0){try{_report?.call(_session,micros*1000);}catch(_){}}}
  void close(){if(_session!=ffi.nullptr){try{_close?.call(_session);}catch(_){} _session=ffi.nullptr;}_tid=-1;}
}

/// Original recognizer adapter for measured baseline and safe fallback.
class CrispCaptionEngine implements CaptionEngine,CalibrationCadence {
  final CrispasrSession session;
  StreamingSession? _stream;
  String _text='';
  final counts=List<double>.filled(31,0);
  final _hint=MobilePerformanceHint();
  void _collect(List<double>? before){final after=CrispProfile.snapshot();if(before==null||after==null)return;for(var i=0;i<counts.length;i++)counts[i]+=math.max(0.0,after[i]-before[i]);}
  final int stepMs,lengthMs;
  @override
  int get calibrationStepMs=>stepMs;
  CrispCaptionEngine(this.session,{this.stepMs=800,this.lengthMs=12000});
  @override
  void start(){
    _stream?.close();_text='';
    _stream=session.openStream(stepMs:stepMs,lengthMs:lengthMs,language:'zh');
  }
  @override
  String feed(Float32List pcm){
    final before=CrispProfile.snapshot();
    final watch=Stopwatch()..start();_hint.begin(stepMs);
    final update=_stream!.feed(pcm);
    _hint.report(watch.elapsedMicroseconds);_collect(before);
    if(update!=null)_text=update.text;
    return _text;
  }
  @override
  String finish(){
    final before=CrispProfile.snapshot();
    final watch=Stopwatch()..start();_hint.begin(stepMs);
    final update=_stream!.flush();
    _hint.report(watch.elapsedMicroseconds);_collect(before);
    if(update!=null)_text=update.text;
    _stream!.close();_stream=null;return _text;
  }
  @override
  void close(){_hint.close();_stream?.close();_stream=null;session.close();}
}

CrispCaptionEngine openOriginal(Map message,{int step=800,int window=12000,int? nThreads,bool cache=false,bool greedy=false,bool preload=false,bool parallel=false,int gpuLayers=0,bool encoderGpu=false,bool batched=false,bool wide=false,bool encoderBatch=false,bool prune=false,bool gqa=false,bool coalesce=false,bool adaptive=false,bool tokenCache=false,bool reuseBlock=false,int previewTokens=0,bool warmHeader=false,bool boundedPreview=false,bool folded=false,bool lastQuery=false,bool independentEncoder=false,bool lane=false,bool q8Encoder=false,bool exactFinal=false,bool fusedPrompt=false,bool verifyPrior=false}){
    final path=message['path'] as String,threads=message['threads'] as int? ?? 4;
    setNativeEnv('LIVECHINESE_Q3_BATCH_PREFILL',batched?'1':'0');
    setNativeEnv('LIVECHINESE_Q3_REUSE_BLOCK',reuseBlock?'1':'0');
    setNativeEnv('LIVECHINESE_REVISE_PREFIX','1');
    setNativeEnv('LIVECHINESE_PREVIEW_TOKENS',previewTokens.toString());
    setNativeEnv('LIVECHINESE_BOUNDED_PREVIEW',boundedPreview?'1':'0');
    setNativeEnv('LIVECHINESE_Q3_FOLD_SCALE',folded?'1':'0');
    setNativeEnv('LIVECHINESE_Q3_LANE',lane?'1':'0');
    setNativeEnv('LIVECHINESE_Q8_ENCODER','0');
    setNativeEnv('LIVECHINESE_EXACT_FINAL',exactFinal?'1':'0');
    setNativeEnv('LIVECHINESE_FUSED_PROMPT',fusedPrompt?'1':'0');
    setNativeEnv('LIVECHINESE_VERIFY_PRIOR',verifyPrior?'1':'0');
    setNativeEnv('LIVECHINESE_LAST_QUERY',lastQuery?'1':'0');
    setNativeEnv('LIVECHINESE_ENCODER_INDEPENDENT',independentEncoder?'1':'0');
    setNativeEnv('LIVECHINESE_LAST_FFN',prune?'1':'0');
    setNativeEnv('LIVECHINESE_NATIVE_GQA',gqa?'1':'0');
    setNativeEnv('LIVECHINESE_COALESCE_BACKLOG',coalesce?'1':'0');
    setNativeEnv('LIVECHINESE_ADAPTIVE_CADENCE',adaptive?'1':'0');
    setNativeEnv('LIVECHINESE_Q3_PREFILL_TILE8',wide?'1':'0');
    setNativeEnv('LIVECHINESE_Q3_ENCODER_BATCH',encoderBatch?'1':'0');
    setNativeEnv('LIVECHINESE_GPU_PREFIX',(gpuLayers>0||encoderGpu)?'1':'0');
    setNativeEnv('CRISP_AUDIO_WINDOWED_ATTN','1');
    setNativeEnv('LIVECHINESE_ACOUSTIC_CACHE','1');
    setNativeEnv('LIVECHINESE_PARALLEL_PREFILL',parallel?'1':'0');
    setNativeEnv('LIVECHINESE_CRISP_GREEDY',greedy?'1':'0');
    setNativeEnv('LIVECHINESE_CRISP_TOKEN_CACHE',(cache||tokenCache)?'1':'0');
    setNativeEnv('CRISPASR_GGUF_MMAP','1');
    setNativeEnv('CRISPASR_GGUF_PRELOAD',preload?'1':'0');
    setNativeEnv('LIVECHINESE_INCREMENTAL_MEL',cache?'1':'0');
    setNativeEnv('LIVECHINESE_SIMD_MEL',cache?'1':'0');
    setNativeEnv('LIVECHINESE_ACOUSTIC_GRAPH_CACHE',cache?'1':'0');
    setNativeEnv('LIVECHINESE_INCREMENTAL_CONV',cache?'1':'0');
    setNativeEnv('LIVECHINESE_ONNX_ENCODER','');
    setNativeEnv('LIVECHINESE_ENCODER_GPU',encoderGpu?'1':'0');
    if(gpuLayers>0||encoderGpu)setGpuBackend('vulkan');
    setNativeEnv('LIVECHINESE_OUTPUT_GPU','0');
    setNativeEnv('CRISPASR_KV_QUANT',message['compact']==true?'q8_0':'f16');
    setNativeEnv('CRISPASR_KV_ON_CPU','0');
    final model=CrispasrSession.openWithParams(path,backend:'qwen3',useGpu:gpuLayers>0||(encoderGpu&&!independentEncoder),nThreads:nThreads??threads,nGpuLayers:gpuLayers,flashAttn:message['flash']==true,verbosity:1);
    model.setMaxNewTokens(32);
    if(warmHeader){
      setNativeEnv('LIVECHINESE_WARM_HEADER','1');
      try {
        final warm=model.openStream(stepMs:step,lengthMs:window,language:'zh');
        warm.close();
      } finally {setNativeEnv('LIVECHINESE_WARM_HEADER','0');}
    }
    return CrispCaptionEngine(model,stepMs:step,lengthMs:window);
  }

/// One implementation shared by device calibration and live recognition.
/// Same PCM gain, segmentation, stream flush, and final text in both paths.
class LiveCrispDriver implements CaptionEngine,CalibrationCadence {
  final CrispCaptionEngine raw;
  final int segmentMs;
  LiveCrispDriver(this.raw,{this.segmentMs=8000});
  int samples=0;
  double gain=1,noiseFloor=0.0000001;
  String committed='',current='';
  List<double> get counts=>raw.counts;
  @override int get calibrationStepMs=>raw.stepMs;
  @override void start(){raw.start();samples=0;gain=1;noiseFloor=0.0000001;committed='';current='';}
  @override String feed(Float32List pcm){
    if(pcm.isEmpty)return committed+current;
    double energy=0,peak=0;
    for(final v in pcm){energy+=v*v;peak=math.max(peak,v.abs());}
    final mean=energy/pcm.length;
    final speech=mean>=math.max(0.000004,noiseFloor*4)||(peak>=0.025&&mean>=0.000001);
    if(!speech)noiseFloor=noiseFloor*0.9+mean*0.1;
    if(samples==0&&!speech)return committed;
    if(samples==0)gain=math.min(8.0,math.min(0.06/math.sqrt(math.max(mean,1e-10)),0.95/math.max(peak,0.000001)));
    // Do not mutate calibration fixture memory (or caller-owned PCM).
    final input=gain>1?Float32List.fromList(pcm):pcm;
    if(gain>1)for(var i=0;i<input.length;i++)input[i]=(input[i]*gain).clamp(-1.0,1.0).toDouble();
    current=raw.feed(input);samples+=input.length;
    if(samples>=segmentMs*16||(!speech&&samples>=16000)){
      committed+=raw.finish();raw.start();samples=0;current='';
    }
    return committed+current;
  }
  @override String finish(){
    if(samples>0){committed+=raw.finish();samples=0;current='';}
    return committed;
  }
  @override void close()=>raw.close();
}
LiveCrispDriver openOriginalConfig(Map message,Map config){
  final opts=Map.of(message);
  if(config['kv']=='f16')opts['compact']=false;
  if(config['kv']=='q8')opts['compact']=true;
  final raw=openOriginal(opts,
    step:config['step'] as int? ?? 800,window:config['window'] as int? ?? 12000,
    nThreads:config['threads'] as int?,cache:config['cache']==true,greedy:config['greedy']==true,
    batched:config['batched']==true,wide:config['wide']==true,encoderBatch:config['encoderBatch']==true,parallel:config['parallel']==true,
    preload:config['preload']==true,gpuLayers:config['layers'] as int? ?? 0,encoderGpu:config['encoderGpu']==true,
    prune:config['prune']==true,gqa:config['gqa']==true,coalesce:config['coalesce']==true,adaptive:config['adaptive']==true,tokenCache:config['tokenCache']==true,reuseBlock:config['reuseBlock']==true,previewTokens:config['previewTokens'] as int? ?? 0,warmHeader:config['warmHeader']==true,boundedPreview:config['boundedPreview']==true,folded:config['folded']==true,lastQuery:config['lastQuery']==true,independentEncoder:config['independentEncoder']==true,lane:config['lane']==true,q8Encoder:false,exactFinal:config['exactFinal']==true,fusedPrompt:config['fusedPrompt']==true,verifyPrior:config['verifyPrior']==true);
  return LiveCrispDriver(raw,segmentMs:config['segment'] as int? ?? 8000);
}

List<CalibrationSample> calibrationFixtures(Map message){
  final raw=(message['calibration'] as List).cast<Uint8List>();
  final refs=(message['calibrationReferences'] as List).cast<String>();
  if(raw.isEmpty||raw.length!=refs.length)throw StateError('Invalid calibration fixtures');
  final fixtures=List.generate(raw.length,(i){
    final b=ByteData.sublistView(raw[i]);final pcm=Float32List(b.lengthInBytes~/2);
    for(var j=0;j<pcm.length;j++)pcm[j]=b.getInt16(j*2,Endian.little)/32768.0;
    return CalibrationSample(pcm,refs[i]);
  });
  // Sustained recorded stream through multiple native segment resets.
  if(fixtures.length>=2){
    final sequence=[...fixtures,...fixtures];
    const gap=3200;
    final length=sequence.fold<int>(0,(n,f)=>n+f.pcm.length+gap)-gap;
    final joined=Float32List(length);
    var pos=0;
    for(final f in sequence){joined.setRange(pos,pos+f.pcm.length,f.pcm);pos+=f.pcm.length+gap;}
    fixtures.add(CalibrationSample(joined,sequence.map((f)=>f.expected).join()));
  }
  return fixtures;
}

@pragma('vm:entry-point')
Future<void> calibrationEntrypoint() async {
  WidgetsFlutterBinding.ensureInitialized();
  const channel=MethodChannel('livechinese/calibration');
  try {
    final request=jsonDecode((await channel.invokeMethod<String>('request'))!) as Map;
    if(request['probe']=='crash'){
      ffi.DynamicLibrary.open('libc.so').lookupFunction<ffi.Void Function(),void Function()>('abort')();
      return;
    }
    if(request['probe']=='hang'){
      await Future<void>.delayed(const Duration(minutes:5));return;
    }
    if(request['probe']=='ok'){await channel.invokeMethod('complete',jsonEncode({'probe':'ok'}));return;}
    final manifest=jsonDecode(await rootBundle.loadString('assets/r2t2_metadata/calibration.json')) as List;
    request['calibration']=<Uint8List>[];
    request['calibrationReferences']=<String>[];
    for(final item in manifest.cast<Map>()){
      final data=await rootBundle.load('assets/r2t2_metadata/${item['file']}');
      (request['calibration'] as List).add(data.buffer.asUint8List(data.offsetInBytes,data.lengthInBytes));
      (request['calibrationReferences'] as List).add(item['expected'] as String);
    }
    final fixtures=calibrationFixtures(request);
    final engine=openOriginalConfig(request,request['config'] as Map);
    try{
      final config=request['config'] as Map;
      final measured=await calibrate(engine,fixtures,liveReplay:true,maxBatchSamples:(config['coalesce']==true||config['adaptive']==true)?64000:32000);
      final counts=engine.counts;
      await channel.invokeMethod('complete',jsonEncode({'transcripts':measured.transcripts,'first':measured.firstCaptionMs,'final':measured.finalDelayMs,'compute':measured.computeMs,'backlog':measured.peakBacklogMs,'timings':measured.timings.map((t)=>t.toWire()).toList(),'counts':counts}));
    }finally{engine.close();}
  }catch(e){await channel.invokeMethod('complete',jsonEncode({'error':e.toString()}));}
}

// Run each candidate in a fresh Android process before loading the chosen
// configuration in the recognition worker. A failed driver cannot kill UI.
Future<Map<String,dynamic>> selectIsolatedConfig(Map<String,dynamic> message,void Function(String) progress) async {
  const channel=MethodChannel('livechinese/overlay');
  final fixtures=calibrationFixtures(message);
  final threads=message['threads'] as int? ?? 4;
  final exhaustive=message['alternative']=='auto-exhaustive';
  final path=message['path'] as String;
  final stat=await File(path).stat();
  final key=jsonEncode([q3Hash,stat.size,stat.modified.millisecondsSinceEpoch,Platform.operatingSystemVersion,threads,message['compact'],message['flash'],message['calibrationReferences'],for(final b in (message['calibration'] as List).cast<Uint8List>())sha256.convert(b).toString()]);
  final file=File('$path.calibration-v63-${exhaustive?"exhaustive":"quick"}.json');
  final journal=File('$path.calibration-v63-trial.json');
  final blocked=<String>{};
  try{final prev=jsonDecode(await journal.readAsString()) as Map;if(prev['key']==key)blocked.addAll((prev['blocked'] as List).cast<String>());}catch(_){}
  final candidates=<Map<String,dynamic>>[
    {'name':'CPU baseline'},
    {'name':'Fast preview 320 ms / 8 tokens','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'cache':true,'adaptive':true,'step':320,'previewTokens':8},
    {'name':'Warm header adaptive','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'tokenCache':true,'adaptive':true,'warmHeader':true},
    {'name':'Adaptive packed fused cached','kv':'f16','gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'cache':true,'adaptive':true},
    {'name':'Bounded preview 320 ms','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'cache':true,'adaptive':true,'step':320,'previewTokens':8,'boundedPreview':true},
    {'name':'Q3 lane prefill','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'cache':true,'adaptive':true,'step':320,'previewTokens':8,'boundedPreview':true,'lane':true},
    {'name':'Lane + exact final','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'cache':true,'adaptive':true,'step':320,'previewTokens':8,'boundedPreview':true,'lane':true,'exactFinal':true},
    {'name':'Lane + exact final + verified prior','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'cache':true,'adaptive':true,'step':320,'previewTokens':8,'boundedPreview':true,'lane':true,'exactFinal':true,'verifyPrior':true},
    {'name':'Lane 160 ms + verified prior + warm','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'cache':true,'adaptive':true,'step':160,'previewTokens':4,'boundedPreview':true,'lane':true,'exactFinal':true,'warmHeader':true,'verifyPrior':true},
    {'name':'Bounded preview 320 ms short segment','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'cache':true,'adaptive':true,'step':320,'previewTokens':8,'boundedPreview':true,'segment':4000},
    {'name':'Lane 160 ms + exact final + warm','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'cache':true,'adaptive':true,'step':160,'previewTokens':4,'boundedPreview':true,'lane':true,'exactFinal':true,'warmHeader':true},
    if(exhaustive) ...[
    if(message['compact']==true) {'name':'CPU F16 KV','kv':'f16'} else {'name':'CPU Q8 KV','kv':'q8'},
    {'name':'Packed Q3 alone','kv':'f16','batched':true},
    {'name':'Exact audio caching','cache':true},
    {'name':'Revisable packed + fused + cached','kv':'f16','batched':true,'wide':true,'greedy':true,'cache':true},
    {'name':'Revisable packed 1600 ms','kv':'f16','batched':true,'wide':true,'greedy':true,'cache':true,'step':1600},
    {'name':'CPU F16 native GQA/pruned FFN','kv':'f16','gqa':true,'prune':true},
    {'name':'Packed Q3 + native GQA','kv':'f16','gqa':true,'prune':true,'batched':true,'wide':true},
    // Same CPU flags as the repeatedly fastest recorded C ABI candidate.
    {'name':'Measured packed + coalesced','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'tokenCache':true,'coalesce':true},
    {'name':'Measured packed + coalesced + block reuse','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'tokenCache':true,'coalesce':true,'reuseBlock':true},
    {'name':'Packed Q3 + backlog combining','kv':'f16','gqa':true,'prune':true,'batched':true,'wide':true,'coalesce':true,'segment':6000},
    {'name':'Measured adaptive F16','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'tokenCache':true,'adaptive':true},
    for(final step in [320,480,640]) for(final tokens in [4,8])
      {'name':'Fast preview $step ms / $tokens tokens','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'cache':true,'adaptive':true,'step':step,'previewTokens':tokens},
    for(final step in [160,320,480]) 
      {'name':'Warm header preview $step ms','kv':'f16','threads':4,'gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'tokenCache':true,'adaptive':true,'step':step,'previewTokens':4,'warmHeader':true},
    {'name':'Adaptive cadence only','adaptive':true},
    {'name':'All measured CPU optimizations','kv':'f16','gqa':true,'prune':true,'batched':true,'wide':true,'greedy':true,'cache':true},
    for(final n in [2,6,8]) if(n<=Platform.numberOfProcessors&&n!=threads)
      {'name':'Adaptive packed $n threads','kv':'f16','batched':true,'wide':true,'greedy':true,'cache':true,'adaptive':true,'threads':n},
    {'name':'Vulkan encoder only','encoderGpu':true},
    ],
    if(exhaustive) ...[
      {'name':'Independent GPU encoder','encoderGpu':true,'independentEncoder':true,'adaptive':true},
      {'name':'Batched Q3 prefill','batched':true,'greedy':true,'cache':true},
      {'name':'Batched Q3 tile 8','batched':true,'greedy':true,'cache':true,'wide':true},
      {'name':'Batched decoder and encoder','batched':true,'greedy':true,'cache':true,'wide':true,'encoderBatch':true},
      {'name':'Batched Q3 only','batched':true},
      {'name':'Fused and cached','greedy':true,'cache':true},
      {'name':'Pruned FFN only','prune':true},
      {'name':'Native GQA only','gqa':true},
      {'name':'Exact audio caches','cache':true},
      {'name':'Fused greedy','greedy':true},
      {'name':'Backlog combining only','coalesce':true},
      for(final n in [1,2,4,8,16,999]) {'name':'Vulkan decoder $n','layers':n},
      for(final n in [2,4,8,16,999]) {'name':'Vulkan both $n','layers':n,'encoderGpu':true},
      for(final n in [2,3,4,6,8]) if(n<=Platform.numberOfProcessors)
        {'name':'Packed Q3 $n threads','kv':'f16','gqa':true,'prune':true,'batched':true,'threads':n},
      for(final step in [320,400,600,1000]) for(final win in [4000,6000,8000,12000])
        {'name':'Packed Q3 $step/$win','kv':'f16','gqa':true,'prune':true,'batched':true,'step':step,'segment':win},
      {'name':'Batched Q3 parallel','batched':true,'greedy':true,'cache':true,'parallel':true},
    ],
  ];
  try {
    final saved=jsonDecode(await file.readAsString()) as Map;
    final age=DateTime.now().millisecondsSinceEpoch-(saved['time'] as int);
    if(saved['key']==key&&age>=0&&age<Duration(days:7).inMilliseconds){
      final config=Map<String,dynamic>.from(saved['config'] as Map);
      if(candidates.any((c)=>jsonEncode(c)==jsonEncode(config))&&!blocked.contains(config['name']))return config;
    }
  }catch(_){}
  final wire=Map<String,dynamic>.from(message);
  wire.remove('calibration');wire.remove('calibrationReferences');
  CalibrationResult? baseline,best;
  Map<String,dynamic> winner=candidates.first;
  final report=<Map<String,dynamic>>[];
  final reportFile=File('$path.calibration-v63-report.json');
  for(var i=0;i<candidates.length;i++){
    final config=candidates[i],name=config['name'] as String;
    if(blocked.contains(name)&&i!=0){report.add({'name':name,'status':'previous crash/timeout'});continue;}
    if(config['encoderGpu']==true||config['layers']!=null){
      final thermal=await channel.invokeMethod<int>('thermalStatus')??-1;
      if(thermal>=3){report.add({'name':name,'status':'deferred: severe thermal state'});continue;}
    }
    progress('Trial ${i+1}/${candidates.length}: $name');
    // Persist in-flight candidate so a whole-app kill or reboot does not
    // automatically retry the same unsafe driver configuration.
    blocked.add(name);
    await journal.writeAsString(jsonEncode({'key':key,'blocked':blocked.toList()}),flush:true);
    try{
      final response=await channel.invokeMethod<String>('calibrationTrial',jsonEncode({...wire,'config':config}));
      final data=jsonDecode(response!) as Map;
      if(data['error']!=null)throw StateError(data['error'] as String);
      final measured=CalibrationResult((data['transcripts'] as List).cast<String>(),data['first'] as int,data['final'] as int,computeMs:data['compute'] as int,peakBacklogMs:data['backlog'] as int,timings:(data['timings'] as List).map((v)=>CalibrationTiming.fromWire(v as List)).toList());
      if(measured.timings.length!=fixtures.length||measured.transcripts.length!=fixtures.length)throw StateError('Incomplete per-fixture measurements');
      final counts=(data['counts'] as List).cast<num>();
      blocked.remove(name);
      if(i==0){baseline=measured;best=measured;}
      final valid=baseline!=null&&passesAccuracy(fixtures,baseline.transcripts,measured.transcripts);
      final active=(config['batched']!=true||counts[14]>0)&&(config['greedy']!=true||counts[13]>0)&&(config['encoderBatch']!=true||counts[15]>0)&&(config['prune']!=true||counts[16]>0)&&(config['gqa']!=true||counts[17]>0)&&(config['reuseBlock']!=true||(counts.length>18&&counts[18]>0))&&(config['folded']!=true||counts[19]>0)&&(config['lastQuery']!=true||counts[20]>0)&&(config['lane']!=true||counts[26]>0)&&(config['q8Encoder']!=true||counts[27]>0)&&(config['verifyPrior']!=true||counts[30]>0)&&(config['encoderGpu']!=true||counts[24]>0)&&((config['layers'] as int? ?? 0)==0||counts[25]>0);
      final faster=best!=null&&baseline!=null&&measured.reactionScore<best.reactionScore&&measured.improvesReactionOn(baseline);
      if(i!=0&&valid&&active&&faster){winner=config;best=measured;}
      report.add({'name':name,'accuracy':valid,'active':active,'first':measured.firstCaptionMs,'final':measured.finalDelayMs,'nativeProfile':counts,'batched':counts[14],'greedy':counts[13],'encoderQ3':counts[15],'prune':counts[16],'gqa':counts[17],'blockReuse':counts.length>18?counts[18]:0,'compute':measured.computeMs,'backlog':measured.peakBacklogMs,'timings':measured.timings.map((t)=>t.toWire()).toList(),'accepted':i==0?valid:valid&&active&&faster,'cer':List.generate(fixtures.length,(i)=>chineseErrors(fixtures[i].expected,measured.transcripts[i])/math.max(1,chineseCharacters(fixtures[i].expected).length))});
      progress('$name: accuracy ${valid?"pass":"fail"}, activation ${active?"pass":"fail"}, first ${measured.firstCaptionMs}ms, final ${measured.finalDelayMs}ms');
    }catch(e){
      report.add({'name':name,'status':'crash/timeout/error','detail':e.toString()});
      progress('$name failed; isolated process skipped');
      if(i==0)break;
    }finally{
      await journal.writeAsString(jsonEncode({'key':key,'blocked':blocked.toList()}),flush:true);
      await reportFile.writeAsString(jsonEncode({'winnerSoFar':winner,'trials':report}),flush:true);
    }
  }
  await reportFile.writeAsString(jsonEncode({'winner':winner,'allTrialsReported':report.length==candidates.length,'selectionPolicy':'first caption weighted 4x; per-clip accuracy unchanged; bounded backlog and call tradeoffs','trials':report}),flush:true);
  if(baseline==null)throw StateError('CPU baseline failed; no validated configuration. See calibration report.');
  final winnerValid=passesAccuracy(fixtures,baseline.transcripts,best!.transcripts);
  progress(!winnerValid?'No accuracy-validated configuration; CPU baseline is unverified':winner==candidates.first?'No faster accuracy-validated candidate selected; using measured CPU baseline':'Selected ${winner['name']} after accuracy, activation and latency checks');
  if(winnerValid&&report.length==candidates.length&&!report.any((r)=>r['status']=='deferred: severe thermal state'))await file.writeAsString(jsonEncode({'key':key,'config':winner,'time':DateTime.now().millisecondsSinceEpoch}),flush:true);
  return winner;
}

// The service's root isolate handles platform messages while a second
// isolate owns synchronous native inference. Both are outside the UI process.
@pragma('vm:entry-point')
Future<void> liveRecognitionEntrypoint() async {
  WidgetsFlutterBinding.ensureInitialized();
  const channel=MethodChannel('livechinese/recognition');
  final request=jsonDecode((await channel.invokeMethod<String>('request'))!) as Map;
  if(request['probe']=='live'){
    channel.setMethodCallHandler((call) async {
      if(call.method!='command')return;
      final cmd=jsonDecode(call.arguments as String) as Map;
      if(cmd['op']=='probeCrash'){ffi.DynamicLibrary.open('libc.so').lookupFunction<ffi.Void Function(),void Function()>('abort')();}
      if(cmd['op']=='probeEcho')await channel.invokeMethod('event',jsonEncode({'type':'processed','bytes':cmd['bytes']}));
      // probeHang deliberately gives no acknowledgement.
    });
    await channel.invokeMethod('event',jsonEncode({'type':'ready'}));return;
  }
  final updates=ReceivePort();
  SendPort? worker;
  channel.setMethodCallHandler((call) async {
    if(call.method=='command'){
      final command=jsonDecode(call.arguments as String);
      if(command is Map&&command['op']=='audio')command['pcm']=base64Decode(command['pcm'] as String);
      worker?.send(command);
    }
  });
  await Isolate.spawn(recognitionWorker,updates.sendPort,onError:updates.sendPort,onExit:updates.sendPort);
  await for(final event in updates){
    if(event is SendPort){worker=event;worker!.send(request);}
    else if(event is Map){await channel.invokeMethod('event',jsonEncode(event));}
    else {await channel.invokeMethod('event',jsonEncode({'type':'workerExit'}));break;}
  }
  updates.close();
}

/// Recognition runs outside the UI isolate to keep the microphone and screen responsive.
void recognitionWorker(SendPort parent) async {
  final inbox = ReceivePort();
  parent.send(inbox.sendPort);
  CrispasrSession? session;
  CaptionEngine? alternative;
  int activeRun = -1;
  Map? liveConfig;
  var callsWithoutActivation=0;
  StreamingSession? nativeStream;
  int streamSamples = 0;
  String streamText = '';
  String committedText = '';
  bool nativeEnabled = true;
  double streamGain = 1.0;
  double noiseFloor = 0.0000001;

  void closeStream() {
    nativeStream?.close(); nativeStream = null;
    if(alternative is LlamaR2T2) (alternative as LlamaR2T2).cancel();
    streamSamples = 0; streamText = ''; committedText = ''; streamGain = 1.0;
    activeRun = -1;
  }

  // The pipeline can finish a caption between microphone chunks. Publish
  // completed native snapshots independently of the next audio arrival.
  final captionPoll=Timer.periodic(const Duration(milliseconds: 100), (_) {
    final engine=alternative;
    if(activeRun<0||streamSamples==0||engine is! LlamaR2T2)return;
    try {
      final next=engine.poll();
      if(next!=streamText){
        streamText=next;
        parent.send({'type':'cumulativeCaption','run':activeRun,'text':committedText+streamText});
      }
    } catch (_) {
      // The next normal feed reports any native error through the worker.
    }
  });
  await for (final message in inbox) {
    if (message is Map && message['op'] == 'load') {
      closeStream();
      try {
        session?.close(); session=null;
        alternative?.close(); alternative=null;
        final alt=message['alternative'] as String? ?? '';
        if(alt=='auto-validated'||alt=='auto-exhaustive'){
          final config=message['validatedConfig'] as Map;
          liveConfig=config;callsWithoutActivation=0;
          final chosen=openOriginalConfig(message,config);
          alternative=chosen;
          parent.send({'type':'ready','kind':1,'nnapi':false,'backend':'CrispASR ${config['name']} · isolated calibration','fastCadence':false,'stepMs':chosen.calibrationStepMs,'maxBatchBytes':(config['coalesce']==true||config['adaptive']==true)?128000:64000});
          continue;
        }
        if (alt.isNotEmpty) {
          alternative=alt.startsWith('llama-')
              ? LlamaR2T2.open(message['path'] as String,message['threads'] as int? ?? 4, const {'llama-vulkan':4,'llama-parallel':1000,'llama-pipeline':1001,'llama-sdot':1002,'llama-auto':1003,'llama-sampler':1004,'llama-fused':1005,'llama-mel':1006,'llama-combined':1007,'llama-packed':1008,'llama-q3-vulkan':1009,'llama-fused-stream':1010,'llama-repacked-stream':1011,'llama-fused-repacked':1012,'llama-vulkan-stream':1013,'llama-sdot-stream':1014,'llama-speculative-stream':1015,'llama-resident-stream':1016,'llama-projection-auto':1017,'llama-full-gpu':1018,'llama-fixed-cpu':1019,'llama-fixed-gpu':1020,'llama-native-ops':1021,'llama-verified-prefix':1022,'llama-nnapi-direct':1023,'llama-onnx':-1,'llama-mnn':-2,'llama-tvm':-3}[alt] ?? 0)
              : AlternativeR2T2.open(message['alternativePath'] as String,alt,message['threads'] as int? ?? 4);
          parent.send({'type':'ready','kind':1,'nnapi':false,'fastCadence':alternative is LlamaR2T2&&(alternative as LlamaR2T2).asynchronous});
          continue;
        }
        final layers = message['layers'] as int? ?? 0;
        setNativeEnv('LIVECHINESE_Q3_BATCH_PREFILL','0');
        setNativeEnv('LIVECHINESE_Q3_REUSE_BLOCK','0');
        setNativeEnv('LIVECHINESE_REVISE_PREFIX','1');
        setNativeEnv('LIVECHINESE_PREVIEW_TOKENS','0');
        setNativeEnv('LIVECHINESE_BOUNDED_PREVIEW','0');
        setNativeEnv('LIVECHINESE_Q3_FOLD_SCALE','0');
        setNativeEnv('LIVECHINESE_Q3_LANE','0');
        setNativeEnv('LIVECHINESE_Q8_ENCODER','0');
        setNativeEnv('LIVECHINESE_EXACT_FINAL','0');
        setNativeEnv('LIVECHINESE_FUSED_PROMPT','0');
        setNativeEnv('LIVECHINESE_VERIFY_PRIOR','0');
        setNativeEnv('LIVECHINESE_LAST_QUERY','0');
        setNativeEnv('LIVECHINESE_ENCODER_INDEPENDENT','0');
        setNativeEnv('LIVECHINESE_LAST_FFN','0');
        setNativeEnv('LIVECHINESE_NATIVE_GQA','0');
        setNativeEnv('LIVECHINESE_COALESCE_BACKLOG','0');
        setNativeEnv('LIVECHINESE_ADAPTIVE_CADENCE','0');
        setNativeEnv('LIVECHINESE_Q3_ENCODER_BATCH','0');
        setNativeEnv('LIVECHINESE_GPU_PREFIX','0');
        setNativeEnv('LIVECHINESE_CRISP_GREEDY','0');
        setNativeEnv('LIVECHINESE_CRISP_TOKEN_CACHE','0');
        setNativeEnv('CRISPASR_GGUF_PRELOAD','0');
        nativeEnabled = layers == 0 && (message['onnxPath'] as String? ?? '').isEmpty;
        setNativeEnv('LIVECHINESE_ACOUSTIC_CACHE', nativeEnabled ? '1' : '0');
        setNativeEnv('LIVECHINESE_PARALLEL_PREFILL', '0');
        if (layers > 0) setGpuBackend('vulkan');
        // Native cache environment is configured before the session opens.
        // Windowed encoder passed the Q3 Mandarin accuracy benchmark.
        setNativeEnv('CRISP_AUDIO_WINDOWED_ATTN', '1');
        setNativeEnv('CRISPASR_KV_QUANT', message['compact'] == true ? 'q8_0' : 'f16');
        setNativeEnv('CRISPASR_KV_ON_CPU', message['cpuCache'] == true ? '1' : '0');
        setNativeEnv('LIVECHINESE_ENCODER_GPU', message['encoderGpu'] == true ? '1' : '0');
        setNativeEnv('LIVECHINESE_OUTPUT_GPU', message['outputGpu'] == true ? '1' : '0');
        session = CrispasrSession.openWithParams(
          message['path'] as String,
          backend: 'qwen3', useGpu: layers > 0, nThreads: message['threads'] as int? ?? 4, nGpuLayers: layers, flashAttn: message['flash'] == true, verbosity: 1,
        );
        final onnxPath = message['onnxPath'] as String? ?? '';
        setNativeEnv('LIVECHINESE_ONNX_ENCODER', onnxPath);
        setNativeEnv('LIVECHINESE_ONNX_NNAPI', message['nnapi'] == true ? '1' : '0');
        var nnapiEnabled = false;
        if (onnxPath.isNotEmpty) {
          final prepare = ffi.DynamicLibrary.open('libcrispasr.so').lookupFunction<ffi.Int32 Function(ffi.Pointer<Utf8>, ffi.Int32), int Function(ffi.Pointer<Utf8>, int)>('livechinese_onnx_prepare');
          final p = onnxPath.toNativeUtf8();
          try { if (prepare(p, message['threads'] as int? ?? 4) != 1) throw StateError('ONNX encoder could not be loaded'); }
          finally { calloc.free(p); }
          final enabled = ffi.DynamicLibrary.open('libcrispasr.so').lookupFunction<ffi.Int32 Function(), int Function()>('livechinese_onnx_nnapi_enabled');
          nnapiEnabled = enabled() == 1;
        }
        session!.setMaxNewTokens(32);
        parent.send({'type': 'ready', 'kind': 0, 'nnapi': nnapiEnabled});
      } catch (e) {
        try { session?.close(); } catch (_) {}
        session = null;
        parent.send({'type': 'error', 'message': '$e'});
      }
    } else if (message is Map && message['op'] == 'start') {
      final run = message['run'] as int;
      try {
        if (session == null && alternative == null) throw StateError('Load the model first.');
        closeStream();
        activeRun = run;
        noiseFloor = 0.0000001;
        if (alternative != null) { alternative!.start(); }
        else if (nativeEnabled) nativeStream = session!.openStream(stepMs: 800, lengthMs: 12000, language: 'zh');
        parent.send({'type': 'started', 'run': run});
      } catch (e) {
        closeStream();
        parent.send({'type': 'error', 'run': run, 'message': '$e'});
      }
    } else if (message is Map && message['op'] == 'audio') {
      final run = message['run'] as int;
      if (run != activeRun || (session == null && alternative == null)) continue;
      try {
        final payload=message['pcm'];
        final data=payload is TransferableTypedData?payload.materialize().asUint8List():payload as Uint8List;
        final n = data.length ~/ 2;
        if (n == 0) continue;
        final pcm = Float32List(n);
        final bytes = ByteData.sublistView(data);
        for (var i = 0; i < n; ++i) {
          pcm[i] = bytes.getInt16(i * 2, Endian.little) / 32768.0;
        }
        final watch = Stopwatch()..start();
        double energy = 0;
        for (final sample in pcm) { energy += sample * sample; }
        final mean = energy / n;
        double peak = 0;
        for (final sample in pcm) { peak = math.max(peak, sample.abs()); }
        final speech = mean >= math.max(0.000004, noiseFloor * 4) || (peak >= 0.025 && mean >= 0.000001);
        if (!speech) noiseFloor = noiseFloor * 0.9 + mean * 0.1;
        final beforeProfile=(alternative is LiveCrispDriver||nativeStream!=null)?CrispProfile.snapshot():null;
        if(alternative is LiveCrispDriver){
          final driver=alternative as LiveCrispDriver;
          parent.send({'type':'phase','run':run,'phase':'Original live inference'});
          streamText=driver.feed(pcm);streamSamples+=n;
          final after=CrispProfile.snapshot();
          var detail=CrispProfile.report(beforeProfile,after);
          if(liveConfig?['batched']==true&&beforeProfile!=null&&after!=null&&after[5]>beforeProfile[5]){
            if(after[14]>beforeProfile[14])callsWithoutActivation=0;else callsWithoutActivation++;
            if(callsWithoutActivation>=3)detail+=' · WARNING packed Q3 not executing';
          }
          parent.send({'type':'timing','run':run,'text':detail});
          parent.send({'type':'cumulativeCaption','run':run,'text':streamText,'revisable':true});
        } else if (alternative != null) {
          if (streamSamples == 0 && !speech) {
            parent.send({'type':'processed','run':run,'bytes':data.length,'ms':watch.elapsedMilliseconds,'speech':false});
            continue;
          }
          if (streamSamples == 0) streamGain = math.min(8.0, math.min(0.06 / math.sqrt(math.max(mean, 1e-10)), 0.95 / math.max(peak, 0.000001)));
          if (streamGain > 1.0) for (var i=0;i<n;i++) { pcm[i] = (pcm[i]*streamGain).clamp(-1.0,1.0).toDouble(); }
          parent.send({'type':'phase','run':run,'phase':'Native inference'});
          streamText=alternative!.feed(pcm); streamSamples+=n;
          if(alternative is LlamaR2T2) parent.send({'type':'timing','run':run,'text':(alternative as LlamaR2T2).timing()});
          if (streamSamples >= 128000 || (!speech && streamSamples >= 16000)) {
            committedText+=alternative!.finish(); alternative!.start(); streamSamples=0; streamText='';
          }
          if(alternative is CrispCaptionEngine){
            final after=CrispProfile.snapshot();
            var detail=CrispProfile.report(beforeProfile,after);
            if(liveConfig?['batched']==true&&beforeProfile!=null&&after!=null&&after[5]>beforeProfile[5]){
              if(after[14]>beforeProfile[14])callsWithoutActivation=0;else callsWithoutActivation++;
              if(callsWithoutActivation>=3)detail+=' · WARNING batched decoder not executing in recent live calls';
            }
            parent.send({'type':'timing','run':run,'text':detail});
          }
          parent.send({'type':'cumulativeCaption','run':run,'text':committedText+streamText});
        } else if (nativeStream != null) {
          // Ignore leading silence, but retain pauses inside an utterance.
          if (streamSamples == 0 && !speech) {
            parent.send({'type':'processed','run':run,'bytes':data.length,'ms':watch.elapsedMilliseconds,'speech':false});
            continue;
          }
          if (streamSamples == 0) streamGain = math.min(8.0, math.min(0.06 / math.sqrt(math.max(mean, 1e-10)), 0.95 / math.max(peak, 0.000001)));
          if (streamGain > 1.0) for (var i=0;i<n;i++) { pcm[i] = (pcm[i]*streamGain).clamp(-1.0,1.0).toDouble(); }
          parent.send({'type':'phase','run':run,'phase':'Original native inference'});
          final update = nativeStream!.feed(pcm);
          streamSamples += n;
          if (update != null) streamText = update.text;
          if (streamSamples >= 128000 || (!speech && streamSamples >= 16000)) {
            final end = nativeStream!.flush();
            if (end != null) streamText = end.text;
            committedText += streamText;
            nativeStream!.close();
            nativeStream = session!.openStream(stepMs: 800, lengthMs: 12000, language: 'zh');
            streamSamples = 0; streamText = '';
          }
          parent.send({'type':'cumulativeCaption','run':run,'text':committedText + streamText,'revisable':true});
          parent.send({'type':'timing','run':run,'text':CrispProfile.report(beforeProfile,CrispProfile.snapshot())});
        } else if (speech) {
          // Normalize quiet speech without amplifying rejected silence.
          final gain = math.min(8.0, math.min(0.06 / math.sqrt(mean), 0.95 / math.max(peak, 0.000001)));
          if (gain > 1.0) { for (var i = 0; i < n; i++) { pcm[i] *= gain; } }
          // Decode each bounded PCM chunk directly, bypassing native streams.
          parent.send({'type': 'phase', 'run': run, 'phase': 'Direct transcription'});
          // Preserve a full recognition budget for the two-second context.
          session!.setMaxNewTokens(32);
          final segments = session!.transcribe(pcm, language: 'zh');
          parent.send({'type': 'phase', 'run': run, 'phase': 'Formatting result'});
          try {
            final timings = ffi.DynamicLibrary.open('libcrispasr.so').lookupFunction<ffi.Double Function(ffi.Int32), double Function(int)>('livechinese_qwen3_timing_ms');
            parent.send({'type': 'timing', 'run': run, 'text': 'Mel ${timings(0).round()}ms · encoder ${timings(1).round()}ms · decoder ${timings(2).round()}ms'});
          } catch (_) {}
          final text = segments.map((s) => s.text.trim()).where((s) => s.isNotEmpty).join('');
          if (text.isNotEmpty) parent.send({'type': 'chunkCaption', 'run': run, 'text': text});
        }
        parent.send({'type': 'processed', 'run': run, 'bytes': data.length, 'ms': watch.elapsedMilliseconds, 'speech': speech});
      } catch (e) {
        parent.send({'type': 'error', 'run': run, 'message': '$e'});
      }
    } else if (message is Map && message['op'] == 'stop') {
      final run = message['run'] as int;
      if(run==activeRun){
        try{
          if(streamSamples>0){
            if(alternative!=null)streamText=alternative!.finish();
            else if(nativeStream!=null){final end=nativeStream!.flush();if(end!=null)streamText=end.text;}
            parent.send({'type':'cumulativeCaption','run':run,'text':committedText+streamText,'revisable':alternative is LiveCrispDriver||nativeStream!=null});
          }
        }catch(e){parent.send({'type':'error','run':run,'message':'Final flush: $e'});}
        closeStream();
      }
      parent.send({'type':'stopped','run':run});
    } else if (message == 'shutdown') {
      closeStream();
      try { session?.close(); alternative?.close(); } catch (_) {}
      break;
    }
  }
  captionPoll.cancel();
  inbox.close();
}

/// Keeps the already-published characters fixed. Only the active row grows.
class CaptionLedger {
  static const int rowWidth = 15;
  final List<String> _history = [];
  String _active = '';
  String _lastModelText = '';

  void reset() {
    _history.clear();
    _active = '';
    _lastModelText = '';
  }

  void accept(String cumulative) {
    final now = cumulative.runes.toList();
    final old = _lastModelText.runes.toList();
    var matching = 0;
    while (matching < now.length &&
           matching < old.length && now[matching] == old[matching]) {
      matching++;
    }
    if (old.isEmpty || matching == old.length) {
      _append(now.skip(old.length));
      _lastModelText = cumulative;
    } else if (matching >= old.length - 2 && now.length > old.length) {
      _append(now.skip(old.length));
      _lastModelText = cumulative;
    }
  }

  // Original-model snapshots may correct earlier characters in the active
  // segment. Re-render the bounded visible tail instead of freezing errors.
  void acceptRevision(String cumulative) {
    final runes=cumulative.runes.where((r)=>r!=10&&r!=13).toList();
    final start=math.max(0,runes.length~/rowWidth-4)*rowWidth;
    reset();
    _append(runes.skip(start));
    _lastModelText=cumulative;
  }
  void acceptChunk(String text) { _append(text.runes); }

  void _append(Iterable<int> runes) {
    for (final rune in runes) {
      final char = String.fromCharCode(rune);
      if (char == '\n' || char == '\r') continue;
      _active += char;
      if (_active.runes.length >= rowWidth) {
        _history.add(_active);
        if (_history.length > 4) _history.removeAt(0);
        _active = '';
      }
    }
  }

  List<String> get rows => List.unmodifiable([
    ...List<String>.filled(4 - _history.length, ''),
    ..._history,
    _active,
  ]);
}

class LiveCaptions extends StatefulWidget {
  const LiveCaptions({super.key});
  @override
  State<LiveCaptions> createState() => _LiveCaptionsState();
}

class _LiveCaptionsState extends State<LiveCaptions> {
  static const _overlay = MethodChannel('livechinese/overlay');
  bool _overlayVisible = false;

  final _recorder = AudioRecorder();
  StreamSubscription<Uint8List>? _micSub;
  ReceivePort? _updates;
  bool _remoteLive=false;
  Uint8List? _pendingNativeAudio;
  void _sendCommand(Object command){
    if(!_remoteLive)return;
    unawaited(_overlay.invokeMethod('recognitionCommand',jsonEncode(command)).catchError((Object e){_updates?.sendPort.send(null);return null;}));
  }
  void _closeRemote(){_remoteLive=false;unawaited(_overlay.invokeMethod('closeRecognition').catchError((Object _)=>null));}
  final _captions = CaptionLedger();
  String _status = 'Download the model once. Interrupted downloads resume automatically.';
  bool _loaded = false, _listening = false, _downloading = false, _busy = false;
  int _run = 0, _font = 23;
  double _progress = 0;
  HttpClient? _downloadClient;
  bool _pauseDownload = false;
  bool _modelVerified = false;
  bool _loadingModel = false;
  int _gpuLayers = 0;
  bool _useQ3 = true;
  String _alternative = 'auto-validated';
  Future<String> _prepareAlternative(File model) async {
    if (!_useQ3) throw StateError('Alternative engine requires the original Q3 model');
    final dir=Directory('${model.parent.path}/alternative-r2t2');
    await dir.create(recursive:true);
    final link=Link('${dir.path}/$q3File');
    if(await link.exists()) await link.delete();
    await link.create(model.path);
    for(final name in ['config.json','generation_config.json','tokenizer.json','preprocessor_config.json','processor_config.json','vocab.json','merges.txt','tokenizer_config.json']) {
      final target=File('${dir.path}/$name');
      try { final data=await rootBundle.load('assets/r2t2_metadata/$name'); await target.writeAsBytes(data.buffer.asUint8List(data.offsetInBytes,data.lengthInBytes),flush:true); }
      catch (_) { if(await target.exists()) await target.delete(); }
    }
    if(!await File('${dir.path}/config.json').exists()) throw StateError('Alternative engine metadata not bundled');
    return dir.path;
  }
  bool _useOnnx = false;
  bool _useNnapi = false;
  bool _downloadEncoder = false;
  Future<File> _onnxPath() async => File('${(await _modelPath()).parent.path}/$onnxFile');
  Future<bool> _verifyEncoder(File file) async {
    if (onnxBytes <= 0 || !await file.exists() || await file.length() != onnxBytes) return false;
    return (await sha256.bind(file.openRead()).first).toString() == onnxHash;
  }
  String get modelUrl => _useQ3 ? q3Url : q4Url;
  String get modelFile => _useQ3 ? q3File : q4File;
  int get modelBytes => _useQ3 ? q3Bytes : q4Bytes;
  String get modelHash => _useQ3 ? q3Hash : q4Hash;
  bool _compactCache = true;
  bool _cpuCache = false;
  int _cpuThreads = 4;
  bool _encoderGpu = false;
  bool _outputGpu = false;
  bool _flashAttention = false;
  int _speechBytes = 0, _silentBytes = 0;
  String _nativeTiming = 'No decoded speech yet';
  final List<String> _nativeHistory=[];
  String _activeBackend = '';
  String _thermal='Unknown';
  Timer? _thermalTimer;
  Future<void> _readThermal() async {try{final v=await _overlay.invokeMethod<int>('thermalStatus')??-1;if(mounted)setState(()=>_thermal=const ['None','Light','Moderate','Severe','Critical','Emergency','Shutdown'].asMap()[v]??'Unknown');}catch(_){} }
  File? _loadMarker;
  bool _checkingRecovery = true;

  Future<void> _clearLoadMarker() async {
    try { final marker = _loadMarker; if (marker != null && await marker.exists()) await marker.delete(); } catch (_) {}
  }
  bool _transferring = false;
  int _audioBytes = 0, _processedBytes = 0, _decodeMs = 0, _skippedBytes = 0;
  double _micLevel = 0;
  final Queue<Uint8List> _pendingAudio = Queue<Uint8List>();
  int _queuedBytes=0, _queueOffset=0;
  bool _fastCadence=false,_draining=false;
  int _captureStepMs=800,_maxBatchBytes=64000;
  Completer<void>? _drained;
  void _clearAudio(){_pendingAudio.clear();_queuedBytes=0;_queueOffset=0;}
  Uint8List _takeAudio(int count){
    final out=Uint8List(count);
    var offset=0;
    while(offset<count){
      final first=_pendingAudio.first;
      final take=math.min(count-offset,first.length-_queueOffset);
      out.setRange(offset,offset+take,first,_queueOffset);
      offset+=take;_queueOffset+=take;_queuedBytes-=take;
      if(_queueOffset==first.length){_pendingAudio.removeFirst();_queueOffset=0;}
    }
    return out;
  }
  bool _inFlight = false;
  String _decodePhase = 'Idle';
  DateTime? _decodeStart;
  DateTime _lastMeter = DateTime.fromMillisecondsSinceEpoch(0);

  @override
  void initState() {
    super.initState();
    _thermalTimer=Timer.periodic(const Duration(seconds:5),(_)=>unawaited(_readThermal()));
    _overlay.setMethodCallHandler((call) async {
      if(call.method=='recognitionEvent'){_updates?.sendPort.send(jsonDecode(call.arguments as String));return;}
      if(call.method=='recognitionLost'){_updates?.sendPort.send(null);return;}
      if (call.method == 'overlayDismissed') {
        _overlayVisible = false;
        if (_listening) await _toggleMic();
      }
    });
    WidgetsBinding.instance.addPostFrameCallback((_) async {
      if (!mounted) return;
      final file = await _modelPath();
      _loadMarker = File('${file.parent.path}/gpu-load-in-progress');
      final interrupted = await _loadMarker!.exists();
      final diagnosticMarker=File('${(await getApplicationSupportDirectory()).path}/accelerator-test-in-progress');
      final diagnosticInterrupted=await diagnosticMarker.exists();
      final diagnosticStage=diagnosticInterrupted?await diagnosticMarker.readAsString():'';
      if(diagnosticInterrupted)await diagnosticMarker.delete();
      if (!mounted) return;
      setState(() {
        _checkingRecovery = false;
        if(diagnosticInterrupted) _status = 'Previous accelerator diagnostic interrupted at: $diagnosticStage. No hardware result confirmed.';
        if (interrupted) { _alternative=''; _gpuLayers = 0; _useOnnx = false; _useNnapi = false; _status = 'Previous experimental load interrupted. CPU selected for safe recovery.'; }
      });
      await _clearLoadMarker();
    });
  }

  void _pumpAudio() {
    if (!_listening || _inFlight) return;
    final threshold=_draining?2:(_fastCadence?12800:_captureStepMs*32);
    if(_queuedBytes<threshold){
      if(_draining&&!(_drained?.isCompleted??true))_drained!.complete();
      return;
    }
    // Send ordered chunks and leave the remainder in the queue without copying it.
    final count=math.min(_queuedBytes~/2*2,_fastCadence?25600:_maxBatchBytes);
    final pcm=_takeAudio(count);
    _inFlight=true;
    _decodeStart=DateTime.now();
    _decodePhase='Queued for worker';
    _pendingNativeAudio=pcm;
    _sendCommand({'op':'audio','run':_run,'pcm':base64Encode(pcm)});
  }

  @override
  void dispose() {
    _thermalTimer?.cancel();
    _overlay.setMethodCallHandler(null);
    _downloadClient?.close(force: true);
    _micSub?.cancel();
    _recorder.stop();
    _recorder.dispose();
    _closeRemote();
    
    _updates?.close();
    super.dispose();
  }

  Future<void> _showOverlay() async {
    try {
      // Foreground microphone services must be started while the activity
      // is visible and after microphone permission has been granted.
      if (!await _recorder.hasPermission()) {
        if (mounted) setState(() => _status = 'Please grant microphone permission first.');
        return;
      }
      final allowed = await _overlay.invokeMethod<bool>('hasOverlayPermission') ?? false;
      if (!allowed) {
        await _overlay.invokeMethod('requestOverlayPermission');
        if (mounted) setState(() => _status =
          'Enable "Appear on top", return here, and tap Show overlay again.');
        return;
      }
      await _overlay.invokeMethod('startOverlay');
      _overlayVisible = true;
      await _syncOverlay();
      if (mounted) setState(() => _status =
        'Floating overlay is visible. Start listening, then switch apps.');
    } catch (e) {
      if (mounted) setState(() => _status = 'Overlay error: $e');
    }
  }

  Future<void> _hideOverlay() async {
    try {
      await _overlay.invokeMethod('stopOverlay');
      _overlayVisible = false;
      if (mounted) setState(() => _status = 'Overlay closed.');
    } catch (e) {
      if (mounted) setState(() => _status = 'Overlay close error: $e');
    }
  }

  Future<void> _syncOverlay() async {
    if (!_overlayVisible) return;
    try {
      await _overlay.invokeMethod('setCaptions', {'lines': _captions.rows});
    } catch (_) {
      // The overlay can be closed from its own controls at any time.
      _overlayVisible = false;
    }
  }

  Future<File> _modelPath() async {
    final dir = await getApplicationSupportDirectory();
    final models = Directory('${dir.path}/models');
    await models.create(recursive: true);
    return File('${models.path}/$modelFile');
  }

  Future<bool> _verifyModel(File file) async {
    if (!await file.exists() || await file.length() != modelBytes) return false;
    final digest = await sha256.bind(file.openRead()).first;
    return digest.toString() == modelHash;
  }


  Future<void> _testAccelerators() async {
    if (_loaded || _loadingModel || _downloading || _transferring || _updates != null) return;
    final choice = await showDialog<String>(context:context,builder:(ctx)=>AlertDialog(
      title:const Text('Hardware diagnostic'),
      content:const Text('Start with device detection. No large model is loaded. The dense test is optional and can trigger vendor driver faults.'),
      actions:[
        TextButton(onPressed:()=>Navigator.pop(ctx,'detect'),child:const Text('Detect devices')),
        TextButton(onPressed:()=>Navigator.pop(ctx,'cpu-profile'),child:const Text('CPU/cache benchmark')),
        TextButton(onPressed:()=>Navigator.pop(ctx,'dense'),child:const Text('64 × 64')),
        for(final size in ['256','512','1024','2048']) TextButton(onPressed:()=>Navigator.pop(ctx,size),child:Text('$size × $size')),
        TextButton(onPressed:()=>Navigator.pop(ctx),child:const Text('Cancel')),
      ]));
    if(choice==null || !mounted) return;
    setState(() { _transferring = true; _status = 'Testing Android acceleration: $choice…'; });
    try {
      final dir=await getApplicationSupportDirectory();
      final marker=File('${dir.path}/accelerator-test-in-progress');
      await marker.writeAsString(choice,flush:true);
      final report=await runAcceleratorProbe([choice=='detect'?'':choice,'']);
      await marker.delete();
      if(!mounted)return;
      setState(()=>_status='Accelerator diagnostic finished.');
      await showDialog<void>(context:context,builder:(ctx)=>AlertDialog(title:const Text('Hardware accelerator test'),content:SingleChildScrollView(child:SelectableText(report)),actions:[TextButton(onPressed:()=>Clipboard.setData(ClipboardData(text:report)),child:const Text('Copy result')),TextButton(onPressed:()=>Navigator.pop(ctx),child:const Text('Close'))]));
    } catch(e) { if(mounted)setState(()=>_status='Accelerator test error: $e'); }
    finally { if(mounted)setState(()=>_transferring=false); }
  }

  Future<void> _manageModels() async {
    if (_loaded || _loadingModel || _downloading || _transferring || _checkingRecovery || _updates != null) return;
    setState(() => _transferring = true);
    try {
      final selected = await _modelPath();
      final files = <File>[];
      final sizes = <int>[];
      await for (final entry in selected.parent.list(followLinks: false)) {
        if (entry is! File) continue;
        final name = entry.uri.pathSegments.last.toLowerCase();
        if (!name.endsWith('.gguf') && !name.endsWith('.gguf.part') && !name.endsWith('.gguf.import') && !name.endsWith('.onnx') && !name.endsWith('.onnx.part')) continue;
        files.add(entry);
        sizes.add(await entry.length());
      }
      if (!mounted) return;
      if (files.isEmpty) {
        setState(() => _status = 'No downloaded models found.');
        return;
      }
      final choice = await showDialog<int>(context: context, builder: (ctx) => AlertDialog(
        title: const Text('Manage downloaded models'),
        content: SizedBox(width: double.maxFinite, child: ListView(shrinkWrap: true, children: [
          const Text('Delete unused models to free storage. Overlay settings are not affected.'),
          for (var i = 0; i < files.length; i++)
            ListTile(title: Text(files[i].uri.pathSegments.last), subtitle: Text('${(sizes[i] / 1000000000).toStringAsFixed(2)} GB${files[i].path == selected.path ? " · selected model" : ""}'), trailing: const Icon(Icons.delete_outline), onTap: () => Navigator.pop(ctx, i)),
          TextButton(onPressed: () => Navigator.pop(ctx, -1), child: const Text('Delete all except selected model and its partial download')),
        ])),
        actions: [TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('Cancel'))],
      ));
      if (choice == null || !mounted) return;
      final targets = choice == -1 ? files.where((f) => f.path != selected.path && f.path != '${selected.path}.part' && !(_useOnnx && (f.path.endsWith('/$onnxFile') || f.path.endsWith('/$onnxFile.part')))).toList() : [files[choice]];
      if (targets.isEmpty) { setState(() => _status = 'No unused models to delete.'); return; }
      final confirm = await showDialog<bool>(context: context, builder: (ctx) => AlertDialog(
        title: const Text('Delete downloaded model files?'),
        content: Text(targets.map((f) => f.uri.pathSegments.last).join('\n') + '\n\nDeleted models must be downloaded again to use them.'),
        actions: [TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')), TextButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Delete'))],
      ));
      if (confirm != true || !mounted) return;
      var freed = 0;
      for (final f in targets) {
        if (await FileSystemEntity.type(f.path, followLinks: false) != FileSystemEntityType.file) continue;
        final bytes = await f.length();
        await f.delete();
        freed += bytes;
        if (f.path == selected.path) { _modelVerified = false; _progress = 0; }
      }
      if (mounted) setState(() => _status = 'Freed ${(freed / 1000000000).toStringAsFixed(2)} GB. Overlay settings kept.');
    } catch (e) {
      if (mounted) setState(() => _status = 'Storage management error: $e');
    } finally {
      if (mounted) setState(() => _transferring = false);
    }
  }

  Future<void> _transferModel(bool exporting) async {
    if (_transferring || _downloading || _loadingModel || (!exporting && _loaded)) return;
    setState(() { _transferring = true; _status = exporting ? 'Choose a destination for model backup…' : 'Choose your GGUF model file…'; });
    File? temporary;
    try {
      final file = await _modelPath();
      if (exporting) {
        if (!_modelVerified && !await _verifyModel(file)) throw StateError('No verified model to export.');
        final ok = await _overlay.invokeMethod<bool>('exportModel', {'path': file.path}) ?? false;
        if (mounted) setState(() => _status = ok ? 'Model backup saved.' : 'Backup cancelled.');
      } else {
        if (await _verifyModel(file)) {
          _modelVerified = true;
          if (mounted) setState(() => _status = 'Verified model already present.');
          return;
        }
        temporary = File('${file.path}.import');
        final ok = await _overlay.invokeMethod<bool>('importModel', {'path': temporary.path}) ?? false;
        if (!ok) { if (mounted) setState(() => _status = 'Import cancelled.'); return; }
        if (mounted) setState(() => _status = 'Verifying imported model…');
        if (!await _verifyModel(temporary)) throw StateError('Incorrect model SHA-256.');
        await temporary.rename(file.path);
        _modelVerified = true;
        if (mounted) setState(() => _status = 'Imported verified model. Tap Load model.');
      }
    } catch (e) {
      if (mounted) setState(() => _status = 'Model transfer error: $e');
    } finally {
      if (temporary != null && await temporary.exists()) await temporary.delete();
      if (mounted) setState(() => _transferring = false);
    }
  }

  Future<void> _download() async { await _downloadFile(false); }

  Future<void> _downloadFile(bool encoder) async {
    if (_downloading || _loaded || _loadingModel || _transferring || _checkingRecovery) return;
    _pauseDownload = false;
    _downloadEncoder = encoder;
    final expectedBytes = encoder ? onnxBytes : modelBytes;
    final url = encoder ? onnxUrl : modelUrl;
    if (expectedBytes <= 0) return;
    setState(() { _downloading = true; _status = 'Checking model and free space…'; });
    try {
      final file = encoder ? await _onnxPath() : await _modelPath();
      Future<bool> verify(File f) => encoder ? _verifyEncoder(f) : _verifyModel(f);
      if ((!encoder && _modelVerified) || await verify(file)) {
        if (!encoder) _modelVerified = true;
        if (mounted) setState(() { _progress = 1; _status = 'Verified model ready. Tap Load model.'; });
        return;
      }
      // Keep just one file. A partial download is renamed in place after verification.
      if (await file.exists()) await file.delete();
      final partial = File('${file.path}.part');
      if (await partial.exists() && await partial.length() > expectedBytes) await partial.delete();
      for (var attempt = 0; attempt < 5 && !_pauseDownload; attempt++) {
        final offset = await partial.exists() ? await partial.length() : 0;
        if (offset == expectedBytes) break;
        final free = await _overlay.invokeMethod<int>('availableStorage', {'path': file.parent.path});
        if (free != null && free < expectedBytes - offset + 64 * 1024 * 1024) {
          throw StateError('Not enough internal storage for remaining model bytes.');
        }
        final client = HttpClient()..connectionTimeout = const Duration(seconds: 25)..autoUncompress = false;
        _downloadClient = client;
        RandomAccessFile? output;
        try {
          final request = await client.getUrl(Uri.parse(url)).timeout(const Duration(seconds: 30));
          request.headers.set(HttpHeaders.acceptEncodingHeader, 'identity');
          request.headers.set(HttpHeaders.rangeHeader, 'bytes=$offset-');
          final response = await request.close().timeout(const Duration(seconds: 45));
          final range = response.headers.value(HttpHeaders.contentRangeHeader);
          if (response.statusCode == 206) {
            final match = RegExp(r'^bytes (\d+)-(\d+)/(\d+)$').firstMatch(range ?? '');
            if (match == null || int.parse(match.group(1)!) != offset ||
                int.parse(match.group(3)!) != expectedBytes) {
              throw StateError('Server returned an incorrect byte range.');
            }
          } else if (response.statusCode != 200 || offset != 0) {
            throw StateError('Cannot safely resume: HTTP ${response.statusCode}. Partial download kept.');
          }
          output = await partial.open(mode: FileMode.append);
          var received = offset;
          var lastUpdate = DateTime.now().subtract(const Duration(seconds: 1));
          await for (final bytes in response.timeout(const Duration(seconds: 35))) {
            if (_pauseDownload) break;
            if (received + bytes.length > expectedBytes) throw StateError('Unexpected model length.');
            await output.writeFrom(bytes);
            received += bytes.length;
            final now = DateTime.now();
            if (mounted && now.difference(lastUpdate).inMilliseconds >= 500) {
              lastUpdate = now;
              setState(() { _progress = received / expectedBytes;
                _status = 'Downloading: ${(received / 1000000).toStringAsFixed(0)} / ${(expectedBytes / 1000000).toStringAsFixed(0)} MB'; });
            }
          }
          await output.flush();
        } catch (e) {
          if (_pauseDownload) break;
          if (attempt == 4) rethrow;
        } finally {
          await output?.close();
          client.close(force: true);
          _downloadClient = null;
        }
        if (!_pauseDownload && await partial.exists() && await partial.length() < expectedBytes) {
          if (mounted) setState(() => _status = 'Connection interrupted. Resuming automatically…');
          await Future<void>.delayed(Duration(seconds: 2 * (attempt + 1)));
        }
      }
      if (_pauseDownload) {
        if (mounted) setState(() => _status = 'Paused. Tap Download / resume to continue.');
        return;
      }
      if (!await partial.exists() || await partial.length() != expectedBytes) {
        throw StateError('Download incomplete. Tap Download / resume.');
      }
      if (mounted) setState(() { _progress = 1; _status = 'Verifying SHA-256 checksum…'; });
      if (!await verify(partial)) {
        await partial.delete();
        throw StateError('Model checksum mismatch. Download again.');
      }
      await partial.rename(file.path);
      if (!encoder) _modelVerified = true;
      if (mounted) setState(() => _status = 'Verified model ready. Tap Load model.');
    } catch (e) {
      if (mounted) setState(() => _status = _pauseDownload ? 'Paused. Tap Download / resume.' : 'Download error: $e');
    } finally {
      if (mounted) setState(() => _downloading = false);
    }
  }

  void _pause() {
    _pauseDownload = true;
    _downloadClient?.close(force: true);
  }

  Future<void> _load() async {
    if (_loaded || _updates != null || _downloading || _checkingRecovery) return;
    if (_loadingModel || _transferring) return;
    _loadingModel = true;
    final model = await _modelPath();
    if (mounted) setState(() => _status = 'Checking installed model…');
    try {
      _modelVerified = _modelVerified || await _verifyModel(model);
    } catch (_) { _modelVerified = false; }
    if (!mounted) return;
    if (!_modelVerified) {
      setState(() { _loadingModel = false; _status = 'Tap Download / resume to obtain the verified model first.'; });
      return;
    }
    final encoderPath = _useOnnx ? await _onnxPath() : null;
    if (encoderPath != null && !await _verifyEncoder(encoderPath)) {
      if (mounted) setState(() { _loadingModel = false; _status = 'Download the optional ONNX encoder first.'; });
      return;
    }
    try { await _overlay.invokeMethod('keepModelWarm'); } catch (_) {}
    if (!mounted) return;
    final layers = _gpuLayers;
    setState(() => _status = 'Loading model ($layers GPU layers)…');
    try {
      if (_alternative.isNotEmpty && !_useQ3) throw StateError('Alternative engine requires the original Q3 model');
      String alternativePath='';
      if(_alternative.isNotEmpty&&_alternative!='auto-validated'&&_alternative!='auto-exhaustive'&&!_alternative.startsWith('llama-')){
        try{alternativePath=await _prepareAlternative(model);}
        catch(_){if(_alternative!='auto-exhaustive')rethrow;}
      }
      final calibration=<Uint8List>[];
      final calibrationReferences=<String>[];
      if(_alternative=='auto-validated'||_alternative=='auto-exhaustive'){
        final manifest=jsonDecode(await rootBundle.loadString('assets/r2t2_metadata/calibration.json')) as List;
        for(final item in manifest.cast<Map>()){
          final name=item['file'] as String;
          final data=await rootBundle.load('assets/r2t2_metadata/$name');
          calibration.add(data.buffer.asUint8List(data.offsetInBytes,data.lengthInBytes));
          calibrationReferences.add(item['expected'] as String);
        }
      }
      if (layers > 0 || _useOnnx || _alternative.isNotEmpty) await _loadMarker!.writeAsString('experimental', flush: true);
      final loadMessage=<String,dynamic>{'op': 'load', 'alternative': _alternative, 'alternativePath': alternativePath, 'calibration':calibration,'calibrationReferences':calibrationReferences, 'path': model.path, 'layers': layers, 'threads': _cpuThreads, 'compact': _compactCache, 'cpuCache': _cpuCache, 'encoderGpu': _encoderGpu, 'outputGpu': _outputGpu, 'flash': _flashAttention, 'onnxPath': encoderPath?.path ?? '', 'nnapi': _useOnnx && _useNnapi};
      if(_alternative=='auto-validated'||_alternative=='auto-exhaustive'){
        loadMessage['validatedConfig']=await selectIsolatedConfig(loadMessage,(stage){
          if(mounted)setState((){_status=stage;_nativeTiming=stage;});
        });
      }
      if(!mounted)return;
      _updates = ReceivePort();
      _updates!.listen((message) {
        if ((message == null || message is List) && mounted) {
          _micSub?.cancel();
          unawaited(_recorder.stop());
          _updates?.close(); _updates = null; _closeRemote();
          _inFlight=false;_decodeStart=null;
          if(_draining&&!(_drained?.isCompleted??true))_drained!.complete();
          final lostBytes=_queuedBytes+(_pendingNativeAudio?.length??0);
          _pendingNativeAudio=null;_clearAudio();
          _skippedBytes+=lostBytes;
          _alternative='';_useOnnx=false;_useNnapi=false;
          unawaited(_overlay.invokeMethod('stopMicService').catchError((Object _)=>null));
          setState(() { _loadingModel = false; _gpuLayers = 0; _loaded = false; _listening = false; _status = 'Recognition process stopped; UI recovered. CPU selected. Unprocessed audio: ${(lostBytes/32000).toStringAsFixed(1)}s. Load model again.'; });
        } else if (message is Map && mounted) {
          final run = message['run'];
          if (run is int && run != _run) return;
          switch (message['type']) {
            case 'ready':
              _fastCadence=message['fastCadence']==true;
              _captureStepMs=message['stepMs'] as int? ?? 800;
              _maxBatchBytes=message['maxBatchBytes'] as int? ?? 64000;
              _activeBackend=(message['backend'] as String?)??(message['kind']==1?_alternative:layers>0?'CrispASR GPU $layers layers':'CrispASR CPU');
              unawaited(_clearLoadMarker());
              setState(() { _loadingModel = false; _loaded = true; _status = message['kind']==1 ? 'Alternative ${message['backend'] ?? _alternative} ready. Tap Start listening.' : _useOnnx ? (message['nnapi'] == true ? 'NNAPI provider enabled + CPU decoder. Actual hardware placement unverified.' : 'ONNX CPU encoder + GGUF decoder ready.') : (layers > 0 ? '$layers GPU layers requested. Tap Start listening.' : 'CPU mode ready. Tap Start listening.'); });
              break;
            case 'stopped':
              if(mounted)setState((){_listening=false;_status='Stopped';});
              break;
            case 'started':
              setState(() => _status = 'Listening to phone speaker…');
              break;
            case 'error':
              if (!_loaded) { _updates?.close(); _updates = null; _closeRemote(); _loadingModel = false; _gpuLayers = 0; unawaited(_clearLoadMarker()); }
              _inFlight = false;
              if(_draining&&!(_drained?.isCompleted??true))_drained!.completeError(StateError('Recognition failed while draining'));
              setState(() => _status = 'Recognition error: ${message['message']}');
              break;
            case 'phase':
              setState(() { _decodePhase = message['phase'] as String; if(_loadingModel)_status=_decodePhase; });
              break;
            case 'timing':
              final detail=message['text'] as String;
              if(!detail.startsWith('No new native model call')){
                setState(() {
                  _nativeTiming=detail;
                  _nativeHistory.add(detail);
                  if(_nativeHistory.length>12)_nativeHistory.removeAt(0);
                });
              }
              break;
            case 'cumulativeCaption':
              if (_listening) { setState(() {final text=message['text'] as String;if(message['revisable']==true)_captions.acceptRevision(text);else _captions.accept(text);}); unawaited(_syncOverlay()); }
              break;
            case 'processed':
              _pendingNativeAudio=null;
              _decodeStart = null;
              _decodePhase = 'Completed';
              _inFlight = false;
              setState(() { _processedBytes += message['bytes'] as int; if (message['speech'] == true) { _speechBytes += message['bytes'] as int; _decodeMs = message['ms'] as int; } else { _silentBytes += message['bytes'] as int; } });
              _pumpAudio();
              break;
            case 'chunkCaption':
              if (_listening) { setState(() => _captions.acceptChunk(message['text'] as String)); unawaited(_syncOverlay()); }
              break;
            case 'caption':
              if (_listening) {
                setState(() => _captions.accept(message['text'] as String));
                unawaited(_syncOverlay());
              }
              break;
          }
        }
      });
      // No raw fixture payload needed by the persistent live process.
      loadMessage.remove('calibration');loadMessage.remove('calibrationReferences');
      _remoteLive=true;
      await _overlay.invokeMethod('startRecognition',jsonEncode(loadMessage));
    } catch (e) {
      _closeRemote();_updates?.close();
      _updates = null;
      if (mounted) setState(() { _loadingModel = false; _gpuLayers = 0; _status = 'Cannot start model: $e'; });
    }
  }

  Future<void> _toggleMic() async {
    if (_busy) return;
    _busy = true;
    try {
      if (_listening) {
        await _micSub?.cancel();
        _micSub = null;
        await _recorder.stop();
        try { await _overlay.invokeMethod('stopMicService'); } catch (_) {}
        _draining=true;_drained=Completer<void>();
        if(mounted)setState(()=>_status='Finishing queued speech…');
        _pumpAudio();
        try{await _drained!.future.timeout(const Duration(seconds:90));}
        catch(_){if(mounted)setState(()=>_status='Timed out finishing queued audio; some audio was not processed.');}
        _draining=false;
        _sendCommand({'op':'stop','run':_run});
        // Keep the overlay visible to preserve the last subtitles.
        return;
      }
      if (!_loaded || !_remoteLive) {
        if (mounted) setState(() => _status = 'Load the model first.');
        return;
      }
      if (!await _recorder.hasPermission()) {
        if (mounted) setState(() => _status = 'Microphone permission is needed.');
        return;
      }
      await _overlay.invokeMethod('startMicService');
      final nextRun = ++_run;
      _captions.reset();
      _speechBytes = 0; _silentBytes = 0; _nativeTiming = 'No decoded speech yet'; _nativeHistory.clear(); _audioBytes = 0; _processedBytes = 0; _decodeMs = 0; _skippedBytes = 0; _micLevel = 0;
      _clearAudio(); _draining=false; _inFlight = false; _decodeStart = null; _decodePhase = 'Idle';
      unawaited(_syncOverlay());
      _sendCommand({'op': 'start', 'run': nextRun});
      final audio = await _recorder.startStream(const RecordConfig(
        encoder: AudioEncoder.pcm16bits,
        sampleRate: 16000, numChannels: 1,
        autoGain: true, echoCancel: false, noiseSuppress: true,
      ));
      _micSub = audio.listen((bytes) {
        _audioBytes += bytes.length;
        final now = DateTime.now();
        if (now.difference(_lastMeter).inMilliseconds >= 250 && bytes.length >= 2 && mounted) {
          _lastMeter = now;
          final pcm = ByteData.sublistView(bytes);
          double sum = 0;
          for (var i = 0; i + 1 < bytes.length; i += 2) { final v = pcm.getInt16(i, Endian.little) / 32768.0; sum += v * v; }
          setState(() => _micLevel = math.sqrt(sum / (bytes.length ~/ 2)));
        }
        if(bytes.isNotEmpty){_pendingAudio.addLast(Uint8List.fromList(bytes));_queuedBytes+=bytes.length;}
        if(_queuedBytes>32000*3&&mounted){
          setState(()=>_status='Recognition is behind live audio; speech is queued, not discarded.');
        }
        if(_queuedBytes>32000*60&&!_busy){
          // Bound memory use. Stop capturing new audio and drain what was received.
          unawaited(_toggleMic());
        }
        _pumpAudio();
      }, onError: (Object e) { if (mounted) setState(() => _status = 'Microphone stream error: $e'); });
      if (mounted) setState(() {
        _listening = true;
        _status = 'Listening to phone speaker…';
      });
    } catch (e) {
      _sendCommand({'op': 'stop', 'run': _run});
      try { await _overlay.invokeMethod('stopMicService'); } catch (_) {}
      if (mounted) setState(() => _status = 'Microphone error: $e');
    } finally {
      _busy = false;
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    backgroundColor: const Color(0xff111827),
    appBar: AppBar(title: const Text('Live Chinese — R2T2'),
      backgroundColor: const Color(0xff243044), foregroundColor: Colors.white,
      actions: [IconButton(tooltip: 'Test hardware accelerators', icon: const Icon(Icons.memory), onPressed: (_loaded || _loadingModel || _downloading || _transferring || _updates != null) ? null : _testAccelerators), IconButton(tooltip: 'Manage downloaded models', icon: const Icon(Icons.storage), onPressed: (_loaded || _loadingModel || _downloading || _transferring || _checkingRecovery || _updates != null) ? null : _manageModels)]),
    body: SafeArea(child: SingleChildScrollView(
      padding: const EdgeInsets.all(16),
      child: Column(children: [
        const Text('Place your other phone on speaker beside this Samsung.',
          style: TextStyle(color: Colors.white70)),
        const SizedBox(height: 15),
        SizedBox(height: math.max(220.0, _font * 6.0 + 28), child: Container(
          width: double.infinity,
          padding: const EdgeInsets.all(14),
          decoration: BoxDecoration(color: const Color(0xff374151),
            borderRadius: BorderRadius.circular(15)),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: List.generate(5, (i) {
              final rows = _captions.rows;
              return Expanded(child: Align(
                alignment: Alignment.centerLeft,
                child: Text(rows[i], maxLines: 1, overflow: TextOverflow.clip,
                  style: TextStyle(fontSize: _font.toDouble(),
                    color: Colors.white, fontWeight: FontWeight.w500)),
              ));
            }),
          ),
        )),
        const SizedBox(height: 15),
        if (!_loaded && !_loadingModel && _updates == null && !_checkingRecovery)
          DropdownButton<String>(dropdownColor: const Color(0xff243044), value: _alternative, style: const TextStyle(color: Colors.white), items: const [DropdownMenuItem(value:'',child:Text('CrispASR (default)')),DropdownMenuItem(value:'auto-validated',child:Text('Quick accuracy-gated calibration')),DropdownMenuItem(value:'auto-exhaustive',child:Text('Exhaustive original-engine tuning (long)')),DropdownMenuItem(value:'cpu',child:Text('audio.cpp CPU (experimental)')),DropdownMenuItem(value:'vulkan',child:Text('audio.cpp Vulkan (experimental)')),DropdownMenuItem(value:'llama-cpu',child:Text('llama.cpp CPU (experimental)')),DropdownMenuItem(value:'llama-parallel',child:Text('llama.cpp split-thread parallel (experimental)')),DropdownMenuItem(value:'llama-pipeline',child:Text('llama.cpp continuous pipeline (experimental)')),DropdownMenuItem(value:'llama-sdot',child:Text('Packed Q3 SDOT (experimental)')),DropdownMenuItem(value:'llama-auto',child:Text('Auto-calibrate CPU/GPU (experimental)')),DropdownMenuItem(value:'llama-sampler',child:Text('Backend greedy sampling (experimental)')),DropdownMenuItem(value:'llama-fused',child:Text('Fused QKV and gate/up (experimental)')),DropdownMenuItem(value:'llama-mel',child:Text('Incremental mel (experimental)')),DropdownMenuItem(value:'llama-combined',child:Text('Combined adaptive streaming (experimental)')),DropdownMenuItem(value:'llama-packed',child:Text('Direct packed Q3 CPU (experimental)')),DropdownMenuItem(value:'llama-q3-vulkan',child:Text('Direct packed Q3 Vulkan (experimental)')),DropdownMenuItem(value:'llama-fused-stream',child:Text('Fused CPU streaming (experimental)')),DropdownMenuItem(value:'llama-repacked-stream',child:Text('Cache-aligned Q3 streaming (experimental)')),DropdownMenuItem(value:'llama-fused-repacked',child:Text('Combined fused/aligned CPU (experimental)')),DropdownMenuItem(value:'llama-vulkan-stream',child:Text('Combined packed Vulkan streaming (experimental)')),DropdownMenuItem(value:'llama-sdot-stream',child:Text('Combined SDOT streaming (experimental)')),DropdownMenuItem(value:'llama-speculative-stream',child:Text('Same-model verified speculation (experimental)')),DropdownMenuItem(value:'llama-resident-stream',child:Text('Adaptive GPU-resident streaming (experimental)')),DropdownMenuItem(value:'llama-projection-auto',child:Text('Measured per-projection placement (experimental)')),DropdownMenuItem(value:'llama-full-gpu',child:Text('Full native Vulkan decoder (experimental)')),DropdownMenuItem(value:'llama-fixed-cpu',child:Text('Fixed-KV CPU streaming (experimental)')),DropdownMenuItem(value:'llama-fixed-gpu',child:Text('Fixed-KV full Vulkan (experimental)')),DropdownMenuItem(value:'llama-native-ops',child:Text('Measured native operation placement (experimental)')),DropdownMenuItem(value:'llama-verified-prefix',child:Text('Verified transcript prefix (experimental)')),DropdownMenuItem(value:'llama-nnapi-direct',child:Text('Public NNAPI accelerator (experimental, driver risk)')),DropdownMenuItem(value:'llama-vulkan',child:Text('llama.cpp Vulkan 4 layers (experimental)')),DropdownMenuItem(value:'llama-onnx',child:Text('ONNX decoder projections (experimental)')),DropdownMenuItem(value:'llama-mnn',child:Text('MNN decoder projections (experimental)')),DropdownMenuItem(value:'llama-tvm',child:Text('TVM decoder projections (experimental)'))], onChanged: (_loaded || _loadingModel || _downloading || _transferring) ? null : (v) { if(v!=null) setState(() { _alternative=v; if(v.isNotEmpty) { _useQ3=true; _modelVerified=false; _useOnnx=false; _useNnapi=false; _gpuLayers=0; } }); }),
          SwitchListTile(title: const Text('Use smaller Q3 model (off = original Q4)', style: TextStyle(color: Colors.white)), value: _useQ3, onChanged: (_loaded || _loadingModel || _downloading || _transferring || _checkingRecovery) ? null : (v) => setState(() { _useQ3 = v; _modelVerified = false; _progress = 0; _status = 'Model changed. Download or load the selected model.'; })),
          DropdownButton<int>(dropdownColor: const Color(0xff243044), value: _gpuLayers, style: const TextStyle(color: Colors.white), items: const [DropdownMenuItem(value: 0, child: Text('CPU only')), DropdownMenuItem(value: 1, child: Text('GPU 1 layer')), DropdownMenuItem(value: 2, child: Text('GPU 2 layers (default)')), DropdownMenuItem(value: 3, child: Text('GPU 3 layers')), DropdownMenuItem(value: 4, child: Text('GPU 4 layers')), DropdownMenuItem(value: 6, child: Text('GPU 6 layers')), DropdownMenuItem(value: 8, child: Text('GPU 8 layers')), DropdownMenuItem(value: 12, child: Text('GPU 12 layers')), DropdownMenuItem(value: 16, child: Text('GPU 16 layers'))], onChanged: (v) { if (v != null) setState(() => _gpuLayers = v); }),
        if (!_loaded && !_loadingModel && _updates == null && !_checkingRecovery) ...[
          SwitchListTile(title: const Text('Experimental ONNX encoder (extra download)', style: TextStyle(color: Colors.white)), value: _useOnnx, onChanged: (_downloading || _transferring) ? null : (v) => setState(() { _useOnnx = v; if(v) { _gpuLayers=0; _encoderGpu=false; } })),
          if (_useOnnx) SwitchListTile(title: const Text('Use NNAPI for ONNX encoder (experimental)', style: TextStyle(color: Colors.white)), subtitle: const Text('CPU decoder retained. Driver may fail; no speed guarantee.', style: TextStyle(color: Colors.white70)), value: _useNnapi, onChanged: (v) => setState(() => _useNnapi = v)),
          if (_useOnnx) TextButton(onPressed: _downloading ? (_downloadEncoder ? _pause : null) : () => _downloadFile(true), child: Text(_downloading && _downloadEncoder ? 'Pause encoder download' : 'Download optional encoder (${(onnxBytes/1000000).round()} MB)')),
          SwitchListTile(title: const Text('Compact Q8 KV cache', style: TextStyle(color: Colors.white)), value: _compactCache, onChanged: (v) => setState(() => _compactCache = v)),
          SwitchListTile(title: const Text('Output matrix on GPU (experimental)', style: TextStyle(color: Colors.white)), value: _outputGpu, onChanged: (v) => setState(() => _outputGpu = v)),
          SwitchListTile(title: const Text('Flash attention (experimental)', style: TextStyle(color: Colors.white)), value: _flashAttention, onChanged: (v) => setState(() => _flashAttention = v)),
          SwitchListTile(title: const Text('Audio encoder on GPU', style: TextStyle(color: Colors.white)), value: _encoderGpu, onChanged: (v) => setState(() => _encoderGpu = v)),
          SwitchListTile(title: const Text('Keep KV cache on CPU', style: TextStyle(color: Colors.white)), value: _cpuCache, onChanged: (v) => setState(() => _cpuCache = v)),
          DropdownButton<int>(dropdownColor: const Color(0xff243044), value: _cpuThreads, style: const TextStyle(color: Colors.white), items: const [DropdownMenuItem(value: 2, child: Text('2 CPU threads')), DropdownMenuItem(value: 4, child: Text('4 CPU threads')), DropdownMenuItem(value: 6, child: Text('6 CPU threads'))], onChanged: (v) { if (v != null) setState(() => _cpuThreads = v); }),
        ],
        Text(_status, style: const TextStyle(color: Color(0xffcbd5e1))),
        if (_loadingModel) ...[
          const LinearProgressIndicator(),
          Text(_nativeTiming,style:const TextStyle(color:Colors.white70,fontSize:12)),
          const Text('Calibration runs in a separate process, with a five-minute watchdog per trial. If loading stops responding, force-stop the app; your verified model remains saved.',style:TextStyle(color:Colors.white70,fontSize:12)),
        ],
        if (_listening) ...[
          Text('Active: $_activeBackend · thermal $_thermal',style:const TextStyle(color:Colors.white70,fontSize:12)),
          LinearProgressIndicator(value: (_micLevel * 8).clamp(0.0, 1.0).toDouble()),
          Text('$_nativeTiming · speech ${(_speechBytes / 32000).toStringAsFixed(1)}s · silence ${(_silentBytes / 32000).toStringAsFixed(1)}s', style: const TextStyle(color: Colors.white70, fontSize: 12)),
          Text('Inference: $_decodePhase · ${_decodeStart == null ? 0 : DateTime.now().difference(_decodeStart!).inSeconds}s running · queue ${(_queuedBytes / 32000).toStringAsFixed(1)}s', style: const TextStyle(color: Colors.white, fontSize: 13)),
          Text('Mic ${(20 * math.log(math.max(_micLevel, 0.00001)) / math.ln10).toStringAsFixed(0)} dBFS · received ${(_audioBytes / 32000).toStringAsFixed(1)}s · processed ${(_processedBytes / 32000).toStringAsFixed(1)}s · last decode ${_decodeMs}ms · skipped ${(_skippedBytes / 32000).toStringAsFixed(1)}s', style: const TextStyle(color: Colors.white70, fontSize: 12)),
        ],
        if (_downloading) LinearProgressIndicator(
          value: _progress == 0 ? null : _progress),
        const SizedBox(height: 8),
        Wrap(alignment: WrapAlignment.center, spacing: 10, children: [
          ElevatedButton(onPressed: (_loaded || _loadingModel) ? null : (_downloading ? _pause : _download),
            child: Text(_downloading ? 'Pause download' : '1. Download / resume')),
          ElevatedButton(onPressed: (_loaded || _downloading || _loadingModel || _checkingRecovery) ? null : _load,
            child: const Text('2. Load model')),
          ElevatedButton(onPressed: (_transferring || _downloading || _loaded || _loadingModel) ? null : () => _transferModel(false),
            child: const Text('Import model')),
          ElevatedButton(onPressed: (_transferring || _downloading || !_modelVerified) ? null : () => _transferModel(true),
            child: const Text('Backup model')),
          ElevatedButton(onPressed: _toggleMic,
            child: Text(_listening ? 'Stop listening' : '3. Start listening')),
          TextButton(onPressed: () async {
            try{final model=await _modelPath();final f=File('${model.path}.calibration-v63-report.json');
              final report=await f.exists()?await f.readAsString():'No completed calibration report';
              await Clipboard.setData(ClipboardData(text:'Active: $_activeBackend · thermal $_thermal\n$_nativeTiming\nRecent native calls: ${_nativeHistory.join(' | ')}\nLast decode: ${_decodeMs}ms · queued: ${_queuedBytes/32000}s\n$report'));
              if(mounted)setState(()=>_status='Performance report copied');
            }catch(e){if(mounted)setState(()=>_status='Cannot copy report: $e');}
          },child:const Text('Copy performance report')),
          ElevatedButton(onPressed: _showOverlay,
            child: const Text('4. Show floating overlay')),
          ElevatedButton(onPressed: _hideOverlay,
            child: const Text('Close overlay')),
        ]),
        Row(children: [
          const Icon(Icons.text_fields, color: Colors.white),
          Expanded(child: Slider(min: 17, max: 34, divisions: 17,
            value: _font.toDouble(),
            onChanged: (value) => setState(() => _font = value.round()))),
        ]),
      ]),
    )),
  );
}
