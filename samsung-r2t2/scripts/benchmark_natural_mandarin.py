#!/usr/bin/env python3
"""Recorded Mandarin evaluation on original AISHELL-1 audio, runner only.
Do not publish the corpus or require users to download it on their phone."""
import argparse, json, pathlib, subprocess, tarfile, tempfile, time, urllib.request, wave, array, os, sys
from benchmark_q3_transcript import normalize, edit_distance
ROOT="https://huggingface.co/datasets/AISHELL/AISHELL-1/resolve/8515aae54a8ded02c55fe270e32bd146b4180158/data_aishell/"
def download(relative,target):
    subprocess.run(["curl","-fL","--retry","3","--max-time","180",ROOT+relative,"-o",str(target)],check=True)
def main():
    p=argparse.ArgumentParser()
    for key in ["model","encoder","decoder","baseline"]:
        p.add_argument("--"+key,required=True)
    a=p.parse_args()
    totals={}
    with tempfile.TemporaryDirectory() as tmp:
        d=pathlib.Path(tmp)
        download("transcript/aishell_transcript_v0.8.txt",d/"labels.txt")
        labels={}
        for line in (d/"labels.txt").read_text(encoding="utf-8").splitlines():
            parts=line.split(maxsplit=1)
            if len(parts)==2:labels[parts[0]]=parts[1]
        clips=[]
        for speaker in ("S0002","S0003","S0004"):
            arc=d/(speaker+".tar.gz")
            download("wav/"+arc.name,arc)
            selected=0
            with tarfile.open(arc,"r:gz") as t:
                for m in t:
                    name=pathlib.PurePosixPath(m.name)
                    if not m.isfile() or name.suffix.lower()!=".wav" or name.stem not in labels or m.size>700000:continue
                    data=t.extractfile(m).read()
                    wav=d/(name.stem+".wav");wav.write_bytes(data)
                    with wave.open(str(wav)) as f:
                        duration=f.getnframes()/f.getframerate()
                    ref=labels[name.stem]
                    if not 2.0<=duration<=6.0 or not 5<=len(normalize(ref))<=25:continue
                    pcm=wav.with_suffix(".pcm")
                    subprocess.run(["ffmpeg","-v","error","-y","-i",str(wav),"-ar","16000","-ac","1","-f","f32le",str(pcm)],check=True)
                    clips.append((speaker,wav,pcm,ref,duration));selected+=1
                    if selected==2:break
            if selected!=2:raise RuntimeError("Insufficient natural clips for "+speaker)
        def run(cmd,output,env=None):
            start=time.monotonic()
            proc=subprocess.run(cmd,env=env,check=False,timeout=180)
            elapsed=time.monotonic()-start
            if proc.returncode or not output.exists():return "",elapsed
            return output.read_text(encoding="utf8",errors="replace"),elapsed
        def record(engine,ref,hyp,seconds):
            ref,hyp=normalize(ref),normalize(hyp)
            errors=edit_distance(ref,hyp)
            t=totals.setdefault(engine,{"edits":0,"chars":0,"seconds":0.0,"clips":0})
            t["edits"]+=errors;t["chars"]+=len(ref);t["seconds"]+=seconds;t["clips"]+=1
            return errors,len(ref),bool(hyp)
        passed={"llama-cpu":True,"llama-fused":True}
        for speaker,wav,pcm,ref,duration in clips:
            prefix=d/"baseline";basefile=prefix.with_suffix(".txt");basefile.unlink(missing_ok=True)
            baseline,bt=run([a.baseline,"--backend","qwen3","-m",a.model,"-f",str(wav),"-l","zh","-ng","-t","4","-otxt","-of",str(prefix)],basefile)
            be,n,nonempty=record("crispasr",ref,baseline,bt)
            if not nonempty:raise RuntimeError("Original recognizer failed; accuracy comparison is invalid")
            emb=d/"emb.bin";emb.unlink(missing_ok=True)
            start=time.monotonic()
            subprocess.run([a.encoder,a.model,str(pcm),str(emb)],check=True,timeout=180)
            et=time.monotonic()-start
            for mode in passed:
                out=d/"result.txt";out.unlink(missing_ok=True)
                env=dict(os.environ,LIVECHINESE_Q3_FUSED="1" if mode=="llama-fused" else "0")
                hyp,dt=run([a.decoder,a.model,str(emb),str(out),"language Chinese<asr_text>"],out,env)
                ce,_,ok=record(mode,ref,hyp,et+dt)
                passed[mode]&=ok and ce<=be and ce*4<=n
                print(json.dumps({"clip":wav.stem,"speaker":speaker,"seconds":duration,"mode":mode,"original_cer":be/n,"candidate_cer":ce/n,"decoder_seconds":dt,"encoder_seconds":et},ensure_ascii=False),flush=True)
        summary={"dataset":"AISHELL-1 (six recorded utterances, three speakers; not necessarily held-out)","scope":"desktop wall time including model loading; not phone latency","totals":{k:{**v,"cer":v["edits"]/v["chars"]} for k,v in totals.items()},"accuracy_eligible":passed}
        print(json.dumps(summary,ensure_ascii=False,indent=2))
        if os.getenv("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f:f.write("\n### Recorded Mandarin benchmark\n```json\n"+json.dumps(summary,ensure_ascii=False,indent=2)+"\n```\n")
        # Report candidate eligibility explicitly, never describe command completion as accuracy success.
        if not any(passed.values()):raise SystemExit("No alternate decoder passed the recorded-speech accuracy gate")
if __name__=="__main__":main()
