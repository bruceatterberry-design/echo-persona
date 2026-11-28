"""Watch the carport camera: motion -> what is it (person / cat / dog...) -> which zone -> log with the best picture.

Private and local: reads config/watch.json (login, gitignored) and config/watch_zones.json; frames stay on this Mac.
Runs in the separate detector environment:  .venv-watch/bin/python scripts/watch_camera.py [seconds] [--boxes]
(no seconds = keep running). --boxes also saves a copy of each picture with the detections drawn on it (for tuning).
Output: data/watch/events.jsonl (one line per event) and data/watch/snaps/*.jpg
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.parse

import cv2
import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core.rtsp_input import input_args  # noqa: E402  (camera logins stay out of ffmpeg's command line)
DATA = os.path.join(ROOT, "data", "watch")
SNAPS = os.path.join(DATA, "snaps")
MODEL = os.path.join(DATA, "models", "yolo11n.pt")
W, H = 1280, 720
SW, SH = 320, 180
FPS = 2
PIXEL_DELTA = 28
MIN_AREA = 0.004            # share of the (un-ignored) picture that must change
CALM_SECONDS = 6
SEEN = {"person": "person", "cat": "cat", "dog": "dog", "bear": "animal", "bird": "bird", "horse": "animal", "sheep": "animal", "cow": "animal"}
# the generic detector often calls a cat a dog, so for now dog/cat/animal in the cat area are all reported as "animal (cat?)"


def load(name: str) -> dict:
    return json.load(open(os.path.join(ROOT, "config", name)))


def stream_url(c: dict) -> str:
    u = urllib.parse.quote(c["username"], safe="")
    p = urllib.parse.quote(c["password"], safe="")
    return f"rtsp://{u}:{p}@{c['ip']}:{c['rtsp_port']}/stream2"


def open_stream(url: str) -> subprocess.Popen:
    cmd = ["ffmpeg", "-loglevel", "error", *input_args(url),
           "-vf", f"fps={FPS},scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


class Zones:
    def __init__(self, spec: dict):
        self.z = {k: {"label": v["label"], "kind": v["kind"], "poly": np.array(v["polygon"], dtype=np.int32)}
                  for k, v in spec["zones"].items()}
        mask = np.ones((SH, SW), dtype=np.uint8)          # 1 = counts for motion
        for v in self.z.values():
            if v["kind"] == "ignore":
                cv2.fillPoly(mask, [(v["poly"] * (SW / W)).astype(np.int32)], 0)
        self.motion_mask = mask.astype(bool)
        self.motion_pixels = max(int(mask.sum()), 1)

    def where(self, x: float, y: float) -> str | None:
        """Zone name for a point; ignore zones win; None = outside every zone."""
        hit = None
        for k, v in self.z.items():
            if cv2.pointPolygonTest(v["poly"], (float(x), float(y)), False) >= 0:
                if v["kind"] == "ignore":
                    return k
                hit = hit or k
        return hit


def small_gray(frame: np.ndarray) -> np.ndarray:
    return np.asarray(Image.fromarray(frame).convert("L").resize((SW, SH), Image.BILINEAR), dtype=np.int16)


def detect(model, frame: np.ndarray, zones: Zones) -> list[dict]:
    r = model(frame, verbose=False, conf=0.25, imgsz=1280)[0]
    out = []
    for b in r.boxes:
        name = model.names[int(b.cls)]
        if name not in SEEN:
            continue
        x1, y1, x2, y2 = [float(v) for v in b.xyxy[0]]
        # feet / lower middle of the box decides the zone (a person's head can overlap another zone)
        zone = zones.where((x1 + x2) / 2, y1 + (y2 - y1) * 0.85)
        if zone is None or zones.z[zone]["kind"] == "ignore":
            continue
        out.append({"what": SEEN[name], "conf": round(float(b.conf), 2), "zone": zone, "box": [round(x1), round(y1), round(x2), round(y2)]})
    return out


def score(dets: list[dict]) -> float:
    return sum(d["conf"] * (2 if d["what"] == "person" else 1) for d in dets)


def save(frame: np.ndarray, stamp: dt.datetime, n: int, dets: list[dict], boxes: bool) -> str:
    os.makedirs(SNAPS, exist_ok=True)
    name = f"{stamp:%Y%m%d-%H%M%S}-{n}.jpg"
    Image.fromarray(frame).save(os.path.join(SNAPS, name), quality=88)
    if boxes:
        img = cv2.cvtColor(frame.copy(), cv2.COLOR_RGB2BGR)
        for d in dets:
            x1, y1, x2, y2 = d["box"]
            cv2.rectangle(img, (x1, y1), (x2, y2), (0, 255, 255), 2)
            cv2.putText(img, f"{d['what']} {d['conf']} {d['zone']}", (x1, max(y1 - 6, 12)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
        cv2.imwrite(os.path.join(SNAPS, name.replace(".jpg", "_boxed.jpg")), img)
    return name


def summarize(dets_seen: dict, zones: Zones) -> str:
    if not dets_seen:
        return "movement (nothing recognised)"
    parts = [f"{what} in the {zones.z[zone]['label']}" for (what, zone) in sorted(dets_seen)]
    return "; ".join(parts)


def log(zones: Zones, ev: dict, note: str = "") -> None:
    os.makedirs(DATA, exist_ok=True)
    rec = {"type": "motion", "start": ev["start"].isoformat(timespec="seconds"),
           "end": ev["last_motion"].isoformat(timespec="seconds"),
           "seconds": round((ev["last_motion"] - ev["start"]).total_seconds(), 1),
           "summary": summarize(ev["seen"], zones),
           "seen": [{"what": w, "zone": z, "best_conf": c} for (w, z), c in sorted(ev["seen"].items())],
           "snap": ev["best_snap"], "frames": ev["frames"]}
    if note:
        rec["note"] = note
    with open(os.path.join(DATA, "events.jsonl"), "a") as f:
        f.write(json.dumps(rec) + "\n")
    print(rec["start"], "|", rec["summary"], "|", rec["snap"], flush=True)


def run(limit: float | None, boxes: bool) -> None:
    from ultralytics import YOLO
    c = load("watch.json")["camera"]
    zones = Zones(load("watch_zones.json"))
    model = YOLO(MODEL)
    model.predict(np.zeros((H, W, 3), dtype=np.uint8), verbose=False, imgsz=1280)     # warm-up
    started = time.time()
    proc = open_stream(stream_url(c))
    nbytes = W * H * 3
    prev, ev, seq = None, None, 0
    try:
        while limit is None or time.time() - started < limit:
            raw = proc.stdout.read(nbytes)
            if len(raw) < nbytes:
                proc.kill(); time.sleep(5); proc = open_stream(stream_url(c)); prev = None
                continue
            frame = np.frombuffer(raw, dtype=np.uint8).reshape(H, W, 3)
            gray = small_gray(frame)
            now = dt.datetime.now()
            if prev is not None:
                changed = float(((np.abs(gray - prev) > PIXEL_DELTA) & zones.motion_mask).sum()) / zones.motion_pixels
                if changed >= MIN_AREA:
                    dets = detect(model, frame, zones)
                    if ev is None:
                        seq += 1
                        ev = {"start": now, "last_motion": now, "seen": {}, "best_score": -1.0, "best_snap": None, "frames": 0}
                    ev["last_motion"] = now
                    ev["frames"] += 1
                    for d in dets:
                        k = (d["what"], d["zone"])
                        ev["seen"][k] = max(ev["seen"].get(k, 0), d["conf"])
                    s = score(dets)
                    if ev["best_snap"] is None or s > ev["best_score"]:
                        ev["best_score"] = s
                        ev["best_snap"] = save(frame, now, seq, dets, boxes)
                elif ev and (now - ev["last_motion"]).total_seconds() >= CALM_SECONDS:
                    log(zones, ev)
                    ev = None
            prev = gray
    finally:
        proc.kill()
        if ev:
            log(zones, ev, "stopped")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    run(float(args[0]) if args else None, "--boxes" in sys.argv)
