#!/usr/bin/env python3
"""Read only GGUF metadata/tensor descriptors; never change model weights."""
import collections, json, struct, sys
with open(sys.argv[1],"rb") as f:
    def read(fmt):
        n=struct.calcsize("<"+fmt);v=f.read(n)
        if len(v)!=n:raise EOFError("truncated GGUF")
        return struct.unpack("<"+fmt,v)[0]
    def string():
        n=read("Q")
        if n>100_000_000:raise ValueError("oversized GGUF string")
        return f.read(n).decode("utf-8",errors="replace")
    def value(t,keep=False):
        scalar={0:"B",1:"b",2:"H",3:"h",4:"I",5:"i",6:"f",7:"?",10:"Q",11:"q",12:"d"}
        if t in scalar:return read(scalar[t])
        if t==8:return string()
        if t==9:
            subtype,n=read("I"),read("Q")
            if subtype in scalar:
                f.seek(n*struct.calcsize("<"+scalar[subtype]),1)
            else:
                for _ in range(n):value(subtype)
            return {"count":n,"type":subtype}
        raise ValueError(f"unknown GGUF value type {t}")
    if f.read(4)!=b"GGUF" or read("I") not in (2,3):raise ValueError("unsupported GGUF")
    nt,nkv=read("Q"),read("Q")
    selected={}
    for _ in range(nkv):
        key=string();t=read("I");v=value(t)
        if ("window" in key or "audio" in key and ("head" in key or "layer" in key or "block" in key) or key=="general.architecture"):selected[key]=v
    hist=collections.Counter();examples={}
    for _ in range(nt):
        name=string();nd=read("I");shape=[read("Q") for _ in range(nd)];typ=read("I");off=read("Q")
        family="audio" if name.startswith("audio.") else "decoder_or_other"
        hist[family,typ]+=1
        if (family,typ) not in examples:examples[family,typ]={"name":name,"shape":shape}
    print(json.dumps({"metadata":selected,"tensor_types":[{"family":a,"ggml_type_id":b,"count":n,"example":examples[a,b]} for (a,b),n in sorted(hist.items())]},indent=2))
