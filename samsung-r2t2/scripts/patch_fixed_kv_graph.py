#!/usr/bin/env python3
"""Opt-in fixed KV graph extent for the small, bounded R2T2 context.
The existing llama.cpp mask still excludes unused/future cells."""
import pathlib,sys
p=pathlib.Path(sys.argv[1])/"src/llama-kv-cache.cpp"
s=p.read_text()
anchor="    const uint32_t n_pad_cur = std::max(n_pad, 256u);"
assert s.count(anchor)==1
s=s.replace(anchor,"""    const char* fixed=std::getenv("LIVECHINESE_FIXED_KV_GRAPH");
    const uint32_t n_pad_cur = fixed&&*fixed=='1' ? std::max(n_pad,get_size()) : std::max(n_pad,256u);""")
p.write_text("#include <cstdlib>\n"+s)
