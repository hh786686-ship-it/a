import 'dart:math' as math;
import 'dart:typed_data';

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
