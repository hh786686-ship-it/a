#!/usr/bin/env python3
"""Independent GGML reference comparison, no model download required."""
import ctypes,pathlib,subprocess,tempfile
import numpy as np
from gguf import quants,GGMLQuantizationType
root=pathlib.Path(__file__).resolve().parent.parent/"native_llama"
with tempfile.TemporaryDirectory() as d:
    d=pathlib.Path(d)
    (d/"test.cpp").write_text('#include "packed_q3.h"\nextern "C" float test(const uint8_t*p,const float*x,int k){return lc_q3::dot(p,x,k);}\n')
    subprocess.run(["c++","-std=c++17","-O3","-shared","-fPIC","-I",str(root),str(d/"test.cpp"),"-o",str(d/"test.so")],check=True)
    lib=ctypes.CDLL(str(d/"test.so"))
    fn=lib.test;U=ctypes.POINTER(ctypes.c_uint8);F=ctypes.POINTER(ctypes.c_float)
    fn.argtypes=[U,F,ctypes.c_int];fn.restype=ctypes.c_float
    rng=np.random.default_rng(7)
    for k in (256,512,2048,6144):
        for _ in range(20):
            raw=rng.integers(0,256,size=(k//256,110),dtype=np.uint8)
            raw[:,108:110]=rng.uniform(-.05,.05,k//256).astype("<f2").view(np.uint8).reshape(-1,2)
            x=rng.normal(size=k).astype(np.float32)
            ref=quants.dequantize(raw,GGMLQuantizationType.Q3_K).reshape(-1)
            got=fn(raw.ctypes.data_as(U),x.ctypes.data_as(F),k)
            np.testing.assert_allclose(got,np.dot(ref,x),rtol=2e-5,atol=3e-3)
    print("80 direct packed-Q3 dot products match GGML reference")
