from pathlib import Path
import sys
p=Path(sys.argv[1])/"tools/mtmd/mtmd.cpp"
s=p.read_text()
# Dedicated prototype only: output plain causal encoder rows, no Voxtral text mixing.
a=s.index("int32_t mtmd_audio_stream_voxtral_rt::step(llama_token last_token) {")
b=s.index("\n//\n// LFM3-Audio",a)
s=s[:a]+'''int32_t mtmd_audio_stream_voxtral_rt::step(llama_token last_token) {
    (void)last_token;
    const bool force=pending_flush;
    pending_flush=false;
    n_rows_done=n_rows;
    mtmd_audio_stream_compute_mel(this,force);
    if(!mtmd_audio_stream_encode(this,force))return -2;
    if(embd_off>=1024){
        embd.erase(embd.begin(),embd.begin()+embd_off*n_embd);
        embd_off=0;
    }
    const int64_t available=(int64_t)(embd.size()/n_embd)-embd_off;
    out.clear();
    if(!available)return ended?-1:0;
    const int64_t count=std::min<int64_t>(available,16);
    const float* data=embd.data()+embd_off*n_embd;
    out.assign(data,data+count*n_embd);
    embd_off+=count;n_rows+=count;
    return (int32_t)count;
}
'''+s[b:]
p.write_text(s)
