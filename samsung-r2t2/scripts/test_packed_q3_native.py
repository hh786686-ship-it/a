#!/usr/bin/env python3
"""Independent GGML reference comparison, no model download required."""
import ctypes,pathlib,subprocess,tempfile,platform
import numpy as np
from gguf import quants,GGMLQuantizationType
root=pathlib.Path(__file__).resolve().parent.parent/"native_llama"
with tempfile.TemporaryDirectory() as d:
    d=pathlib.Path(d)
    (d/"test.cpp").write_text('#include "packed_q3.h"\nextern "C" float test(const uint8_t*p,const float*x,int k){return lc_q3::dot(p,x,k);}\nextern "C" void tile4(const uint8_t*p,const float*x,float*y,int k){lc_q3::dot4(p,k/256*110,x,k,y);}\n#include <vector>\nextern "C" float sdot(const uint8_t*p,const float*x,int k){std::vector<lc_q3::Activation16> a(k/16);lc_q3::quantize(x,a.data(),k);return lc_q3::dot_sdot(p,a.data(),k);}\nextern "C" void panel(const uint8_t*p,const float*x,float*y,int k,int m){lc_q3::panel_dot(p,x,y,k,m,1);}\nextern "C" float repacked(const uint8_t*p,const float*x,int k){std::vector<lc_q3::RepackedBlock> b(k/256);lc_q3::repack(p,b.data(),k/256);return lc_q3::repacked_dot(b.data(),x,k);}\n')
    arch=["-march=armv8.2-a+dotprod"] if platform.machine()=="aarch64" else []
    subprocess.run(["c++",*arch,"-std=c++17","-O3","-shared","-fPIC","-I",str(root),str(d/"test.cpp"),"-o",str(d/"test.so")],check=True)
    lib=ctypes.CDLL(str(d/"test.so"))
    fn=lib.test;U=ctypes.POINTER(ctypes.c_uint8);F=ctypes.POINTER(ctypes.c_float)
    fn.argtypes=[U,F,ctypes.c_int];fn.restype=ctypes.c_float
    rp=lib.repacked;rp.argtypes=[U,F,ctypes.c_int];rp.restype=ctypes.c_float
    sd=lib.sdot;sd.argtypes=[U,F,ctypes.c_int];sd.restype=ctypes.c_float
    panel=lib.panel;panel.argtypes=[U,F,F,ctypes.c_int,ctypes.c_int];panel.restype=None
    tile=lib.tile4;tile.argtypes=[U,F,F,ctypes.c_int];tile.restype=None
    rng=np.random.default_rng(7)
    for k in (256,512,2048,6144):
        for _ in range(20):
            raw=rng.integers(0,256,size=(k//256,110),dtype=np.uint8)
            raw[:,108:110]=rng.uniform(-.05,.05,k//256).astype("<f2").view(np.uint8).reshape(-1,2)
            x=rng.normal(size=k).astype(np.float32)
            ref=quants.dequantize(raw,GGMLQuantizationType.Q3_K).reshape(-1)
            got=fn(raw.ctypes.data_as(U),x.ctypes.data_as(F),k)
            np.testing.assert_allclose(got,np.dot(ref,x),rtol=2e-5,atol=3e-3)
            np.testing.assert_allclose(rp(raw.ctypes.data_as(U),x.ctypes.data_as(F),k),got,rtol=2e-5,atol=3e-3)
            xx=rng.normal(size=(4,k)).astype(np.float32);yy=np.empty(4,np.float32)
            panel(raw.ctypes.data_as(U),xx.ctypes.data_as(F),yy.ctypes.data_as(F),k,4)
            np.testing.assert_allclose(yy,xx@ref,rtol=2e-5,atol=3e-3)
            a=x.reshape(-1,16);s=np.max(np.abs(a),axis=1,keepdims=True)/127
            reconstructed=(np.rint(a/np.maximum(s,1e-30))*s).reshape(-1)
            np.testing.assert_allclose(sd(raw.ctypes.data_as(U),x.ctypes.data_as(F),k),np.dot(ref,reconstructed),rtol=2e-5,atol=3e-3)
    for k in (256,512,2048,6144):
        raw=rng.integers(0,256,size=(4,k//256,110),dtype=np.uint8)
        raw[:,:,108:110]=rng.uniform(-.05,.05,(4,k//256)).astype('<f2').view(np.uint8).reshape(4,k//256,2)
        x=rng.normal(size=k).astype(np.float32);y=np.empty(4,np.float32)
        tile(raw.ctypes.data_as(U),x.ctypes.data_as(F),y.ctypes.data_as(F),k)
        ref=quants.dequantize(raw,GGMLQuantizationType.Q3_K).reshape(4,k)
        np.testing.assert_allclose(y,ref@x,rtol=2e-5,atol=3e-3)
    print("80 direct packed-Q3 dot products and four-row tiles match GGML reference")
