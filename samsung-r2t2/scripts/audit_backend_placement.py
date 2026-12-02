#!/usr/bin/env python3
"""Host diagnostic only: software Vulkan is not Mali driver validation."""
import json, os, subprocess, sys
exe,model,backend,*clips=sys.argv[1:]
modes=["backend-cpu-base"]
if backend=="vulkan":modes+=["backend-gpu-encoder-old","backend-gpu-encoder-isolated","backend-gpu-decoder-4","backend-gpu-both-4"]
baseline=None
for mode in modes:
    try:
        p=subprocess.run([exe,model,mode,*clips],capture_output=True,text=True,timeout=300)
        print(p.stderr,flush=True);print(p.stdout,flush=True)
        hyp=[line[7:] for line in p.stdout.splitlines() if line.startswith("STREAM ")]
        complete=p.returncode==0 and len(hyp)==len(clips)
        if mode=="backend-cpu-base" and complete:baseline=hyp
        info={"mode":mode,"returncode":p.returncode,"complete":complete,"identical_cpu_transcript":complete and baseline is not None and hyp==baseline,"scope":"ARM64 host; GPU placement not established by completion alone"}
    except subprocess.TimeoutExpired:
        info={"mode":mode,"complete":False,"reason":"timeout"}
    print(json.dumps(info),flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f:f.write("\n"+json.dumps(info)+"\n")
if baseline is None:raise SystemExit("CPU control failed")
