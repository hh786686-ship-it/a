"""Lossless Q3_K block decomposition. No replacement model or requantization."""
import numpy as np

def unpack_q3k(raw):
    b=np.asarray(raw,dtype=np.uint8).reshape(-1,110)
    # A 256-weight block holds 32 high-mask bytes, 64 low-bit bytes,
    # 12 packed signed six-bit scales, and an IEEE FP16 superblock scale.
    n=b.shape[0]
    lo=b[:,32:96].reshape(n,2,1,32)
    lo=(lo >> np.array([0,2,4,6],np.uint8).reshape(1,1,4,1)).reshape(n,256)&3
    hi=(b[:,:32].reshape(n,1,32)>>np.arange(8,dtype=np.uint8).reshape(1,8,1)).reshape(n,256)&1
    q=(lo.astype(np.int8)-4*(1-hi.astype(np.int8))).reshape(n*16,16)
    p=b[:,96:108]
    low=(p[:,:8].reshape(n,1,8)>>np.array([0,4],np.uint8).reshape(1,2,1)).reshape(n,16)&15
    high=(p[:,8:].reshape(n,1,4)>>np.array([0,2,4,6],np.uint8).reshape(1,4,1)).reshape(n,16)&3
    sub=(low|(high<<4)).astype(np.int16)-32
    d=np.ascontiguousarray(b[:,108:110]).view("<f2").astype(np.float32)
    scales=(d*sub.astype(np.float32)).reshape(-1)
    return q,scales

def q3k_matmul(x,raw,rows,cols):
    if cols%256: raise ValueError("Q3_K rows must be 256 aligned")
    q,s=unpack_q3k(raw)
    g=cols//16
    q=q.reshape(rows,g,16)
    s=s.reshape(rows,g)
    return np.einsum("bgi,ogi,og->bo",x.reshape(-1,g,16),q.astype(np.float32),s)

def sample():
    rng=np.random.default_rng(42)
    raw=rng.integers(0,256,size=(6,110),dtype=np.uint8)
    raw[:,108:110]=np.array([.025,-.03125,.002,.04,.015,-.05],dtype="<f2").view(np.uint8).reshape(-1,2)
    return raw, rng.normal(size=(2,512)).astype(np.float32),3,512
