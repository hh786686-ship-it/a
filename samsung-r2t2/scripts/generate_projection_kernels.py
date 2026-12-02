#!/usr/bin/env python3
"""Produce a tiny ONNX Gemm and a TVM-compiled standalone ARM C kernel.
No learned tensors are embedded. TVM is only required at build time.
"""
import pathlib,re,sys
import onnx
from onnx import helper as h, TensorProto as T
import tvm
from tvm.script import ir as I
from tvm.script import tirx as S
out=pathlib.Path(sys.argv[1])
out.mkdir(parents=True,exist_ok=True)
model=h.make_model(h.make_graph(
    [h.make_node("Gemm",["a","b"],["y"],transB=1)],
    "projection",[h.make_tensor_value_info("a",T.FLOAT,["M","K"]),
                  h.make_tensor_value_info("b",T.FLOAT,["N","K"])],
    [h.make_tensor_value_info("y",T.FLOAT,["M","N"])]),
    opset_imports=[h.make_opsetid("",17)],ir_version=9)
onnx.checker.check_model(model)
(out/"lc_gemm_model.h").write_text("static const unsigned char lc_gemm_model[]={"+",".join(map(str,model.SerializeToString()))+"};\n")
@I.ir_module
class Module:
    @S.prim_func
    def main(A:S.Buffer((1,),"float32"),B:S.Buffer((1,),"float32"),C:S.Buffer((1,),"float32")):
        Module.lc_tvm_core(A.data,B.data,C.data,1,1,1)
    @S.prim_func(private=True)
    def lc_tvm_core(a:S.handle("float32"),b:S.handle("float32"),c:S.handle("float32"),m:S.int32,n:S.int32,k:S.int32):
        A=S.decl_buffer((m,k),"float32",data=a)
        B=S.decl_buffer((n,k),"float32",data=b)
        C=S.decl_buffer((m,n),"float32",data=c)
        for i,j in S.grid(m,n):
            C[i,j]=S.float32(0)
            for r in range(k):
                C[i,j]=C[i,j]+A[i,r]*B[j,r]
built=tvm.tirx.build(Module,target="c")
source=built.inspect_source()
# The generated private subroutine has no TVM packed ABI or runtime calls.
# Preserve its compiler-generated body; reject unexpected codegen rather than
# silently substituting a handwritten kernel.
match=re.search(r'(?:static\s+)?(?:void|int32_t|int)\s+lc_tvm_core\s*\([^;{}]*\)\s*\{',source)
if not match: raise RuntimeError("TVM private C kernel not found:\n"+source)
start=match.start();end=match.end();depth=1
while depth and end<len(source):
    depth+=(source[end]=="{")-(source[end]=="}");end+=1
assert depth==0
core=source[start:end]
if "TVMBackend" in core or "__tvm_ffi" in core:raise RuntimeError("Kernel requires TVM runtime")
(out/"lc_tvm_kernel.c").write_text("#include <stdint.h>\n#include <stddef.h>\n#include <math.h>\n"+core+"\nint lc_tvm_mm(const float*a,const float*b,float*c,int m,int n,int k){lc_tvm_core((float*)a,(float*)b,c,m,n,k);return 0;}\n")
# Exercise compiled C with asymmetric shape to detect an ABI/order mistake.
import subprocess,ctypes
import numpy as np
subprocess.run(["cc","-O3","-shared","-fPIC",str(out/"lc_tvm_kernel.c"),"-o",str(out/"tvm_host.so")],check=True)
lib=ctypes.CDLL(str((out/"tvm_host.so").resolve()))
fn=lib.lc_tvm_mm
P=ctypes.POINTER(ctypes.c_float)
fn.argtypes=[P,P,P,ctypes.c_int,ctypes.c_int,ctypes.c_int]
a=np.arange(15,dtype=np.float32).reshape(3,5)
b=np.arange(10,dtype=np.float32).reshape(2,5)
c=np.empty((3,2),np.float32)
assert fn(a.ctypes.data_as(P),b.ctypes.data_as(P),c.ctypes.data_as(P),3,2,5)==0
np.testing.assert_allclose(c,a@b.T)
print("TVM generated standalone kernel validated")
