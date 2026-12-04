from gguf import GGUFReader
import numpy as np
a={t.name:t for t in GGUFReader("x2-f16.gguf").tensors}
b={t.name:t for t in GGUFReader("x2-q3.gguf").tensors}
assert a.keys()==b.keys()
for k in a:
    assert list(a[k].shape)==list(b[k].shape),k
tag="x2.language_tag.weight"
assert b[tag].tensor_type.name=="F32"
assert np.array_equal(a[tag].data,b[tag].data)
assert any(t.tensor_type.name=="Q3_K" for t in b.values())
print("Quantized tensor inventory and exact language tag verified.")
