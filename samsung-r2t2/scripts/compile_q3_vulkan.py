#!/usr/bin/env python3
"""Compile all supported workgroup candidates and generate embedded SPIR-V."""
import pathlib, struct, subprocess, sys, tempfile
shader=pathlib.Path(sys.argv[1])
header=pathlib.Path(sys.argv[2])
header.parent.mkdir(parents=True,exist_ok=True)
lines=["#pragma once","#include <cstdint>"]
with tempfile.TemporaryDirectory() as d:
    for key,wg,flags,target in [(32,32,[],"vulkan1.0"),(64,64,[],"vulkan1.0"),(128,128,[],"vulkan1.0"),(164,64,["-DLC_VECTOR=1"],"vulkan1.0"),(264,64,["-DLC_VECTOR=1","-DLC_SUBGROUP=1"],"vulkan1.1")]:
        spv=pathlib.Path(d)/f"q3-{key}.spv"
        subprocess.run(["glslc",f"--target-env={target}","-O",f"-DLC_WG={wg}",*flags,str(shader),"-o",str(spv)],check=True)
        subprocess.run(["spirv-val","--target-env",target,str(spv)],check=True)
        b=spv.read_bytes()
        words=struct.unpack("<"+"I"*(len(b)//4),b)
        lines.append(f"static const uint32_t lc_q3_spv_{key}[]={{"+",".join(map(str,words))+"};")
header.write_text("\n".join(lines)+"\n")
