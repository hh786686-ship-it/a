#!/usr/bin/env python3
"""Run the actual patched original model on held reference audio, runner only."""
import argparse, pathlib, tempfile, subprocess, tarfile, wave, json, re, os
from benchmark_q3_transcript import normalize,edit_distance
from benchmark_natural_mandarin import download
def main():
    p=argparse.ArgumentParser();p.add_argument("--model",required=True);p.add_argument("--probe",required=True);a=p.parse_args()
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
if __name__=="__main__":main()
