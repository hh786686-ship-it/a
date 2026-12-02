import 'dart:math' as math;
import 'dart:typed_data';
import 'alternative_r2t2.dart';

/// Small offline Mandarin calibration fixture; no recognition model is added.
final class CalibrationSample {
  final Float32List pcm;
  final String expected;
  const CalibrationSample(this.pcm, this.expected);
}

List<int> chineseCharacters(String text) => text.runes.where((r) =>
    (r >= 0x3400 && r <= 0x9fff) || (r >= 0x20000 && r <= 0x3134f)).toList();

int editDistance(List<int> a, List<int> b) {
  var prev = List<int>.generate(b.length + 1, (i) => i);
  for (var i=0; i<a.length; i++) {
    final next = List<int>.filled(b.length+1, 0); next[0] = i+1;
    for (var j=0; j<b.length; j++) {
      next[j+1] = math.min(math.min(prev[j+1]+1,next[j]+1),
          prev[j]+(a[i]==b[j]?0:1));
    }
    prev=next;
  }
  return prev.last;
}

int chineseErrors(String expected,String actual) =>
    editDistance(chineseCharacters(expected),chineseCharacters(actual));

/// Require no more character errors than the original recognizer on each
/// fixture, as well as a maximum 25% CER. Finite latency alone is not enough.
bool passesAccuracy(List<CalibrationSample> fixtures,List<String> baseline,List<String> candidate) {
  if(fixtures.isEmpty||fixtures.length!=baseline.length||fixtures.length!=candidate.length) return false;
  for(var i=0;i<fixtures.length;i++){
    final n=chineseCharacters(fixtures[i].expected).length;
    final errors=chineseErrors(fixtures[i].expected,candidate[i]);
    if(n==0||chineseCharacters(candidate[i]).isEmpty||errors*4>n||
       errors>chineseErrors(fixtures[i].expected,baseline[i])) return false;
  }
  return true;
}

/// Per-fixture timing prevents averages from concealing regressions.
final class CalibrationTiming {
  final int first, last, compute, backlog, maxCall;
  const CalibrationTiming(this.first,this.last,this.compute,this.backlog,this.maxCall);
  List<int> toWire()=>[first,last,compute,backlog,maxCall];
  factory CalibrationTiming.fromWire(List<dynamic> v){
    if(v.length!=5||v.any((x)=>x is! int||x<0))throw FormatException('Invalid fixture timing');
    return CalibrationTiming(v[0] as int,v[1] as int,v[2] as int,v[3] as int,v[4] as int);
  }
  bool noRegression(CalibrationTiming other)=>first<=other.first&&last<=other.last&&compute<=other.compute&&backlog<=other.backlog&&maxCall<=other.maxCall;
}
final class CalibrationResult {
  final List<String> transcripts;
  final int firstCaptionMs, finalDelayMs;
  final int computeMs, peakBacklogMs;
  final List<CalibrationTiming> timings;
  const CalibrationResult(this.transcripts,this.firstCaptionMs,this.finalDelayMs,{this.computeMs=0,this.peakBacklogMs=0,this.timings=const []});
  int get score => firstCaptionMs+finalDelayMs+peakBacklogMs;
  int get reactionScore => 4*firstCaptionMs+finalDelayMs+peakBacklogMs;
  bool improvesReactionOn(CalibrationResult other){
    if(timings.isEmpty||timings.length!=other.timings.length||
       firstCaptionMs>=other.firstCaptionMs||finalDelayMs>other.finalDelayMs||
       computeMs>other.computeMs||peakBacklogMs>other.peakBacklogMs)return false;
    for(var i=0;i<timings.length;i++){
      final a=timings[i],b=other.timings[i];
      // Short clips have small absolute backlog: allow at most 1 s extra,
      // or 30% on longer clips. Preserve end-to-end and total work bounds.
      if(a.first>b.first||a.last>b.last||a.compute>b.compute||
         a.backlog>b.backlog+math.max(1000,b.backlog*3~/10)||
         a.maxCall>b.maxCall+math.max(1000,b.maxCall~/5))return false;
    }
    return true;
  }
  bool improvesOn(CalibrationResult other)=>score<other.score&&firstCaptionMs<=other.firstCaptionMs&&finalDelayMs<=other.finalDelayMs&&computeMs<=other.computeMs&&peakBacklogMs<=other.peakBacklogMs&&timings.length==other.timings.length&&List.generate(timings.length,(i)=>timings[i].noRegression(other.timings[i])).every((v)=>v);
}

