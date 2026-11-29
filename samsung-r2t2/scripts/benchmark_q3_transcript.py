#!/usr/bin/env python3
"""Measure actual command wall time and character error rate on a fixed clip.
A synthetic desktop test is not an Android latency/accuracy certification.
"""
import argparse,json,pathlib,subprocess,time,unicodedata,os
def normalize(s):
    if "<asr_text>" in s:s=s.split("<asr_text>",1)[1]
    s=s.split("|",1)[0]
    return "".join(c for c in unicodedata.normalize("NFKC",s) if unicodedata.category(c)[0] in "LN").casefold()
def edit_distance(a,b):
    row=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        new=[i]
        for j,y in enumerate(b,1):
            new.append(min(new[-1]+1,row[j]+1,row[j-1]+(x!=y)))
        row=new
    return row[-1]
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--engine",required=True);p.add_argument("--reference",default="你好，今天天气很好。")
    p.add_argument("--pcm",required=True);p.add_argument("--transcript",required=True)
    p.add_argument("cmd",nargs=argparse.REMAINDER);a=p.parse_args()
    cmd=a.cmd[1:] if a.cmd[:1]==["--"] else a.cmd
    if not cmd:raise ValueError("Missing inference command")
    target=pathlib.Path(a.transcript)
    target.unlink(missing_ok=True)
    start=time.monotonic()
    completed=subprocess.run(cmd)
    elapsed=time.monotonic()-start
    text=target.read_text(encoding="utf8") if target.exists() else ""
    ref,hyp=normalize(a.reference),normalize(text)
    distance=edit_distance(ref,hyp)
    duration=pathlib.Path(a.pcm).stat().st_size/64000
    result={"engine":a.engine,"reference":a.reference,"transcript":text,"edits":distance,"reference_chars":len(ref),"cer":distance/max(1,len(ref)),"audio_seconds":duration,"command_seconds":elapsed,"rtf":elapsed/duration if duration else None,"exit_code":completed.returncode,"scope":"desktop synthetic clip; command may include model loading; not phone latency"}
    print(json.dumps(result,ensure_ascii=False),flush=True)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a",encoding="utf8") as f:
            f.write("### Q3 benchmark\n\n```json\n"+json.dumps(result,ensure_ascii=False,indent=2)+"\n```\n")
    if completed.returncode:raise SystemExit(completed.returncode)
    if not hyp:raise RuntimeError("Empty normalized transcript")
if __name__=="__main__":main()
