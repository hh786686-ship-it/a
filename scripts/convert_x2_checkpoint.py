from pathlib import Path
import runpy,sys,re
from huggingface_hub import snapshot_download
from safetensors import safe_open
from gguf import GGUFReader
repo="x-square-robot/X2Streaming-ASR-4B-1009"
revision="4c8df16b8d7f8b50c95590c4d7907436ebe4aa08"
model=Path(snapshot_download(repo_id=repo,revision=revision,local_dir="x2-hf",allow_patterns=["*.json","*.safetensors"]))
ns=runpy.run_path("crisp/models/convert-voxtral4b-to-gguf.py")
original=ns["remap_name"]
def remap(k):
    if k=="language_tag_embed.embed.weight": return "x2.language_tag.weight"
    for name in (k,k.removeprefix("model."),k.replace("model.language_model.","language_model.model.",1)):
        result=original(name)
        if result: return result
    raise ValueError("Unmapped checkpoint tensor: "+k)
g=ns["convert"].__globals__
g["remap_name"]=remap
is_f32=g["is_f32_tensor"]
g["is_f32_tensor"]=lambda name,shape: name=="x2.language_tag.weight" or is_f32(name,shape)
expected=set()
for path in model.glob("model*.safetensors"):
    with safe_open(str(path),framework="pt",device="cpu") as f:
        for k in f.keys():
            dest=remap(k)
            assert dest not in expected,dest
            expected.add(dest)
assert len(expected)==712,len(expected)
out=Path("x2-f16.gguf")
ns["convert"](model,out)
actual={t.name:t for t in GGUFReader(str(out)).tensors}
assert expected<=actual.keys(),expected-actual.keys()
tag=actual["x2.language_tag.weight"]
assert list(tag.shape)==[3072,3] and tag.tensor_type.name=="F32"
print("Verified all 712 checkpoint tensors, including Mandarin language tag.")
