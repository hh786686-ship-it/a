import json,pathlib,sys,subprocess
sys.path.insert(0,"samsung-r2t2/scripts")
from benchmark_q3_transcript import normalize,edit_distance
d=pathlib.Path("samsung-r2t2/assets/r2t2_metadata")
total=errors=0
for row in json.loads((d/"calibration.json").read_text()):
    out=pathlib.Path("x2-hyp.txt");out.unlink(missing_ok=True)
    r=subprocess.run(["build-speech/bin/x2-speech-smoke","package/assets/x2-q3.gguf",str(d/row["file"]),str(out)],timeout=300)
    hyp=out.read_text(errors="replace") if out.exists() else ""
    ref=normalize(row["expected"]);h=normalize(hyp)
    e=edit_distance(ref,h);total+=len(ref);errors+=e
    print(json.dumps({"reference":ref,"hypothesis":h,"cer":e/max(1,len(ref)),"exit":r.returncode},ensure_ascii=False),flush=True)
    if r.returncode or not h:raise SystemExit("No usable recognition output; do not publish")
print("Aggregate CER",errors/max(1,total))
assert total and errors/total<=0.35,"Speech accuracy gate failed"
