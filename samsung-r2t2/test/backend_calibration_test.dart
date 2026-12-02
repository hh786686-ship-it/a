import 'dart:typed_data';
import 'dart:io';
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

class BackloggedEngine extends FakeCalibrationEngine implements CalibrationCadence {
  @override int get calibrationStepMs=>1;
  final seen=<double>[];
  final sizes=<int>[];
  @override String feed(Float32List pcm){
    seen.addAll(pcm);sizes.add(pcm.length);
    sleep(const Duration(milliseconds:25));
    return super.feed(pcm);
  }
}
void main() {
  test('live replay coalesces arrived PCM without dropping or reordering samples',() async {
    final pcm=Float32List.fromList(List.generate(640,(i)=>i/640));
    final e=BackloggedEngine();
    final r=await calibrate(e,[CalibrationSample(pcm,'你好')],liveReplay:true);
    expect(e.seen,pcm.toList());
    expect(e.sizes.any((n)=>n>16),isTrue);
    expect(r.computeMs,greaterThan(0));
    expect(r.peakBacklogMs,greaterThan(1));
  });
  test('selection rejects slower compute or final latency even with faster first caption',(){
    const a=CalibrationResult(['你好'],100,100,computeMs:100,peakBacklogMs:20);
    const b=CalibrationResult(['你好'],20,105,computeMs:50,peakBacklogMs:10);
    const c=CalibrationResult(['你好'],20,30,computeMs:110,peakBacklogMs:10);
    const d=CalibrationResult(['你好'],20,30,computeMs:50,peakBacklogMs:10);
    expect(b.improvesOn(a),isFalse);
    expect(c.improvesOn(a),isFalse);
    expect(d.improvesOn(a),isTrue);
  });
  test('rejects a single slow fixture even if averages improve',(){
    const baseline=CalibrationResult(['你好','你好'],100,100,computeMs:200,peakBacklogMs:100,timings:[CalibrationTiming(100,100,100,100,100),CalibrationTiming(100,100,100,100,100)]);
    const candidate=CalibrationResult(['你好','你好'],80,80,computeMs:160,peakBacklogMs:100,timings:[CalibrationTiming(40,40,40,50,40),CalibrationTiming(120,120,120,100,120)]);
    const faster=CalibrationResult(['你好','你好'],80,80,computeMs:160,peakBacklogMs:80,timings:[CalibrationTiming(80,80,80,80,80),CalibrationTiming(80,80,80,80,80)]);
    expect(candidate.improvesOn(baseline),isFalse);
    expect(faster.improvesOn(baseline),isTrue);
    expect(const CalibrationResult(['你好','你好'],80,80,computeMs:160,peakBacklogMs:101).improvesOn(baseline),isFalse);
    expect(CalibrationTiming.fromWire(faster.timings.first.toWire()).toWire(),[80,80,80,80,80]);
  });
  test('reaction policy accepts measured A16 fast preview but preserves end-to-end bounds',(){
    const base=CalibrationResult(['你好','你好','你好','你好'],8785,47678,computeMs:212041,peakBacklogMs:14808,timings:[CalibrationTiming(10575,17167,17829,801,8974),CalibrationTiming(8290,16626,17692,1061,10997),CalibrationTiming(8575,31212,33613,2399,13515),CalibrationTiming(7700,125708,142907,14808,26458)]);
    const fast=CalibrationResult(['你好','你好','你好','你好'],4431,26117,computeMs:128363,peakBacklogMs:10772,timings:[CalibrationTiming(6392,10489,11783,1270,6327),CalibrationTiming(3827,6860,8560,1699,5678),CalibrationTiming(3476,22329,25368,2834,12328),CalibrationTiming(4029,64792,82652,10772,29020)]);
    expect(fast.improvesOn(base),isFalse);
    expect(fast.improvesReactionOn(base),isTrue);
    expect(fast.reactionScore,lessThan(base.reactionScore));
    expect(base.improvesReactionOn(fast),isFalse);
  });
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
