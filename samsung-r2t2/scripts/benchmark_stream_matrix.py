#!/usr/bin/env python3
"""Independent ARM64 diagnostic matrix; never publishes an APK."""
import json, os, pathlib, subprocess, tarfile, tempfile, wave, math
from benchmark_q3_transcript import normalize, edit_distance
from benchmark_natural_mandarin import download
import argparse

def config(name, **flags):
    return name, flags

BASE = dict(CRISPASR_KV_QUANT="f16", LIVECHINESE_REVISE_PREFIX="1",
    LIVECHINESE_ACOUSTIC_CACHE="1")
PACK = dict(LIVECHINESE_Q3_BATCH_PREFILL="1", LIVECHINESE_Q3_PREFILL_TILE8="1")
CACHE = dict(LIVECHINESE_CRISP_TOKEN_CACHE="1", LIVECHINESE_INCREMENTAL_MEL="1",
    LIVECHINESE_SIMD_MEL="1", LIVECHINESE_ACOUSTIC_GRAPH_CACHE="1",
    LIVECHINESE_INCREMENTAL_CONV="1")
FUSED = dict(LIVECHINESE_CRISP_GREEDY="1", LIVECHINESE_LAST_FFN="1",
    LIVECHINESE_NATIVE_GQA="1")
COMBO = {**PACK, **CACHE, **FUSED}
MATRIX = [
    config("revisable-base"), config("legacy-prefix", LIVECHINESE_REVISE_PREFIX="0"),
    config("q8-kv", CRISPASR_KV_QUANT="q8_0"),
    config("packed-tile4", LIVECHINESE_Q3_BATCH_PREFILL="1"),
    config("packed-tile8", **PACK),
    config("greedy-only", LIVECHINESE_CRISP_GREEDY="1"),
    config("prune-only", LIVECHINESE_LAST_FFN="1"),
    config("gqa-only", LIVECHINESE_NATIVE_GQA="1"),
    config("encoder-q3-only", LIVECHINESE_Q3_ENCODER_BATCH="1"),
    config("token-cache", LIVECHINESE_CRISP_TOKEN_CACHE="1"),
    config("mel-cache", LIVECHINESE_INCREMENTAL_MEL="1"),
    config("simd-mel", LIVECHINESE_SIMD_MEL="1"),
    config("graph-cache", LIVECHINESE_ACOUSTIC_GRAPH_CACHE="1"),
    config("conv-cache", LIVECHINESE_INCREMENTAL_CONV="1"),
    config("no-acoustic-cache", LIVECHINESE_ACOUSTIC_CACHE="0"),
    config("parallel-prefill", LIVECHINESE_PARALLEL_PREFILL="1"),
    config("preload", CRISPASR_GGUF_PRELOAD="1"),
    config("cache-combined", **CACHE),
    config("packed-fused-cache", **COMBO),
    config("packed-fused-cache-q8", **{**COMBO,"CRISPASR_KV_QUANT":"q8_0"}),
    config("combined-1600ms", STEP="1600", **COMBO),
    config("combined-2400ms", STEP="2400", BATCH="64000", **COMBO),
    config("combined-4s-batch", BATCH="64000", LIVECHINESE_COALESCE_BACKLOG="1", **COMBO),
    config("combined-2threads", THREADS="2", **COMBO),
    config("combined-3threads", THREADS="3", **COMBO),
]
def emit(value):
    line=json.dumps(value,ensure_ascii=False,allow_nan=False)
    print(line,flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f:f.write("\n"+line+"\n")

def run(args, name, flags, clips, refs):
    env=os.environ.copy()
    env["LC_BENCH_MATRIX"]="1"
    for key,v in {**BASE,**flags}.items():env["LC_BENCH_"+key]=str(v)
    try:
        result=subprocess.run([args.stream_probe,args.model,"base",*map(str,clips)],
            env=env,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=600)
    except subprocess.TimeoutExpired:
        return {"name":name,"error":"timeout"}
    print(result.stdout,flush=True)
    lines=result.stdout.splitlines()
    texts=[normalize(l[7:]) for l in lines if l.startswith("STREAM ")]
    profiles=[l.split() for l in lines if l.startswith("MATRIX_PROFILE ")]
    if result.returncode or len(texts)!=len(clips) or len(profiles)!=len(clips):
        return {"name":name,"error":"native failure or missing output","returncode":result.returncode}
    events=[l.split(maxsplit=4) for l in lines if l.startswith("MATRIX_EVENT ")]
    rows=[]
    for i,(clip,ref,hyp,p) in enumerate(zip(clips,refs,texts,profiles)):
        if len(p)!=25 or int(p[1])!=i or int(p[2])!=clip.stat().st_size//4:
            return {"name":name,"error":"PCM delivery/profile mismatch"}
        values=list(map(float,p[3:]))
        if not all(math.isfinite(v) and v>=0 for v in values):
            return {"name":name,"error":"invalid timings"}
        wall,compute,maxcall,backlog=values[:4];counters=values[4:]
        duration=int(p[2])/16
        first=next((float(e[3]) for e in events if len(e)==5 and int(e[1])==i and normalize(e[4]).startswith(ref[:2])),wall)
        rows.append(dict(cer=edit_distance(ref,hyp)/len(ref),first_ms=first,final_ms=max(0,wall-duration),
            compute_ms=compute,max_call_ms=maxcall,backlog_ms=backlog,rtf=compute/duration,
            mel_ms=counters[0],encoder_ms=counters[1],prefill_ms=counters[2],decode_ms=counters[3],
            generated=counters[4],stream_calls=counters[5],packed=counters[14],
            greedy=counters[13],encoder_q3=counters[15],prune=counters[16],gqa=counters[17]))
    activated=all(any(r[counter]>0 for r in rows) for flag,counter in
        [("LIVECHINESE_Q3_BATCH_PREFILL","packed"),("LIVECHINESE_CRISP_GREEDY","greedy"),
         ("LIVECHINESE_Q3_ENCODER_BATCH","encoder_q3"),("LIVECHINESE_LAST_FFN","prune"),
         ("LIVECHINESE_NATIVE_GQA","gqa")] if flags.get(flag)=="1")
    return dict(name=name,flags=flags,rows=rows,accuracy_pass=all(r["cer"]<=.25 for r in rows),
        activation_pass=activated,mean_rtf=sum(r["rtf"] for r in rows)/len(rows),
        scope="ARM64 host, paced C ABI; not Android device performance")

def qualifies(result,baseline):
    if "rows" not in result or "rows" not in baseline:return False
    return result["accuracy_pass"] and result["activation_pass"] and all(
        a["cer"]<=b["cer"] and a["first_ms"]<=b["first_ms"] and a["final_ms"]<=b["final_ms"]
        and a["compute_ms"]<=b["compute_ms"] and a["backlog_ms"]<=b["backlog_ms"]
        and a["max_call_ms"]<=b["max_call_ms"] for a,b in zip(result["rows"],baseline["rows"])) and result["mean_rtf"]<baseline["mean_rtf"]

def main():
    parser=argparse.ArgumentParser();parser.add_argument("--model",required=True);parser.add_argument("--stream-probe",required=True);args=parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        d=pathlib.Path(tmp);download("transcript/aishell_transcript_v0.8.txt",d/"labels")
        labels=dict(l.split(maxsplit=1) for l in (d/"labels").read_text().splitlines() if len(l.split(maxsplit=1))==2)
        clips=[];refs=[]
        for speaker in ("S0002","S0003","S0004"):
            arc=d/(speaker+".tar.gz");download("wav/"+arc.name,arc)
            n=0
            with tarfile.open(arc,"r:gz") as t:
                for m in t:
                    name=pathlib.PurePosixPath(m.name)
                    if not m.isfile() or name.suffix.lower()!=".wav" or name.stem not in labels or m.size>700000:continue
                    wav=d/(name.stem+".wav");wav.write_bytes(t.extractfile(m).read())
                    with wave.open(str(wav)) as f:duration=f.getnframes()/f.getframerate()
                    ref=normalize(labels[name.stem])
                    if not 2<=duration<=6 or not 5<=len(ref)<=25:continue
                    pcm=wav.with_suffix(".pcm")
                    subprocess.run(["ffmpeg","-v","error","-y","-i",str(wav),"-ar","16000","-ac","1","-f","f32le",str(pcm)],check=True)
                    clips.append(pcm);refs.append(ref);n+=1
                    if n==2:break
            if n!=2:raise RuntimeError("Missing recorded fixtures")
        screen=clips[::2];screenrefs=refs[::2]
        hold=clips[1::2];holdrefs=refs[1::2]
        # A longer held-out stream exposes cumulative decoder work. Limit to the
        # original 12-second stream window and use real recorded audio only.
        pair=d/"continuous.pcm"
        joined=hold[0].read_bytes()+bytes(3200*4)+hold[1].read_bytes()
        if len(joined)<=16000*12*4:
            pair.write_bytes(joined);hold.append(pair);holdrefs.append(holdrefs[0]+holdrefs[1])
        results=[]
        for name,flags in MATRIX:
            result=run(args,name,flags,screen,screenrefs);results.append(result);emit(result)
        baseline=results[0]
        candidates=sorted((r for r in results[1:] if r.get("accuracy_pass") and r.get("activation_pass") and r["name"]!="legacy-prefix"),key=lambda r:r["mean_rtf"])[:3]
        base_hold=run(args,"holdout-base",{},hold,holdrefs);emit(base_hold)
        approved=[]
        for candidate in candidates:
            a=run(args,"holdout-"+candidate["name"],candidate["flags"],hold,holdrefs);emit(a)
            b=run(args,"repeat-"+candidate["name"],candidate["flags"],hold,holdrefs);emit(b)
            if qualifies(candidate,baseline) and qualifies(a,base_hold) and qualifies(b,base_hold):
                approved.append(candidate["name"])
        emit({"tested_modes":len(results),"host_no_regression_candidates":approved,
            "note":"No APK publication or device performance claim; empty list means no candidate passed all strict gates."})
if __name__=="__main__":main()
