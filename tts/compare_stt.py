"""Whisper (Echo Core, /api/stt) vs Parakeet (here) on the owner's read-aloud recordings with known text."""
import json, os, re, statistics, sys, time
from pathlib import Path
os.environ.setdefault("HF_HOME", str(Path.home() / "Echo/models/hf")); os.environ.setdefault("HF_HUB_OFFLINE", "1")
import urllib.request, numpy as np, mlx.core as mx
from mlx_audio.stt import load
from mlx_audio.stt.utils import load_audio

R = Path("/Volumes/External storage/EchoPersona-Data")
NUM = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven", "8": "eight",
       "9": "nine", "10": "ten", "12": "twelve", "144": "one hundred forty four"}
def words(t):
    t = t.lower().replace("’", "'"); t = re.sub(r"\b\d+\b", lambda m: NUM.get(m.group(0), m.group(0)), t)
    return re.findall(r"[a-z']+", re.sub(r"-", " ", t))
def wer(ref, hyp):
    r, h = words(ref), words(hyp); d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1])); prev, d[j] = d[j], cur
    return d[len(h)], len(r)

takes = []
prompts = {p["id"]: p for p in json.load(open(Path.home() / "Echo/collector-android/app/src/main/assets/prompts.json"))}
for q in R.glob("derived/voice/qc-v1/*/take-*.json"):
    j = json.loads(q.read_text())
    p = prompts.get(j.get("prompt_id"))
    if j.get("status") != "kept" or not p or not p["read"]: continue
    src = R / j["source"] if "source" in j else R / "raw/voice" / j["session"] / f"{j['take']}.wav"
    if src.exists(): takes.append((src, p["text"]))
takes = sorted(takes)[: int(sys.argv[1]) if len(sys.argv) > 1 else 999]
print(f"{len(takes)} recordings with known text")

model = load("mlx-community/parakeet-tdt-0.6b-v2")
model.generate(mx.array(np.zeros(16000, np.float32)))          # warm up
res = {"whisper": [0, 0, []], "parakeet": [0, 0, []]}
diffs = []
for src, ref in takes:
    data = src.read_bytes()
    t = time.perf_counter()
    hw = json.loads(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8765/api/stt", data=data, method="POST"), timeout=120).read())["text"]
    res["whisper"][2].append(time.perf_counter() - t)
    t = time.perf_counter(); hp = model.generate(load_audio(str(src), 16000)).text.strip()
    res["parakeet"][2].append(time.perf_counter() - t)
    for k, h in (("whisper", hw), ("parakeet", hp)):
        e, n = wer(ref, h); res[k][0] += e; res[k][1] += n
    if words(hw) != words(hp): diffs.append((ref, hw, hp))
for k, (e, n, ts) in res.items():
    print(f"{k:9s} word error rate {100 * e / n:5.2f}%  ({e} wrong of {n} words) | median {statistics.median(ts):.2f}s per clip, max {max(ts):.2f}s")
print(f"\n{len(diffs)} clips where they differ, e.g.:")
for ref, hw, hp in diffs[:6]:
    print(f"  read:     {ref}\n  whisper:  {hw}\n  parakeet: {hp}\n")
