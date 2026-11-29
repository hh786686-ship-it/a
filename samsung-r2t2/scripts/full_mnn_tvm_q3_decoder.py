#!/usr/bin/env python3
"""Full autoregressive Qwen3 speech decoder, with MNN or TVM projection kernels.

The existing GGUF remains the sole checkpoint. This host reference executes
every transformer layer and the output head; attention matrix products also
use the selected runtime. NumPy orchestrates normalization, RoPE, attention
softmax and the KV cache. No mobile performance claim is made.
"""
import os
import functools
import numpy as np
from full_onnx_q3_decoder import Decoder, main

class MNNMatmul:
    def __init__(self):
        import MNN.expr as expr
        self.expr=expr
        self.calls=0
    def __call__(self,a,b):
        a=np.ascontiguousarray(a,dtype=np.float32)
        b=np.ascontiguousarray(b,dtype=np.float32)
        self.calls+=1
        result=self.expr.matmul(a,b).read()
        return np.asarray(result,dtype=np.float32).reshape(a.shape[0],b.shape[1])

class TVMMatmul:
    def __init__(self):
        import tvm
        from tvm import te
        self.tvm=tvm;self.te=te;self.calls=0
        self.dev=tvm.cpu(0)
    @functools.lru_cache(maxsize=96)
    def compile(self,m,k,n):
        tvm,te=self.tvm,self.te
        a=te.placeholder((m,k),name="a",dtype="float32")
        b=te.placeholder((k,n),name="b",dtype="float32")
        r=te.reduce_axis((0,k),name="r")
        c=te.compute((m,n),lambda i,j:te.sum(a[i,r]*b[r,j],axis=r),name="c")
        mod=te.create_prim_func([a,b,c])
        # Use the native TVM compiler rather than NumPy/ONNX as a fallback.
        if hasattr(tvm,"build"):
            return tvm.build(mod,target=tvm.target.Target("llvm"))
        return tvm.compile(mod,target=tvm.target.Target("llvm"))
    def __call__(self,a,b):
        a=np.ascontiguousarray(a,dtype=np.float32)
        b=np.ascontiguousarray(b,dtype=np.float32)
        m,k=a.shape;kb,n=b.shape
        assert k==kb
        tvm=self.tvm;fn=self.compile(m,k,n)
        if hasattr(tvm,"nd"):
            ar=lambda x:tvm.nd.array(x,self.dev)
            out=tvm.nd.empty((m,n),device=self.dev)
        else:
            ar=lambda x:tvm.runtime.tensor(x,device=self.dev)
            out=tvm.runtime.empty((m,n),dtype="float32",device=self.dev)
        fn(ar(a),ar(b),out)
        self.calls+=1
        return out.numpy()

def rms(x,w,eps):
    return x*(1.0/np.sqrt(np.mean(x*x,axis=-1,keepdims=True)+eps))*w

class Layer:
    def __init__(self,d,mm):
        self.d=d;self.mm=mm
    def run(self,unused,i):
        d=self.d;mm=self.mm;H,K,L=d.h,d.kv,d.hd
        x=i["x"];t=len(x)
        z=rms(x,i["attn_norm"],d.eps)
        def rotary(a):
            a=a.reshape(t,-1,L)
            return a*i["cos"]+np.concatenate([-a[:,:,L//2:],a[:,:,:L//2]],axis=-1)*i["sin"]
        q=rms(mm(z,i["q"]).reshape(t,H,L),i["q_norm"],d.eps)
        k=rms(mm(z,i["k"]).reshape(t,K,L),i["k_norm"],d.eps)
        v=mm(z,i["v"]).reshape(t,K,L).transpose(1,0,2)
        q=rotary(q).transpose(1,0,2)
        k=rotary(k).transpose(1,0,2)
        nk=np.concatenate([i["past_k"],k],axis=1)
        nv=np.concatenate([i["past_v"],v],axis=1)
        contexts=[]
        for h in range(H):
            g=h//(H//K)
            score=mm(q[h],nk[g].T)*np.float32(L**-0.5)+i["mask"]
            prob=np.exp(score-np.max(score,axis=-1,keepdims=True))
            prob/=np.sum(prob,axis=-1,keepdims=True)
            contexts.append(mm(prob,nv[g]))
        ctx=np.stack(contexts,axis=1).reshape(t,H*L)
        res=x+mm(ctx,i["o"])
        z=rms(res,i["ffn_norm"],d.eps)
        gate=mm(z,i["gate"])
        silu=gate/(1+np.exp(-np.clip(gate,-80,80)))
        y=res+mm(silu*mm(z,i["up"]),i["down"])
        return [np.ascontiguousarray(y,dtype=np.float32),nk,nv]

class Head:
    def __init__(self,d,mm):self.d=d;self.mm=mm
    def run(self,unused,i):
        x=rms(i["x"],i["norm"],self.d.eps)
        # Bound temporary copies when projecting to the very large vocabulary.
        w=i["out"]
        return [np.concatenate([self.mm(x,w[:,j:j+4096]) for j in range(0,w.shape[1],4096)],axis=1)]

class FullDecoder(Decoder):
    def __init__(self,path,backend):
        self.mm={"mnn":MNNMatmul,"tvm":TVMMatmul}[backend]()
        # Validate the real runtime against independent NumPy before loading weights.
        rng=np.random.default_rng(23)
        a=rng.normal(size=(3,32)).astype(np.float32)
        b=rng.normal(size=(32,7)).astype(np.float32)
        np.testing.assert_allclose(self.mm(a,b),a@b,rtol=1e-4,atol=2e-4)
        super().__init__(path)
    def make_layer(self,threads):return Layer(self,self.mm)
    def make_head(self,threads):return Head(self,self.mm)
    def forward(self,x):
        prev=self.mm.calls
        result=super().forward(x)
        if self.mm.calls<=prev:raise RuntimeError("Selected backend was not executed")
        print("backend matmul calls:",self.mm.calls,flush=True)
        return result

if __name__=="__main__":
    backend=os.environ["R2T2_DECODER_BACKEND"]
    main(lambda path:FullDecoder(path,backend))