/// Replay fixture chunks at an 800 ms microphone cadence, including actual
/// native compute and polling delay. This measures synthetic fixture latency,
/// not arbitrary live-speech latency.
Future<CalibrationResult> calibrate(CaptionEngine engine,List<CalibrationSample> fixtures,{bool Function()? withinBudget,void Function(int,int)? onFixture,bool liveReplay=false,int maxBatchSamples=32000}) async {
  if(fixtures.isEmpty||maxBatchSamples<1)throw ArgumentError('Invalid calibration fixtures or batch limit');
  void checkBudget(){if(withinBudget!=null&&!withinBudget())throw StateError('Calibration time budget reached');}
  final transcripts=<String>[];
  final timings=<CalibrationTiming>[];
  var firstSum=0, finalSum=0, computeSum=0, peakBacklog=0;
  for(var index=0;index<fixtures.length;index++){
    checkBudget();
    onFixture?.call(index+1,fixtures.length);
    final fixture=fixtures[index];
    engine.start();
    checkBudget();
    final expected=chineseCharacters(fixture.expected);
    final watch=Stopwatch()..start();
    int? first;
    var clipCompute=0,clipBacklog=0,maxCall=0;
    void observe(String text) {
      final chars=chineseCharacters(text);
      if(first==null&&expected.length>=2&&chars.length>=2&&
          chars[0]==expected[0]&&chars[1]==expected[1]) first=watch.elapsedMilliseconds;
    }
    final int chunk=engine is CalibrationCadence?(engine as CalibrationCadence).calibrationStepMs*16:engine is LlamaR2T2&&engine.asynchronous?6400:12800;
    for(var off=0;off<fixture.pcm.length;){
      checkBudget();
      final next=math.min(off+chunk,fixture.pcm.length);
      final due=(next*1000)~/16000;
      while(watch.elapsedMilliseconds<due){
        await Future<void>.delayed(Duration(milliseconds:math.min(50,due-watch.elapsedMilliseconds)));
        checkBudget();
        if(engine is LlamaR2T2&&off>0)observe(engine.poll());
      }
      // Same configured queue cap as live. Slow native calls create
      // a real backlog: never replay tiny sequential chunks unrealistically.
      final available=math.min(fixture.pcm.length,math.max(next,watch.elapsedMilliseconds*16));
      clipBacklog=math.max(clipBacklog,(available-off)*1000~/16000);
      final end=liveReplay?math.min(available,off+maxBatchSamples):next;
      checkBudget();
      final work=Stopwatch()..start();
      observe(engine.feed(Float32List.sublistView(fixture.pcm,off,end)));
      final took=work.elapsedMilliseconds;
      clipCompute+=took;
      maxCall=math.max(maxCall,took);
      off=end;
      final arrived=math.min(fixture.pcm.length,watch.elapsedMilliseconds*16);
      clipBacklog=math.max(clipBacklog,math.max(0,arrived-off)*1000~/16000);
      checkBudget();
    }
    checkBudget();
    final flushWatch=Stopwatch()..start();
    final text=engine.finish();
    clipCompute+=flushWatch.elapsedMilliseconds;
    maxCall=math.max(maxCall,flushWatch.elapsedMilliseconds);
    checkBudget();
    observe(text);
    final elapsed=watch.elapsedMilliseconds;
    transcripts.add(text);
    final last=math.max(0,elapsed-(fixture.pcm.length*1000)~/16000);
    firstSum+=first??elapsed;
    finalSum+=last;
    computeSum+=clipCompute;
    peakBacklog=math.max(peakBacklog,clipBacklog);
    timings.add(CalibrationTiming(first??elapsed,last,clipCompute,clipBacklog,maxCall));
  }
  return CalibrationResult(transcripts,firstSum~/fixtures.length,finalSum~/fixtures.length,computeMs:computeSum,peakBacklogMs:peakBacklog,timings:timings);
}
