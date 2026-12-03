"""Inventory X2 weights without downloading the full checkpoint."""
import ast,json,re,struct,urllib.request
from pathlib import Path
from huggingface_hub import HfApi,hf_hub_download
repo="x-square-robot/X2Streaming-ASR-4B-1009"
api=HfApi()
info=api.model_info(repo)
rev=info.sha
files=api.list_repo_files(repo,revision=rev)
def get(name):
    return json.loads(Path(hf_hub_download(repo,name,revision=rev)).read_text())
cfg=get("config.json")
converter=ast.parse(Path("crisp/models/convert-voxtral4b-to-gguf.py").read_text())
maps={}
for node in converter.body:
    if isinstance(node,ast.Assign) and isinstance(node.targets[0],ast.Name) and node.targets[0].id in ("DIRECT","AUDIO_LAYER_PATTERNS","LLM_LAYER_PATTERNS"):
        maps[node.targets[0].id]=ast.literal_eval(node.value)
def mapped(k):
    for name in (k,k.removeprefix("model."),k.replace("model.language_model.","language_model.model.",1)):
        if name in maps["DIRECT"]: return maps["DIRECT"][name]
        for p,t in maps["AUDIO_LAYER_PATTERNS"]+maps["LLM_LAYER_PATTERNS"]:
            m=re.fullmatch(p,name)
            if m: return t.format(m.group(1))
    return None
def read_range(name,start,end):
    url=f"https://huggingface.co/{repo}/resolve/{rev}/{name}"
    req=urllib.request.Request(url,headers={"Range":f"bytes={start}-{end}","Accept-Encoding":"identity"})
    with urllib.request.urlopen(req,timeout=90) as f:
        if f.status!=206: raise RuntimeError(f"Range request rejected: {f.status}")
        return f.read(end-start+1)
keys={}
for name in files:
    if name.endswith(".safetensors"):
        n=struct.unpack("<Q",read_range(name,0,7))[0]
        if n>32*1024*1024: raise RuntimeError("Unexpected safetensors header")
        hdr=json.loads(read_range(name,8,7+n))
        for k,v in hdr.items():
            if k!="__metadata__": keys[k]=v
tags=[k for k in keys if "language_tag_embed" in k]
unmapped=[k for k in keys if not mapped(k)]
report={"revision":rev,"files":files,"config":cfg,"tensor_count":len(keys),"language_tags":{k:keys[k] for k in tags},"unmapped":{k:keys[k] for k in unmapped},"mapped":{k:mapped(k) for k in keys if mapped(k)},"native_adaptive_protocol_verified":False}
Path("x2-report.json").write_text(json.dumps(report,indent=2))
print(json.dumps({k:v for k,v in report.items() if k not in ("mapped","config")},indent=2))
assert keys,"No checkpoint tensors"
assert tags,"Required trained language embedding missing"
assert "tekken.json" in files,"Stock converter requires Tekken tokenizer"
print("Inventory complete; not an inference or accuracy pass.")
