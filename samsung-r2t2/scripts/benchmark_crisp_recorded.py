#!/usr/bin/env python3
"""Run the actual patched original model on held reference audio, runner only."""
import argparse, pathlib, tempfile, subprocess, tarfile, wave, json, re, os
from benchmark_q3_transcript import normalize,edit_distance
from benchmark_natural_mandarin import download
def main():
    p=argparse.ArgumentParser();p.add_argument("--model",required=True);p.add_argument("--probe",required=True);p.add_argument("--stream-probe");a=p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        d=pathlib.Path(tmp);download("transcript/aishell_transcript_v0.8.txt",d/"labels")
        labels=dict(line.split(maxsplit=1) for line in (d/"labels").read_text().splitlines() if len(line.split(maxsplit=1))==2)
        clips=[];refs=[]
        for speaker in ("S0002","S0003","S0004"):
            arc=d/(speaker+".tar.gz");download("wav/"+arc.name,arc)
            selected=0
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
                    clips.append(str(pcm));refs.append(ref);selected+=1
                    if selected==2:break
            if selected!=2:raise RuntimeError("Missing recorded fixtures")
        result=subprocess.run([a.probe,a.model,*clips],text=True,stdout=subprocess.PIPE,stderr=None,timeout=1200)
        print(result.stdout,flush=True)
        if result.returncode:raise SystemExit("Original optimized parity check failed")
        hypotheses=[normalize(s[7:]) for s in result.stdout.splitlines() if s.startswith("PARITY ")]
        if len(hypotheses)!=len(refs):raise RuntimeError("Missing transcript results")
        cer=sum(edit_distance(r,h) for r,h in zip(refs,hypotheses))/sum(map(len,refs))
        summary={"clips":len(refs),"identical_transcripts":True,"reference_cer":cer,"reference_quality_pass":cer<=.25,"scope":"ARM64 host; full utterances; not live phone latency"}
        print(json.dumps(summary))
        if os.getenv("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f:f.write("\n"+json.dumps(summary)+"\n")
        if cer>.25:raise SystemExit("Recorded-speech absolute accuracy gate failed; do not promote optimized candidate")
        if a.stream_probe:
            # Configured 800ms / 2s or 4s queued chunks and final flush.
            subset=clips[::2];truth=refs[::2];baseline=None;baseline_ms=None
            for mode in ("base","packed","coalesced","adaptive","blockreuse"):
                proc=subprocess.run([a.stream_probe,a.model,mode,*subset],text=True,stdout=subprocess.PIPE,stderr=None,timeout=900)
                print(proc.stdout,flush=True)
                hyp=[normalize(line[7:]) for line in proc.stdout.splitlines() if line.startswith("STREAM ")]
                if proc.returncode or len(hyp)!=len(truth):
                    if mode=="base":raise RuntimeError("Actual C ABI baseline streaming failed")
                    print(json.dumps({"stream_mode":mode,"eligible":False,"reason":"native failure or incomplete output"}));continue
                profile=[line.split() for line in proc.stdout.splitlines() if line.startswith('STREAM_PROFILE ')]
                if len(profile)!=len(subset) or any(len(row)!=8 or int(row[2])!=i or int(row[3])!=os.path.getsize(subset[i])//4 for i,row in enumerate(profile)):
                    raise RuntimeError('Missing or invalid streaming PCM delivery metrics')
                active=(mode=='base' or any(float(row[6])>0 for row in profile)) and (mode!='blockreuse' or any(float(row[7])>0 for row in profile))
                errors=[edit_distance(r,h) for r,h in zip(truth,hyp)]
                elapsed=[float(row[4]) for row in profile]
                if baseline is None:baseline=errors;baseline_ms=elapsed
                rates=[e/max(1,len(r)) for e,r in zip(errors,truth)]
                valid=all(e<=b and rate<=.25 for e,b,rate in zip(errors,baseline,rates))
                info={"stream_mode":mode,"eligible":valid and active and all(x<=y for x,y in zip(elapsed,baseline_ms)),"packed_active":active,"block_reuse_calls":[float(row[7]) for row in profile],"per_clip_elapsed_ms":elapsed,"compute_no_regression":all(x<=y for x,y in zip(elapsed,baseline_ms)),"speedup_vs_base":sum(baseline_ms)/max(1,sum(elapsed)),"per_clip_cer":rates,"scope":"ARM64 actual C ABI queued PCM; not phone latency"}
                print(json.dumps(info),flush=True)
                if os.getenv("GITHUB_STEP_SUMMARY"):
                    with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f:f.write("\n"+json.dumps(info)+"\n")
                if mode=="base" and not valid:raise RuntimeError("Actual streaming baseline failed per-clip CER gate")
            paced_base=None
            for mode in ("paced-base","paced-adaptive","preview320-4","preview480-8","preview640-8","preview160-4","preview320-4-warm","preview160-4-warm","preview320-8-bounded","preview320-8-bounded-last","preview320-8-bounded-final"):
                proc=subprocess.run([a.stream_probe,a.model,mode,*clips],text=True,stdout=subprocess.PIPE,stderr=None,timeout=900)
                print(proc.stdout,flush=True)
                hyp=[normalize(line[7:]) for line in proc.stdout.splitlines() if line.startswith("STREAM ")]
                profile=[line.split() for line in proc.stdout.splitlines() if line.startswith("STREAM_PROFILE ")]
                if proc.returncode or len(hyp)!=len(refs) or len(profile)!=len(refs):
                    if mode=="paced-base":raise RuntimeError("Paced baseline incomplete")
                    print(json.dumps({"paced_mode":mode,"eligible":False,"reason":"incomplete"}));continue
                rows=[]
                for i,(r,h,row) in enumerate(zip(refs,hyp,profile)):
                    duration=os.path.getsize(clips[i])/4/16
                    first=None
                    for line in proc.stdout.splitlines():
                        if not line.startswith("CAPTION "):continue
                        _,idx,ms,caption=line.split(maxsplit=3)
                        if int(idx)==i and normalize(caption).startswith(r[:2]):
                            first=float(ms);break
                    elapsed=float(row[4])
                    rows.append({"cer":edit_distance(r,h)/max(1,len(r)),"first_correct_ms":first,"final_delay_ms":max(0,elapsed-duration),"audio_ms":duration,"all_pcm_delivered":int(row[3])==os.path.getsize(clips[i])//4})
                if paced_base is None:paced_base=rows
                accurate=all(x["cer"]<=.25 and x["cer"]<=b["cer"] and x["all_pcm_delivered"] for x,b in zip(rows,paced_base))
                no_regression=all(x["first_correct_ms"] is not None and b["first_correct_ms"] is not None and x["first_correct_ms"]<=b["first_correct_ms"] and x["final_delay_ms"]<=b["final_delay_ms"] for x,b in zip(rows,paced_base))
                info={"paced_mode":mode,"eligible":accurate and no_regression,"one_second_all":accurate and all(x["first_correct_ms"] is not None and x["first_correct_ms"]<=1000 for x in rows),"rows":rows,"scope":"ARM64 real-time PCM replay; not phone latency"}
                print(json.dumps(info),flush=True)
                if os.getenv("GITHUB_STEP_SUMMARY"):
                    with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f:f.write("\n"+json.dumps(info)+"\n")
if __name__=="__main__":main()
