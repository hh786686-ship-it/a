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

final class CalibrationResult {
  final List<String> transcripts;
  final int firstCaptionMs, finalDelayMs;
  const CalibrationResult(this.transcripts,this.firstCaptionMs,this.finalDelayMs);
  int get score => firstCaptionMs+finalDelayMs;
}

/// Replay fixture chunks at an 800 ms microphone cadence, including actual
/// native compute and polling delay. This measures synthetic fixture latency,
/// not arbitrary live-speech latency.
Future<CalibrationResult> calibrate(CaptionEngine engine,List<CalibrationSample> fixtures,{bool Function()? withinBudget,void Function(int,int)? onFixture}) async {
  if(fixtures.isEmpty)throw ArgumentError('No calibration fixtures');
  void checkBudget(){if(withinBudget!=null&&!withinBudget())throw StateError('Calibration time budget reached');}
  final transcripts=<String>[];
  var firstSum=0, finalSum=0;
  for(var index=0;index<fixtures.length;index++){
    checkBudget();
    onFixture?.call(index+1,fixtures.length);
    final fixture=fixtures[index];
    engine.start();
    checkBudget();
    final expected=chineseCharacters(fixture.expected);
    final watch=Stopwatch()..start();
    int? first;
    void observe(String text) {
      final chars=chineseCharacters(text);
      if(first==null&&expected.length>=2&&chars.length>=2&&
          chars[0]==expected[0]&&chars[1]==expected[1]) first=watch.elapsedMilliseconds;
    }
    final int chunk=engine is CalibrationCadence?(engine as CalibrationCadence).calibrationStepMs*16:engine is LlamaR2T2&&engine.asynchronous?6400:12800;
    for(var off=0;off<fixture.pcm.length;off+=chunk){
      checkBudget();
      final end=math.min(off+chunk,fixture.pcm.length);
      final due=(end*1000)~/16000;
      while(watch.elapsedMilliseconds<due){
        await Future<void>.delayed(Duration(milliseconds:math.min(50,due-watch.elapsedMilliseconds)));
        checkBudget();
        if(engine is LlamaR2T2&&off>0)observe(engine.poll());
      }
      checkBudget();
      observe(engine.feed(Float32List.sublistView(fixture.pcm,off,end)));
      checkBudget();
    }
    checkBudget();
    final text=engine.finish();
    checkBudget();
    observe(text);
    final elapsed=watch.elapsedMilliseconds;
    transcripts.add(text);
    firstSum+=first??elapsed;
    finalSum+=math.max(0,elapsed-(fixture.pcm.length*1000)~/16000);
  }
  return CalibrationResult(transcripts,firstSum~/fixtures.length,finalSum~/fixtures.length);
}
