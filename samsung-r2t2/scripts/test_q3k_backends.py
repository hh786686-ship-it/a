"""Run independent arithmetic tests of exact Q3 blocks; not full ASR."""
import sys
import pathlib
import numpy as np
from q3k_exact import unpack_q3k,q3k_matmul,sample

raw,x,rows,cols=sample()
q,s=unpack_q3k(raw)
from gguf import quants,GGMLQuantizationType
reference=quants.dequantize(raw,GGMLQuantizationType.Q3_K).reshape(rows,cols)
np.testing.assert_array_equal((q.astype(np.float32)*s[:,None]).reshape(rows,cols),reference)
expected=x@reference.T
np.testing.assert_allclose(q3k_matmul(x,raw,rows,cols),expected,rtol=2e-5,atol=2e-4)
print("GGML reference: all dequantized weights identical")

def onnx_test():
    import onnx
    import onnxruntime as ort
    from onnx import helper as h,TensorProto as T,numpy_helper as nh
    g=cols//16
    # Exact grouped integer codes and FP32 scales. Standard ONNX operators.
    # This reference materializes weights; it is NOT an efficient fused decoder.
    init=[nh.from_array(q.reshape(rows,g,16),"codes"),nh.from_array(s.reshape(rows,g,1),"scale"),nh.from_array(np.array([rows,cols],np.int64),"shape")]
    nodes=[h.make_node("Cast",["codes"],["float_codes"],to=T.FLOAT),
           h.make_node("Mul",["float_codes","scale"],["weights"]),
           h.make_node("Reshape",["weights","shape"],["matrix"]),
           h.make_node("Transpose",["matrix"],["transposed"],perm=[1,0]),
           h.make_node("MatMul",["x","transposed"],["y"])]
    graph=h.make_graph(nodes,"Q3KExactReference",[h.make_tensor_value_info("x",T.FLOAT,[None,cols])],[h.make_tensor_value_info("y",T.FLOAT,[None,rows])],initializer=init)
    model=h.make_model(graph,opset_imports=[h.make_opsetid("",17)],ir_version=9)
    onnx.checker.check_model(model)
    sess=ort.InferenceSession(model.SerializeToString(),providers=["CPUExecutionProvider"])
    np.testing.assert_allclose(sess.run(None,{"x":x})[0],expected,rtol=2e-5,atol=2e-4)
    print("ONNX exact Q3 arithmetic PASS")

def tvm_test():
    import tvm
    from tvm import te
    # Grouped fused reduction over original integer codes and FP32 scales.
    a=te.placeholder((2,cols),name="a",dtype="float32")
    b=te.placeholder((rows,cols),name="codes",dtype="int8")
    sc=te.placeholder((rows,cols//16),name="scales",dtype="float32")
    k=te.reduce_axis((0,cols),name="k")
    out=te.compute((2,rows),lambda i,j:te.sum(a[i,k]*b[j,k].astype("float32")*sc[j,k//16],axis=k),name="out")
    mod=te.create_prim_func([a,b,sc,out])
    target=tvm.target.Target("llvm")
    if hasattr(tvm,"build"):
        fn=tvm.build(mod,target=target)
    else:
        fn=tvm.compile(mod,target=target)
    dev=tvm.cpu(0)
    if hasattr(tvm,"nd"):
        arr=lambda v:tvm.nd.array(v,dev)
        result=tvm.nd.empty((2,rows),device=dev)
    else:
        arr=lambda v:tvm.runtime.tensor(v,device=dev)
        result=tvm.runtime.empty((2,rows),dtype="float32",device=dev)
    fn(arr(x),arr(q.reshape(rows,cols)),arr(s.reshape(rows,cols//16)),result)
    np.testing.assert_allclose(result.numpy(),expected,rtol=2e-5,atol=2e-4)
    print("TVM exact Q3 grouped matmul PASS")

def mnn_test():
    import io,importlib.util
    root=pathlib.Path(sys.argv[2])
    sys.path.insert(0,str(root/"transformers/llm/export"))
    from utils.mnn_utils import repack_low_bits,write_quant_parameters
    # MNN uses unsigned indexes into its signed weight map.
    codes=(q.astype(np.int16)+4).astype(np.uint8)
    encoded=repack_low_bits(codes,3,16)
    bits=np.unpackbits(encoded,axis=1).reshape(-1,16,3)
    decoded=(bits@np.array([4,2,1],np.uint8)).astype(np.int8)-4
    np.testing.assert_array_equal(decoded,q)
    buf=io.BytesIO()
    conv,header,end=write_quant_parameters(3,False,buf,cols,rows,encoded,s,0,scale_bit=32)
    assert conv["quanParameter"]["scaleStorage"]=="FP32"
    data=buf.getvalue()
    np.testing.assert_array_equal(np.frombuffer(data[header+encoded.nbytes:],dtype="<f4"),s)
    print("MNN Q3 codes and FP32 scales preserved; runtime support not established")

if __name__=="__main__":
    {"onnx":onnx_test,"tvm":tvm_test,"mnn":mnn_test}[sys.argv[1]]()
