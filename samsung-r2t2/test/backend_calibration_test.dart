import 'dart:typed_data';
import 'package:flutter_test/flutter_test.dart';
import 'package:r2t2_live_chinese/backend_calibration.dart';
import 'package:r2t2_live_chinese/alternative_r2t2.dart';

class FakeCalibrationEngine implements CaptionEngine {
  int starts=0,feeds=0,finishes=0;
  void start(){starts++;}
  String feed(Float32List pcm){feeds++;return '你好';}
  String finish(){finishes++;return '你好';}
  void close(){}
}

void main() {
  test('expired calibration never starts inference',() async {
    final engine=FakeCalibrationEngine();
    await expectLater(calibrate(engine,[CalibrationSample(Float32List(1),'你好')],withinBudget:()=>false),throwsStateError);
    expect(engine.starts,0);
  });
  test('expired budget after native feed prevents further inference',() async {
    final engine=FakeCalibrationEngine();
    await expectLater(calibrate(engine,[CalibrationSample(Float32List(1),'你好')],withinBudget:()=>engine.feeds==0),throwsStateError);
    expect(engine.feeds,1);
    expect(engine.finishes,0);
  });
  test('successful calibration reports each fixture and returns text',() async {
    final engine=FakeCalibrationEngine();
    final progress=<int>[];
    final result=await calibrate(engine,[CalibrationSample(Float32List(1),'你好'),CalibrationSample(Float32List(1),'你好')],withinBudget:()=>true,onFixture:(i,n)=>progress.add(i));
    expect(result.transcripts,['你好','你好']);
    expect(progress,[1,2]);
    expect(engine.finishes,2);
  });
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
