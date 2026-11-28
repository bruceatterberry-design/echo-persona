"""Build Echo's Vui voice from OWNER's own studio recordings (2026-11-19: "Only use my voice please").

Vui clones a voice from a few reference clips, each with its EXACT text (the model card: the transcript must match the audio word for word, 30 s or more is best).
So: take the voice studio's read-aloud takes of the owner (raw/voice/*/take-*.meta.json: the prompt he read + the recording), keep only takes where the speech
recogniser hears the prompt text (>= 97 % of the words, so a slip of the tongue never goes into the voice), pick a varied handful (conversational, storytelling,
calm, enthusiastic, questions: 5-12 s each, about 40 s in all), encode them with Vui's codec and save them for the service.

    cd ~/Echo/tts_vui && uv run --frozen python make_voice.py [--name owner] [--seconds 40]
Output: ~/Echo/models/vui-voices/<name>/voice.json (texts, take ids) + codes.pt. Nothing leaves the Mac; the recordings are only read.
"""
from __future__ import annotations

import argparse
import glob
import json
import re
import urllib.request
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
import torchaudio

RAW = Path("/Volumes/External storage/EchoPersona-Data/raw/voice")
OUT = Path.home() / "Echo" / "models" / "vui-voices"
STT = "http://127.0.0.1:8767/transcribe"
CATEGORIES = ["conversational", "storytelling", "calm", "enthusiastic", "questions", "conversational", "storytelling"]


def words(t: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", t.lower())


def heard(wav16: np.ndarray) -> str:
    req = urllib.request.Request(STT, data=wav16.astype("<f4").tobytes(), method="POST", headers={"Content-Type": "application/octet-stream"})
    return json.loads(urllib.request.urlopen(req, timeout=60).read())["text"]


def match(a: list[str], b: list[str]) -> float:
    """Share of the prompt's words heard in order (a simple edit-distance match)."""
    n, m = len(a), len(b)
    d = list(range(m + 1))
    for i in range(1, n + 1):
        prev, d[0] = d[0], i
        for j in range(1, m + 1):
            cur = d[j]
            d[j] = min(d[j] + 1, d[j - 1] + 1, prev + (a[i - 1] != b[j - 1]))
            prev = cur
    return 1 - d[m] / max(1, n)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="owner")
    ap.add_argument("--seconds", type=float, default=40.0)
    a = ap.parse_args()
    cands = []
    for mf in sorted(glob.glob(str(RAW / "*" / "take-*.meta.json"))):
        m = json.load(open(mf))
        wav = mf.replace(".meta.json", ".wav")
        if not m.get("read_aloud") or m.get("category") not in CATEGORIES or not Path(wav).is_file():
            continue
        data, sr = sf.read(wav, dtype="float32")
        data = data.mean(axis=1) if data.ndim > 1 else data
        dur = len(data) / sr
        if 5.0 <= dur <= 12.0:
            cands.append((m, wav, data, sr, dur))
    print(f"{len(cands)} candidate takes of the right length")
    chosen, total, seen_prompts = [], 0.0, set()
    for cat in CATEGORIES:                                   # a varied handful: one from each kind in turn
        if total >= a.seconds:
            break
        for m, wav, data, sr, dur in cands:
            if m["category"] != cat or m["prompt_id"] in seen_prompts or any(c[0]["take"] == m["take"] and c[0]["session"] == m["session"] for c in chosen):
                continue
            t16 = torchaudio.functional.resample(torch.from_numpy(data), sr, 16000).numpy()
            ok = match(words(m["prompt_text"]), words(heard(t16)))
            if ok < 0.97:
                print(f"  skip {m['take']} ({cat}): the recogniser heard {ok:.0%} of the text")
                continue
            chosen.append((m, data, sr, dur)); seen_prompts.add(m["prompt_id"]); total += dur
            print(f"  take {m['take']} ({cat}, {dur:.1f}s, {ok:.0%}): {m['prompt_text'][:60]}")
            break
    if total < 25:
        raise SystemExit(f"only {total:.0f}s of verified takes: not enough to clone from")
    from vui.qwen_codec import QwenCodecEncoder
    enc = QwenCodecEncoder.from_pretrained().eval()
    segs = []
    for m, data, sr, dur in chosen:
        x = torchaudio.functional.resample(torch.from_numpy(data), sr, 24000)
        peak = float(x.abs().max())
        x = x / peak * 0.9 if peak > 0 else x                 # same loudness for every clip
        with torch.no_grad():
            codes = enc.encode(x.reshape(1, 1, -1))           # (1, 16, T)
        segs.append({"text": m["prompt_text"].strip(), "codes": codes[0].T.contiguous().long().cpu(), "take": f"{m['session']}/{m['take']}", "secs": round(dur, 2)})
        print(f"  encoded {m['take']}: {segs[-1]['codes'].shape[0]} frames")
    # the speaker "fingerprint": Vui re-injects it before every chunk it generates, which keeps the voice from drifting to someone else (found 2026-11-19: without it a
    # weather-report style sentence slid into a stranger's voice). Computed from the same takes, joined.
    from vui.qwen_spk_enc import QwenSpeakerEncoder
    ref24 = torch.cat([torchaudio.functional.resample(torch.from_numpy(c[1]), c[2], 24000) for c in chosen])
    spk = None
    for repo in ("mlx-community/Qwen3-TTS-12Hz-0.6B-Base-bf16", "Qwen/Qwen3-TTS-12Hz-0.6B-Base"):
        try:
            spk = QwenSpeakerEncoder.from_pretrained(repo).embed(ref24 / max(float(ref24.abs().max()), 1e-6) * 0.9)
            print(f"  speaker fingerprint made with {repo}: {tuple(spk.shape)}")
            break
        except Exception as e:  # noqa: BLE001
            print(f"  speaker encoder from {repo} failed: {type(e).__name__}: {str(e)[:120]}")
    d = OUT / a.name
    d.mkdir(parents=True, exist_ok=True)
    if spk is not None:
        torch.save(spk.detach().float().cpu(), d / "spk.pt")
    torch.save([s["codes"] for s in segs], d / "codes.pt")
    (d / "voice.json").write_text(json.dumps({"name": a.name, "who": "the owner (his own studio recordings)", "seconds": round(sum(s["secs"] for s in segs), 1),
                                              "segments": [{"text": s["text"], "take": s["take"], "secs": s["secs"]} for s in segs]}, indent=1))
    print(f"saved {len(segs)} segments, {sum(s['secs'] for s in segs):.0f}s, to {d}")


if __name__ == "__main__":
    main()
