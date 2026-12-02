#!/usr/bin/env python3
"""Prototype Q3_K projection importer for MNN, requiring exact FP32 scales."""
import pathlib
import sys
import shutil
root=pathlib.Path(sys.argv[1])/"transformers/llm/export"
shutil.copyfile(pathlib.Path(__file__).with_name("q3k_exact.py"),root/"q3k_exact.py")
p=root/"gguf2mnn.py"
s=p.read_text()
anchor="    elif weight.tensor_type == constants.GGMLQuantizationType.Q4_K:"
assert s.count(anchor)==1
branch="""    elif weight.tensor_type == constants.GGMLQuantizationType.Q3_K:
        from q3k_exact import unpack_q3k
        if scale_bit != 32:
            raise ValueError("Exact Q3_K import requires FP32 scales (--scale_bit 32)")
        quant_bit = 3
        block_size = 16
        codes, weight_scale = unpack_q3k(weight.data)
        weight_main = repack_low_bits((codes.astype(numpy.int16)+4).astype(numpy.uint8), 3, 16)
        conv, header_len, mnn_weight_offset = write_quant_parameters(
            quant_bit, False, mnn_weight_file, ic, oc, weight_main, weight_scale,
            mnn_weight_offset, scale_bit=32)
"""
p.write_text(s.replace(anchor,branch+anchor))
print("MNN projection Q3 importer patched; full decoder and embedding import still unverified")
