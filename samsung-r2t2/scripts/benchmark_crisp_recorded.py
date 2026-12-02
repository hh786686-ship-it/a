#!/usr/bin/env python3
"""Run the actual patched original model on held reference audio, runner only."""
import argparse, pathlib, tempfile, subprocess, tarfile, wave, json, re, os
from benchmark_q3_transcript import normalize,edit_distance
from benchmark_natural_mandarin import download
def main():
    p=argparse.ArgumentParser();p.add_argument("--model",required=True);p.add_argument("--probe",required=True);p.add_argument("--stream-probe");p.add_argument("--architecture-audit",action="store_true");a=p.parse_args()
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
        if a.architecture_audit:
            if not a.stream_probe:raise RuntimeError("architecture audit requires C ABI probe")
            # Multiple natural-speech utterances in each ~8–12 s stream;
            # do not split inside an original utterance or discard audio.
            long_clips=[];long_refs=[]
            for i in range(0,len(clips),2):
                parts=[pathlib.Path(x).read_bytes() for x in clips[i:i+2]]
                gap=bytes(16000*4//4)
                if sum(map(len,parts))+len(gap)>12*16000*4:gap=b""
                path=d/f"joined-{i}.pcm";path.write_bytes(gap.join(parts))
                long_clips.append(str(path));long_refs.append("".join(refs[i:i+2]))
            inputs=clips+long_clips;truth=refs+long_refs
            baseline=None;control=None;qualified=[]
            modes=("paced-base","preview320-8-bounded-audit","preview320-8-bounded-lane-final","preview160-4-bounded-lane-final-warm","preview320-8-bounded-lane-final-verify","preview160-4-bounded-lane-final-warm-verify")
            control_hyp={}
            control_rows={}
            for mode in modes:
                proc=subprocess.run([a.stream_probe,a.model,mode,*inputs],text=True,stdout=subprocess.PIPE,stderr=None,timeout=1200)
                print(proc.stdout,flush=True)
                hyp=[normalize(line[7:]) for line in proc.stdout.splitlines() if line.startswith("STREAM ")]
                profile=[line.split() for line in proc.stdout.splitlines() if line.startswith("STREAM_PROFILE ")]
                stages=[list(map(float,line.split()[2:])) for line in proc.stdout.splitlines() if line.startswith("STAGES ")]
                computes=[float(line.split()[2]) for line in proc.stdout.splitlines() if line.startswith("PACED_COMPUTE ")]
                if proc.returncode or not (len(hyp)==len(profile)==len(stages)==len(computes)==len(truth)):
                    if baseline is None:raise RuntimeError("architecture baseline failed")
                    print(json.dumps({"mode":mode,"qualified":False,"reason":"incomplete or native failure"}));continue
                rows=[]
                for i,(r,h,row,st,compute) in enumerate(zip(truth,hyp,profile,stages,computes)):
                    duration=os.path.getsize(inputs[i])/64
                    first=None
                    for line in proc.stdout.splitlines():
                        if line.startswith("CAPTION "):
                            _,idx,ms,caption=line.split(maxsplit=3)
                            if int(idx)==i and normalize(caption).startswith(r[:2]):
                                first=float(ms);break
                    rows.append({"errors":edit_distance(r,h),"cer":edit_distance(r,h)/max(1,len(r)),"first_ms":first,"final_ms":max(0,float(row[4])-duration),"compute_rtf":compute/duration,"audio_ms":duration,"pcm_ok":int(row[3])==os.path.getsize(inputs[i])//4,"prefill_ms":st[2],"encoder_ms":st[1],"kv_reused":st[7],"kv_new":st[8],"fold_calls":st[19],"last_query_calls":st[20],"cache_hit_frames":st[21],"cache_total_frames":st[22],"cache_window_frames":st[23],"lane_calls":st[26],"q8_encoder_calls":st[27],"natural_stop_reuses":st[28],"verify_batches":st[29],"verified_followups":st[30]})
                if baseline is None:baseline=rows
                if mode.endswith("-audit"):control=rows
                if not mode.endswith("-verify"):control_hyp[mode]=hyp;control_rows[mode]=rows
                exact_parity=not mode.endswith("-verify") or hyp==control_hyp.get(mode[:-7])
                accuracy=all(x["pcm_ok"] and x["errors"]<=b["errors"] and x["cer"]<=.25 for x,b in zip(rows,baseline))
                activation=all(("-fold" not in mode or x["fold_calls"]>0) and ("-last" not in mode or x["last_query_calls"]>0) and ("-lane" not in mode or x["lane_calls"]>0) and ("-q8" not in mode or x["q8_encoder_calls"]>0) for x in rows)
                parity=control is not None and all(x["errors"]<=b["errors"] for x,b in zip(rows,control))
                faster=control is not None and all(x["prefill_ms"]+x["encoder_ms"]<=b["prefill_ms"]+b["encoder_ms"] for x,b in zip(rows,control))
                if mode.endswith("-verify"):activation=activation and sum(x["verified_followups"] for x in rows)>0
                meets_target=accuracy and exact_parity and activation and parity and faster and all(x["first_ms"] is not None and x["first_ms"]<=1000 and x["final_ms"]<=1000 and x["compute_rtf"]<=1 for x in rows)
                info={"mode":mode,"accuracy":accuracy,"activation":activation,"no_worse_than_v059":parity,"prefill_no_regression":faster,"one_second_host_gate":meets_target,"matched_non_speculative_transcripts":exact_parity,"rows":rows,"scope":"ARM64 host only; stitched continuous utterances; not A16"}
                print(json.dumps(info),flush=True)
                if os.getenv("GITHUB_STEP_SUMMARY"):
                    with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f:f.write("\n"+json.dumps(info)+"\n")
                if meets_target and mode not in ("paced-base","preview320-8-bounded-audit"):qualified.append(mode)
            if not qualified:raise SystemExit("NO architecture candidate met all accuracy, activation, real-time and 1-second host gates. Do not publish.")
            return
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
            for mode in ("paced-base","paced-adaptive","preview320-4","preview480-8","preview640-8","preview160-4","preview320-4-warm","preview160-4-warm","preview320-8-bounded"):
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
