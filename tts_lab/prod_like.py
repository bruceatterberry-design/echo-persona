"""Production-like speed check: streaming generation, idle machine, the way tts/service.py runs it (0.6B: quantised to 8-bit at load; 1.7B: pre-quantised 8-bit)."""
import gc, json, sys, time
from pathlib import Path
import numpy as np, mlx.core as mx, mlx.nn as nn
from huggingface_hub import snapshot_download
from mlx_audio.tts.utils import load_model
from mlx_audio.utils import load_audio
REFS = Path("/Volumes/External storage/EchoPersona-Data/derived/voice/refs-v1"); meta = json.loads((REFS / "refs.json").read_text())["storytelling"]
S = ["Good morning. I saw the cats were up early, so I let the coffee brew a little stronger.", "Did you get a chance to look at the weather for Saturday, or should I check?", "It's late. Get some rest. I'll be right here if you need me."]
name, repo, quant = sys.argv[1], sys.argv[2], sys.argv[3] == "quant"
m = load_model(Path(snapshot_download(repo)))
if quant:
    nn.quantize(m.talker, group_size=64, bits=8); gc.collect(); mx.clear_cache()
ref = load_audio(str(REFS / "ref-storytelling.wav"), sample_rate=m.sample_rate); rows = []
for s in S + S[:1]:
    t = time.time(); first = None; n = 0
    for r in m.generate(text=s, ref_audio=ref, ref_text=meta["text"], lang_code="en", split_pattern="\n", stream=True, streaming_interval=0.8):
        if first is None: first = time.time() - t
        n += len(np.array(r.audio)); sr = r.sample_rate
    wall = time.time() - t; secs = n / sr; rows.append((round(first, 2), round(secs / wall, 2)))
print(name, "first-sound s / speed vs real time (>1 = faster than speech):", rows, "peak GB", round(mx.get_peak_memory() / 1e9, 2))
