import importlib.util, json, struct, sys, urllib.request
from pathlib import Path
base='https://huggingface.co/x-square-robot/X2Streaming-ASR-4B-1009/resolve/main/'
def get(name): return json.load(urllib.request.urlopen(base+name,timeout=60))
cfg=get('config.json')
tok=get('tekken.json')
print('audio config',cfg['audio_config'])
print('text config',cfg['text_config'])
print('special tokens',tok['special_tokens'][32:34])
spec=importlib.util.spec_from_file_location('convert',Path(sys.argv[1])/'models/convert-voxtral4b-to-gguf.py')
mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
def read_range(a,b):
 req=urllib.request.Request(base+'model.safetensors',headers={'Range':f'bytes={a}-{b}'})
 with urllib.request.urlopen(req,timeout=90) as r:
  if r.status!=206: raise RuntimeError('Server did not honor range request')
  return r.read(b-a+1)
n=struct.unpack('<Q',read_range(0,7))[0]
if n>32*1024*1024: raise RuntimeError('Unexpected header size')
header=json.loads(read_range(8,7+n))
unknown=[k for k in header if k!='__metadata__' and mod.remap_name(k) is None and k!='language_model.lm_head.weight']
print('Unmapped tensors',unknown)
if unknown: raise RuntimeError('Converter requires additional mappings')
print('Metadata compatibility only; no numerical parity or Android performance verified')
