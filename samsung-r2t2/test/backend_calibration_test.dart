import 'dart:typed_data';
import 'package:flutter_test/flutter_test.dart';
import 'package:r2t2_live_chinese/backend_calibration.dart';

void main() {
  final samples=[
    CalibrationSample(Float32List(1),'你好，今天天气很好。'),
    CalibrationSample(Float32List(1),'我们一起学习中文。'),
  ];
  test('Chinese edit distance ignores punctuation but detects substitutions and omissions',(){
    expect(chineseErrors('你好，今天。','你好今天'),0);
    expect(chineseErrors('你好今天','你们今天'),1);
    expect(chineseErrors('你好今天','你好'),2);
  });
  test('rejects empty, degraded and excessive-error transcripts',(){
    final baseline=['你好今天天气很好','我们一起学习中文'];
    expect(passesAccuracy(samples,baseline,baseline),isTrue);
    expect(passesAccuracy(samples,baseline,['','我们一起学习中文']),isFalse);
    expect(passesAccuracy(samples,baseline,['你好今天天气真好','我们一起学习中文']),isFalse);
    expect(passesAccuracy(samples,['你好','我们'],['你好','我们']),isFalse);
    expect(passesAccuracy(samples,['你好今天天气真好','我们一起学习中文'],baseline),isTrue);
  });
}
