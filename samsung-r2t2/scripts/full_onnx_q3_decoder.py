#!/usr/bin/env python3
"""Complete Qwen3 autoregressive decoder reference using ONNX Runtime.
Loads the original CrispASR GGUF directly. Quantized weights are expanded only
as each projection is executed, not requantized or saved to a new model.
This is a correctness reference, NOT a mobile-optimized implementation.
"""
import argparse
import pathlib
import struct
import numpy as np
import onnx
import onnxruntime as ort
from onnx import helper as h, TensorProto as T, numpy_helper as nh
from gguf import GGUFReader, quants
from tokenizers import Tokenizer

class Graph:
    def __init__(self):
        self.nodes=[];self.inputs=[];self.inits=[];self.count=0
    def inp(self,name,shape):
        self.inputs.append(h.make_tensor_value_info(name,T.FLOAT,shape));return name
    def const(self,x,dtype=None):
        name=f"c{self.count}";self.count+=1
        self.inits.append(nh.from_array(np.asarray(x,dtype=dtype),name));return name
    def op(self,op,*args,**kw):
        name=f"v{self.count}";self.count+=1
        self.nodes.append(h.make_node(op,list(args),[name],**kw));return name
    def rms(self,x,w,eps):
        norm=self.op("ReduceMean",self.op("Mul",x,x),axes=[-1],keepdims=1)
        return self.op("Mul",self.op("Div",x,self.op("Sqrt",self.op("Add",norm,self.const(eps,np.float32)))),w)
    def finish(self,outputs,threads):
        infos=[h.make_tensor_value_info(name,T.FLOAT,shape) for name,shape in outputs]
        model=h.make_model(h.make_graph(self.nodes,"decoder",self.inputs,infos,self.inits),opset_imports=[h.make_opsetid("",17)],ir_version=9)
        onnx.checker.check_model(model)
        options=ort.SessionOptions();options.intra_op_num_threads=threads;options.inter_op_num_threads=1
        return ort.InferenceSession(model.SerializeToString(),sess_options=options,providers=["CPUExecutionProvider"])

