"""Voice lab (Phase 5): identical sentences through candidate voices, with the owner's own reference recording. Writes wavs to out/<name>/NN.wav and metrics.json.
Isolated from production (own venv, nothing is installed into Echo's services). usage: .venv/bin/python bench.py <name> <hf-repo> [ref-name]"""
import gc, json, sys, time, wave
from pathlib import Path
import numpy as np
import mlx.core as mx
from huggingface_hub import snapshot_download
from mlx_audio.tts.utils import load_model
from mlx_audio.utils import load_audio

SENTENCES = [
 "Good morning. I saw the cats were up early, so I let the coffee brew a little stronger.",
 "Did you get a chance to look at the weather for Saturday, or should I check?",
 "Oh, that's wonderful news! I can't believe it actually worked on the first try.",
 "Hmm, I'm a little worried about that. Are you feeling alright?",
 "It's late. Get some rest. I'll be right here if you need me.",
 "That is the funniest thing I've heard all week. [laugh] I'm still smiling.",
 "Well, um, let me think about that for a second. [sigh] Okay, here's what I'd do.",
 "On Tuesday the third at four thirty in the afternoon, we leave for Riverside, Ohio.",
]
REFS = Path("/Volumes/External storage/EchoPersona-Data/derived/voice/refs-v1")
name, repo = sys.argv[1], sys.argv[2]; ref = sys.argv[3] if len(sys.argv) > 3 else "storytelling"
meta = json.loads((REFS / "refs.json").read_text()) if (REFS / "refs.json").exists() else {}
ref_text = (meta.get(ref) or {}).get("text", "")
out = Path("out") / name; out.mkdir(parents=True, exist_ok=True)
t0 = time.time(); model = load_model(Path(snapshot_download(repo))); load_s = time.time() - t0
turbo = "chatterbox" in repo.lower()
ref_audio = str(REFS / f"ref-{ref}.wav") if turbo else load_audio(str(REFS / f"ref-{ref}.wav"), sample_rate=model.sample_rate)
rows = []
for i, s in enumerate(SENTENCES):
    text = s if turbo else s.replace("[laugh]", "Ha ha.").replace("[sigh]", "Hmm.")
    kw = dict(text=text, ref_audio=ref_audio) if turbo else dict(text=text, ref_audio=ref_audio, ref_text=ref_text, lang_code="en", split_pattern="\n")
    t = time.time(); first = None; parts = []
    try:
        for r in model.generate(**kw):
            if first is None: first = time.time() - t
            parts.append(np.array(r.audio, dtype=np.float32)); rate = r.sample_rate
    except Exception as e:
        rows.append({"i": i, "error": f"{type(e).__name__}: {str(e)[:100]}"}); continue
    wall = time.time() - t; audio = np.concatenate(parts) if parts else np.zeros(1, np.float32); secs = len(audio) / rate
    with wave.open(str(out / f"{i + 1:02d}.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
    rows.append({"i": i, "audio_s": round(secs, 2), "wall_s": round(wall, 2), "rtf": round(wall / max(secs, 1e-6), 2), "first_chunk_s": round(first or 0, 2)})
    print(name, rows[-1], flush=True)
res = {"name": name, "repo": repo, "ref": ref, "load_s": round(load_s, 1), "peak_gb": round(mx.get_peak_memory() / 1e9, 2), "rows": rows}
(out / "metrics.json").write_text(json.dumps(res, indent=1)); print("DONE", name, res["peak_gb"], "GB peak")
