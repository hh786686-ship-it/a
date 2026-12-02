#!/usr/bin/env python3
"""Three Apache-2.0 AISHELL-1 benchmark excerpts, not a model."""
import json, pathlib, subprocess, tarfile, tempfile, wave
from benchmark_natural_mandarin import download
from benchmark_q3_transcript import normalize
out=pathlib.Path("assets/r2t2_metadata")
out.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as tmp:
    d=pathlib.Path(tmp)
    download("transcript/aishell_transcript_v0.8.txt",d/"labels")
    labels=dict(line.split(maxsplit=1) for line in (d/"labels").read_text().splitlines() if len(line.split(maxsplit=1))==2)
    manifest=[]
    for speaker in ("S0002","S0003","S0004"):
        arc=d/(speaker+".tar.gz")
        download("wav/"+arc.name,arc)
        choices=[]
        with tarfile.open(arc,"r:gz") as t:
            for m in t:
                name=pathlib.PurePosixPath(m.name)
                if not m.isfile() or name.suffix.lower()!=".wav" or name.stem not in labels or m.size>220000:continue
                wav=d/(name.stem+".wav")
                wav.write_bytes(t.extractfile(m).read())
                with wave.open(str(wav)) as f:duration=f.getnframes()/f.getframerate()
                ref=normalize(labels[name.stem])
                if (4.0<=duration<=6.0 if speaker=="S0004" else 1.5<=duration<=3.3) and 5<=len(ref)<=25:choices.append((duration,name.stem,wav,ref))
        if not choices:raise RuntimeError("Missing short benchmark audio for "+speaker)
        duration,utt,wav,ref=min(choices,key=lambda c:(c[0],c[1]))
        name="calibration"+str(len(manifest)+1)+".pcm"
        subprocess.run(["ffmpeg","-v","error","-y","-i",str(wav),"-ar","16000","-ac","1","-f","s16le",str(out/name)],check=True)
        manifest.append({"file":name,"expected":ref,"source":utt,"seconds":duration})
    (out/"calibration.json").write_text(json.dumps(manifest,ensure_ascii=False),encoding="utf8")
    (out/"calibration-NOTICE.txt").write_text("Three excerpts from AISHELL-1 (OpenSLR 33), Beijing Shell Shell Technology Co., Ltd. Apache License 2.0. Resampled/converted to mono PCM16 for offline recognition evaluation only. Source: https://openslr.org/33/ ; Hui Bu et al., AISHELL-1: An Open-Source Mandarin Speech Corpus and A Speech Recognition Baseline (2017).",encoding="utf8")
    (out/"calibration-LICENSE.txt").write_text(pathlib.Path("/usr/share/common-licenses/Apache-2.0").read_text(),encoding="utf8")
    print(json.dumps(manifest,ensure_ascii=False))
