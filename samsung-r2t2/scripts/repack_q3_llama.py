#!/usr/bin/env python3
"""Create a llama.cpp Qwen3 decoder view of the original GGUF.
No tensor is dequantized, requantized, transposed or changed.
Selected decoder tensors are copied byte-for-byte to contiguous aligned offsets.
"""
import argparse
import hashlib
import json
import pathlib
import shutil
import struct

def align(n,a): return (n+a-1)//a*a
def pack(fmt,*v): return struct.pack("<"+fmt,*v)
def st(v):
    if isinstance(v,str): v=v.encode()
    return pack("Q",len(v))+v
def read(f,fmt):
    n=struct.calcsize("<"+fmt)
    data=f.read(n)
    if len(data)!=n: raise EOFError()
    return struct.unpack("<"+fmt,data)[0]
def string(f):
    n=read(f,"Q")
    b=f.read(n)
    if len(b)!=n: raise EOFError()
    return b
sizes={0:1,1:1,2:2,3:2,4:4,5:4,6:4,7:1,10:8,11:8,12:8}
def skip(f,t):
    if t in sizes: f.seek(sizes[t],1)
    elif t==8: f.seek(read(f,"Q"),1)
    elif t==9:
        item=read(f,"I"); n=read(f,"Q")
        if item in sizes: f.seek(sizes[item]*n,1)
        else:
            for _ in range(n): skip(f,item)
    else: raise ValueError(f"unsupported GGUF field {t}")
def parse(f):
    if f.read(4)!=b"GGUF" or read(f,"I")!=3: raise ValueError("Expected little-endian GGUF v3")
    nt,nk=read(f,"Q"),read(f,"Q")
    kv={}
    for _ in range(nk):
        k=string(f).decode()
        start=f.tell(); t=read(f,"I"); skip(f,t); end=f.tell()
        f.seek(start); kv[k]=f.read(end-start)
    tensors={}
    for _ in range(nt):
        name=string(f).decode()
        start=f.tell(); n=read(f,"I")
        if not 1<=n<=4: raise ValueError("Invalid tensor rank")
        for _ in range(n): read(f,"Q")
        read(f,"I"); read(f,"Q"); end=f.tell()
        f.seek(start); tensors[name]=f.read(end-start)
    alignment=struct.unpack_from("<I",kv.get("general.alignment",pack("II",4,32)),4)[0]
    return kv,tensors,align(f.tell(),alignment),alignment
def raw_string(v): return pack("I",8)+st(v)
def raw_u32(v): return pack("II",4,v)
def token_types(tokens):
    import io
    f=io.BytesIO(tokens)
    assert read(f,"I")==9 and read(f,"I")==8
    n=read(f,"Q")
    values=[string(f) for _ in range(n)]
    types=[3 if x.startswith(b"<|") and x.endswith(b"|>") else 1 for x in values]
    return pack("IIQ",9,5,n)+pack("i"*n,*types)
def convert(src,dst):
    if src.resolve()==dst.resolve(): raise ValueError("Never overwrite the original model")
    with src.open("rb") as f:
        kv,tensors,offset,alignment=parse(f)
        out={"general.architecture":raw_string("qwen3"),"general.alignment":raw_u32(alignment)}
        fields={"n_layers":"block_count","d_model":"embedding_length","n_heads":"attention.head_count",
                "n_kv_heads":"attention.head_count_kv","ff_dim":"feed_forward_length",
                "rope_theta":"rope.freq_base","rms_norm_eps":"attention.layer_norm_rms_epsilon",
                "max_pos":"context_length","head_dim":"attention.key_length"}
        for old,new in fields.items(): out["qwen3."+new]=kv["qwen3asr.llm."+old]
        out["qwen3.attention.value_length"]=out["qwen3.attention.key_length"]
        out["qwen3.rope.dimension_count"]=out["qwen3.attention.key_length"]
        out.update({k:v for k,v in kv.items() if k.startswith("tokenizer.ggml.")})
        out["tokenizer.ggml.pre"]=raw_string("qwen2")
        if "tokenizer.ggml.token_type" not in out: out["tokenizer.ggml.token_type"]=token_types(out["tokenizer.ggml.tokens"])
        out["tokenizer.ggml.eos_token_id"]=kv["qwen3asr.eos_token_id"]
        out["tokenizer.ggml.padding_token_id"]=kv["qwen3asr.pad_token_id"]
        out["tokenizer.ggml.add_bos_token"]=pack("I?",7,False)
        keep={k:v for k,v in tensors.items() if k.startswith("blk.") or k in ("token_embd.weight","output_norm.weight","output.weight")}
        layers=struct.unpack_from("<I",out["qwen3.block_count"],4)[0]
        for i in range(layers):
            for suffix in ("attn_norm","attn_q","attn_k","attn_v","attn_output","attn_q_norm","attn_k_norm","ffn_norm","ffn_gate","ffn_up","ffn_down"):
                assert f"blk.{i}.{suffix}.weight" in keep, (i,suffix)
        assert all(k in keep for k in ("token_embd.weight","output_norm.weight","output.weight"))
        f.seek(0,2)
        data_length=f.tell()-offset
        ordered=sorted(tensors.items(),key=lambda item:struct.unpack_from("<Q",item[1],len(item[1])-8)[0])
        positions=[struct.unpack_from("<Q",v,len(v)-8)[0] for _,v in ordered]+[data_length]
        spans={k:(positions[i],positions[i+1]-positions[i]) for i,(k,_) in enumerate(ordered)}
        target={}; copies=[]; cursor=0
        for k,v in keep.items():
            old,n=spans[k]
            assert old%alignment==0 and n>0
            # The original span contains tensor bytes and alignment padding.
            # Last span may have trailing padding; copy it verbatim.
            target[k]=v[:-8]+pack("Q",cursor)
            copies.append((k,old,n,cursor))
            cursor=align(cursor+n,alignment)
        header=b"GGUF"+pack("IQQ",3,len(target),len(out))
        header+=b"".join(st(k)+v for k,v in out.items())
        header+=b"".join(st(k)+v for k,v in target.items())
        with dst.open("wb") as g:
            g.write(header); g.write(bytes(align(len(header),alignment)-len(header)))
            for k,old,n,new in copies:
                f.seek(offset+old)
                remaining=n
                while remaining:
                    b=f.read(min(remaining,1024*1024))
                    if not b: raise EOFError(k)
                    g.write(b); remaining-=len(b)
                g.write(bytes(align(n,alignment)-n))
    with src.open("rb") as f,dst.open("rb") as g:
        _,actual,target_offset,_=parse(g)
        assert actual==target, "Tensor descriptors changed"
        ha,hb=hashlib.sha256(),hashlib.sha256()
        for k,old,n,new in copies:
            assert actual[k][:-8]==keep[k][:-8], k
            f.seek(offset+old);g.seek(target_offset+new)
            remaining=n
            while remaining:
                a,b=f.read(min(remaining,1024*1024)),g.read(min(remaining,1024*1024))
                if not a or a!=b: raise ValueError("Tensor payload differs: "+k)
                remaining-=len(a);ha.update(a);hb.update(b)
        print(json.dumps({"decoder_tensors":len(keep),"payload_sha256":ha.hexdigest(),"identical":ha.digest()==hb.digest()}))
if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("source",type=pathlib.Path);p.add_argument("target",type=pathlib.Path)
    args=p.parse_args();convert(args.source,args.target)