class Decoder:
    def __init__(self,path,threads=4):
        self.reader=GGUFReader(str(path))
        self.ts={t.name:t for t in self.reader.tensors}
        def meta(key):
            f=self.reader.fields["qwen3asr.llm."+key]
            return f.parts[f.data[0]].item()
        self.d=int(meta("d_model"));self.h=int(meta("n_heads"));self.kv=int(meta("n_kv_heads"))
        self.hd=int(meta("head_dim"));self.ff=int(meta("ff_dim"));self.layers=int(meta("n_layers"))
        self.eps=float(meta("rms_norm_eps"));self.theta=float(meta("rope_theta"))
        self.vocab=int(self.ts["output.weight"].shape[1])
        assert self.h%self.kv==0 and self.hd%2==0
        self.layer=self.make_layer(threads)
        self.head=self.make_head(threads)
        self.cache=[]
        self.pos=0
    def weight(self,name):
        t=self.ts[name]
        a=quants.dequantize(t.data,t.tensor_type).astype(np.float32,copy=False)
        return np.ascontiguousarray(a.reshape(tuple(map(int,t.shape[::-1]))))
    def embedding(self,ids):
        t=self.ts["token_embd.weight"]
        a=quants.dequantize(np.ascontiguousarray(t.data[np.asarray(ids)]),t.tensor_type)
        return np.ascontiguousarray(a.reshape(len(ids),self.d),dtype=np.float32)
    def make_layer(self,threads):
        g=Graph();d,H,K,F,L=self.d,self.h,self.kv,self.ff,self.hd
        x=g.inp("x",["T",d]);an=g.inp("attn_norm",[d]);fn=g.inp("ffn_norm",[d])
        def projection(name,ins,outs):
            return g.inp(name,[ins,outs])
        qw=projection("q",d,H*L);kw=projection("k",d,K*L);vw=projection("v",d,K*L)
        ow=projection("o",H*L,d);gate=projection("gate",d,F);up=projection("up",d,F);down=projection("down",F,d)
        qn=g.inp("q_norm",[L]);kn=g.inp("k_norm",[L])
        cos=g.inp("cos",["T",1,L]);sin=g.inp("sin",["T",1,L])
        pk=g.inp("past_k",[K,"P",L]);pv=g.inp("past_v",[K,"P",L]);mask=g.inp("mask",["T","S"])
        z=g.rms(x,an,self.eps)
        def reshape_heads(mat,heads):
            return g.op("Reshape",mat,g.const([-1,heads,L],np.int64))
        def rotary(mat):
            # NEOX rotate-half, with original model theta and absolute position.
            a=g.op("Slice",mat,g.const([0],np.int64),g.const([L//2],np.int64),g.const([2],np.int64))
            b=g.op("Slice",mat,g.const([L//2],np.int64),g.const([L],np.int64),g.const([2],np.int64))
            rot=g.op("Concat",g.op("Neg",b),a,axis=2)
            return g.op("Add",g.op("Mul",mat,cos),g.op("Mul",rot,sin))
        def heads(mat): return g.op("Transpose",mat,perm=[1,0,2])
        q=heads(rotary(g.rms(reshape_heads(g.op("MatMul",z,qw),H),qn,self.eps)))
        k=heads(rotary(g.rms(reshape_heads(g.op("MatMul",z,kw),K),kn,self.eps)))
        v=heads(reshape_heads(g.op("MatMul",z,vw),K))
        nk=g.op("Concat",pk,k,axis=1);nv=g.op("Concat",pv,v,axis=1)
        ids=g.const(np.repeat(np.arange(K,dtype=np.int64),H//K))
        keys=g.op("Gather",nk,ids,axis=0);vals=g.op("Gather",nv,ids,axis=0)
        scores=g.op("Mul",g.op("MatMul",q,g.op("Transpose",keys,perm=[0,2,1])),g.const(L**-0.5,np.float32))
        prob=g.op("Softmax",g.op("Add",scores,mask),axis=-1)
        ctx=g.op("Reshape",g.op("Transpose",g.op("MatMul",prob,vals),perm=[1,0,2]),g.const([-1,H*L],np.int64))
        res=g.op("Add",x,g.op("MatMul",ctx,ow));z=g.rms(res,fn,self.eps)
        gg=g.op("MatMul",z,gate);silu=g.op("Mul",gg,g.op("Sigmoid",gg))
        y=g.op("Add",res,g.op("MatMul",g.op("Mul",silu,g.op("MatMul",z,up)),down))
        return g.finish([(y,["T",d]),(nk,[K,"S",L]),(nv,[K,"S",L])],threads)
    def make_head(self,threads):
        g=Graph();x=g.inp("x",[1,self.d]);w=g.inp("norm",[self.d]);out=g.inp("out",[self.d,self.vocab])
        logits=g.op("MatMul",g.rms(x,w,self.eps),out)
        return g.finish([(logits,[1,self.vocab])],threads)
    def forward(self,x):
        t=len(x);pos=np.arange(self.pos,self.pos+t,dtype=np.float32)
        inv=self.theta**(-np.arange(0,self.hd,2,dtype=np.float32)/self.hd)
        phase=pos[:,None]*inv[None,:];phase=np.concatenate([phase,phase],axis=1)[:,None,:]
        cos=np.cos(phase).astype(np.float32);sin=np.sin(phase).astype(np.float32)
        mask=np.where(np.arange(self.pos+t)[None,:]>np.arange(self.pos,self.pos+t)[:,None],-np.inf,0).astype(np.float32)
        projections={"q":"attn_q","k":"attn_k","v":"attn_v","o":"attn_output","gate":"ffn_gate","up":"ffn_up","down":"ffn_down"}
        norms={"attn_norm":"attn_norm","ffn_norm":"ffn_norm","q_norm":"attn_q_norm","k_norm":"attn_k_norm"}
        new=[]
        for i in range(self.layers):
            prefix=f"blk.{i}."
            pk,pv=self.cache[i] if self.cache else (np.empty((self.kv,0,self.hd),np.float32),np.empty((self.kv,0,self.hd),np.float32))
            inputs={"x":x,"cos":cos,"sin":sin,"mask":mask,"past_k":pk,"past_v":pv}
            for key,name in projections.items(): inputs[key]=np.ascontiguousarray(self.weight(prefix+name+".weight").T)
            for key,name in norms.items(): inputs[key]=self.weight(prefix+name+".weight")
            x,k,v=self.layer.run(None,inputs);new.append((k,v))
            del inputs
        self.cache=new;self.pos+=t
        logits=self.head.run(None,{"x":np.ascontiguousarray(x[-1:]),"norm":self.weight("output_norm.weight"),"out":np.ascontiguousarray(self.weight("output.weight").T)})[0][0]
        if not np.isfinite(logits).all(): raise RuntimeError("nonfinite logits")
        return logits

def main(decoder_factory=Decoder):
    p=argparse.ArgumentParser()
    p.add_argument("model");p.add_argument("embeddings");p.add_argument("tokenizer");p.add_argument("output");p.add_argument("--max-tokens",type=int,default=24)
    a=p.parse_args();d=decoder_factory(a.model);tok=Tokenizer.from_file(a.tokenizer)
    with open(a.embeddings,"rb") as f:
        frames,dim=struct.unpack("<ii",f.read(8));emb=np.frombuffer(f.read(),dtype="<f4").reshape(frames,dim)
    assert dim==d.d
    encode=lambda s:tok.encode(s,add_special_tokens=False).ids
    head=encode("<|im_start|>system\n<|im_end|>\n<|im_start|>user\n<|audio_start|>")
    tail=encode("<|audio_end|><|im_end|>\n<|im_start|>assistant\n")
    assert head and tail
    stop={tok.token_to_id("<|im_end|>"),tok.token_to_id("<|endoftext|>")}
    logits=d.forward(np.concatenate([d.embedding(head),emb,d.embedding(tail)],axis=0))
    ids=[]
    for _ in range(a.max_tokens):
        token=int(np.argmax(logits))
        if token in stop: break
        ids.append(token);text=tok.decode(ids,skip_special_tokens=False)
        if "|" in text: break
        logits=d.forward(d.embedding([token]))
    text=tok.decode(ids,skip_special_tokens=False).split("|",1)[0]
    pathlib.Path(a.output).write_text(text,encoding="utf8")
    print(text)
    if not text: raise RuntimeError("Empty decode")
if __name__=="__main__": main()
