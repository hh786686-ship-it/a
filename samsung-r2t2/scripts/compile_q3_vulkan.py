#!/usr/bin/env python3
"""Compile all supported workgroup candidates and generate embedded SPIR-V."""
import pathlib, struct, subprocess, sys, tempfile
shader=pathlib.Path(sys.argv[1])
header=pathlib.Path(sys.argv[2])
header.parent.mkdir(parents=True,exist_ok=True)
lines=["#pragma once","#include <cstdint>"]
with tempfile.TemporaryDirectory() as d:
    for wg in (32,64,128):
        spv=pathlib.Path(d)/f"q3-{wg}.spv"
        subprocess.run(["glslc","--target-env=vulkan1.0","-O",f"-DLC_WG={wg}",str(shader),"-o",str(spv)],check=True)
        subprocess.run(["spirv-val","--target-env","vulkan1.0",str(spv)],check=True)
        b=spv.read_bytes()
        words=struct.unpack("<"+"I"*(len(b)//4),b)
        lines.append(f"static const uint32_t lc_q3_spv_{wg}[]={{"+",".join(map(str,words))+"};")
header.write_text("\n".join(lines)+"\n")
