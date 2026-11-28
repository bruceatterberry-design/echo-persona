"""Who or what is in the outside camera's pictures? (Echo recognition, step 1-3, 2026-11-18)

    .venv-watch/bin/python scripts/identity_worker.py            # process every camera picture not seen yet, once
    .venv-watch/bin/python scripts/identity_worker.py --loop     # same, then check for new pictures every 60 s
    .venv-watch/bin/python scripts/identity_worker.py --pets     # also fingerprint the cat photos in Echo's photo library (Milo, Daisy ...)

A SEPARATE program: it only READS data/watch/snaps (pictures the camera service already saved) and writes data/faces/faces.sqlite. It never touches the
camera, the live service, or the network; pictures and fingerprints stay on this Mac. Nothing is named without the owner: an unmatched subject stays
"unknown" and waits in the `subjects` table (status 'unknown') for the Who-is-this? card to ask about it.

Per picture:  people  -> YOLO person box -> face (YuNet) -> SFace fingerprint -> nearest person the owner named (>= 0.40), else a face-less or unknown person.
              animals -> tiled, enlarged YOLO scan (cats are tiny in a 720p frame) -> head+body crop -> DINOv2 fingerprint -> nearest pet the owner named
                         (>= 0.55), else unknown. Animals that are not cat/dog/bird-sized household things (bear, horse ...) are marked 'strange'.
Tracking:     boxes of the same kind on the same view within 2 minutes whose fingerprints agree share a `track` number (one visit by one animal/person).
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import face_scan as F  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from echolink.heartbeat import beat  # noqa: E402

WATCH = F.ROOT / "data" / "watch"
SNAPS = WATCH / "snaps"
CAMS = lambda: [("", SNAPS)] + [(p.parent.name[len("watch-"):], p) for p in sorted((F.ROOT / "data").glob("watch-*/snaps")) if p.is_dir()]     # (camera name, its pictures): the front camera is ""
ANIMAL = {14: "bird", 15: "cat", 16: "dog", 17: "horse", 18: "sheep", 19: "cow", 20: "elephant", 21: "bear", 22: "zebra", 23: "giraffe"}
HOUSEHOLD = {"cat", "dog", "bird"}
MIN_ANIMAL = 40        # px (in the original picture)
TRACK_S = 120
CAM_FACE = 0.50
TRACK_SIM = {"person": 0.45, "cat": 0.60, "dog": 0.60, "animal": 0.60}
SNAP_RE = re.compile(r"^(\d{8})-(\d{6})-(.+)\.jpg$")

SUBJECTS = """
CREATE TABLE IF NOT EXISTS subjects(id INTEGER PRIMARY KEY, at TEXT, view TEXT, snap TEXT NOT NULL, kind TEXT NOT NULL, x REAL, y REAL, w REAL, h REAL, conf REAL,
  crop TEXT, face INTEGER, person INTEGER, sim REAL, status TEXT NOT NULL DEFAULT 'unknown', track INTEGER, asked REAL, note TEXT, cam TEXT NOT NULL DEFAULT '',
  UNIQUE(snap, x, y, kind));
CREATE INDEX IF NOT EXISTS subjects_status ON subjects(status, at);
CREATE TABLE IF NOT EXISTS snaps_done(snap TEXT PRIMARY KEY, at REAL, found INTEGER);
"""


class Brain:
    def __init__(self, c: sqlite3.Connection) -> None:
        from ultralytics import YOLO
        import torch
        from transformers import AutoImageProcessor, AutoModel
        self.c, self.torch = c, torch
        self.yolo = YOLO(str(WATCH / "models" / "yolo11s.pt"))
        self.faces = F.Engine()
        self.proc = AutoImageProcessor.from_pretrained("facebook/dinov2-small")
        self.dino = AutoModel.from_pretrained("facebook/dinov2-small").eval()
        self.known: dict[str, tuple[np.ndarray, list[int]]] = {}
        self.reload_known()

    # ---- who the owner has named so far (reloaded before each picture batch so a new label is used at once)
    def reload_known(self) -> None:
        for fam, srcs in F.FAMILIES.items():
            rows = self.c.execute(f"SELECT emb, person FROM faces WHERE by='owner' AND person IS NOT NULL AND source IN ({','.join('?' * len(srcs))}) "
                                  "AND person IN (SELECT id FROM people WHERE name IS NOT NULL)", srcs).fetchall()
            self.known[fam] = (np.stack([np.frombuffer(r[0], dtype=np.float32) for r in rows]) if rows else np.zeros((0, 1), np.float32), [r[1] for r in rows])

    def nearest(self, fam: str, emb: np.ndarray, need: float | None = None) -> tuple[int | None, float]:
        E, owners = self.known[fam]
        if len(owners) == 0 or E.shape[1] != emb.shape[0]:
            return None, 0.0
        s = E @ emb
        i = int(s.argmax())
        need = need or (F.NAMED if fam == "face" else F.PET_NAMED)
        return (owners[i], float(s[i])) if s[i] >= need else (None, float(s[i]))

    # ---- fingerprints
    def pet_print(self, crop: np.ndarray) -> np.ndarray:
        with self.torch.no_grad():
            o = self.dino(**self.proc(images=cv2.cvtColor(crop, cv2.COLOR_BGR2RGB), return_tensors="pt"))
        v = self.torch.cat([o.last_hidden_state[:, 0], o.last_hidden_state[:, 1:].mean(1)], 1)[0].numpy().astype(np.float32)
        return v / (np.linalg.norm(v) or 1.0)

    # ---- detection
    def people(self, img: np.ndarray) -> list[tuple[float, float, float, float, float]]:
        r = self.yolo.predict(img, classes=[0], conf=0.3, imgsz=1280, verbose=False)[0]
        return [(*b.xyxy[0].tolist(), float(b.conf)) for b in r.boxes if min(b.xyxy[0][2] - b.xyxy[0][0], b.xyxy[0][3] - b.xyxy[0][1]) >= 30]

    def animals(self, img: np.ndarray, conf: float = 0.2, up: int = 3) -> list[tuple[float, float, float, float, float, str]]:
        H, W = img.shape[:2]
        tw, th = 480, 270
        sx, sy = int(tw * 0.7), int(th * 0.7)
        out = []
        for y in sorted({*range(0, max(1, H - th + 1), sy), max(0, H - th)}):
            for x in sorted({*range(0, max(1, W - tw + 1), sx), max(0, W - tw)}):
                tile = cv2.resize(img[y:y + th, x:x + tw], None, fx=up, fy=up, interpolation=cv2.INTER_CUBIC)
                for b in self.yolo.predict(tile, classes=list(ANIMAL), conf=conf, imgsz=960, verbose=False)[0].boxes:
                    x1, y1, x2, y2 = (v / up for v in b.xyxy[0].tolist())
                    out.append((x + x1, y + y1, x + x2, y + y2, float(b.conf), ANIMAL[int(b.cls)]))
        out.sort(key=lambda b: -b[4])
        keep: list = []
        for b in out:
            if min(b[2] - b[0], b[3] - b[1]) >= MIN_ANIMAL and all(_iou(b, k) < 0.4 for k in keep):
                keep.append(b)
        return keep


def _iou(a, b) -> float:
    ix, iy = max(0.0, min(a[2], b[2]) - max(a[0], b[0])), max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    i = ix * iy
    return i / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i + 1e-9)


def _crop(img: np.ndarray, box, pad: float = 0.15) -> np.ndarray:
    x1, y1, x2, y2 = box[:4]
    px, py = pad * (x2 - x1), pad * (y2 - y1)
    H, W = img.shape[:2]
    return img[max(0, int(y1 - py)): min(H, int(y2 + py)), max(0, int(x1 - px)): min(W, int(x2 + px))]


def _save_crop(crop: np.ndarray, name: str) -> str:
    h, w = crop.shape[:2]
    s = 256 / max(h, w)
    cv2.imwrite(str(F.OUT / "crops" / name), cv2.resize(crop, (max(1, int(w * s)), max(1, int(h * s)))) if s < 1 else crop)
    return name


def _track(c: sqlite3.Connection, kind: str, view: str, at: str, emb: np.ndarray | None, box, sid: int) -> int:
    """Join an earlier subject of the same kind on the same view within TRACK_S whose fingerprint (or, without one, whose box) agrees; else start a new track."""
    t = time.mktime(time.strptime(at, "%Y-%m-%dT%H:%M:%S"))
    lo = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t - TRACK_S))
    best, bs = None, 0.0
    for r in c.execute("SELECT s.id, s.track, s.x, s.y, s.w, s.h, f.emb FROM subjects s LEFT JOIN faces f ON f.id=s.face WHERE s.kind=? AND s.view=? AND s.at>=? AND s.at<=? AND s.id<>?",
                       (kind, view, lo, at, sid)):
        if emb is not None and r[6] is not None and len(r[6]) == emb.nbytes:
            sim = float(np.frombuffer(r[6], dtype=np.float32) @ emb)
        else:
            sim = _iou(box, (r[2], r[3], r[2] + r[4], r[3] + r[5])) + 0.3          # no fingerprint: overlapping boxes only
        if sim >= TRACK_SIM.get(kind, 0.6) and sim > bs:
            best, bs = r[1] or r[0], sim
    return best or sid


def process(b: Brain, path: Path, cam: str = "") -> int:
    c = b.c
    m = SNAP_RE.match(path.name)
    if not m:
        return 0
    at = f"{m.group(1)[:4]}-{m.group(1)[4:6]}-{m.group(1)[6:]}T{m.group(2)[:2]}:{m.group(2)[2:4]}:{m.group(2)[4:]}"
    view = m.group(3).replace("_", " ")
    img = cv2.imread(str(path))
    if img is None:
        return 0
    n = 0
    for k, box in enumerate(b.people(img)):                                           # people: face first
        crop = _crop(img, box)
        scale = 3 if crop.shape[1] < 400 else 1
        big = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC) if scale > 1 else crop
        found = b.faces.faces(big)
        face_id = person = None
        sim, status = 0.0, "unknown"
        if found:
            r, emb = max(found, key=lambda t: t[0][2] * t[0][3])
            cur = c.execute("INSERT INTO faces(photo,x,y,w,h,score,emb,crop,source) VALUES (?,?,?,?,?,?,?,?,'cam_face')",
                            ((cam + ":" if cam else "") + path.name, box[0], box[1], box[2] - box[0], box[3] - box[1], float(r[14]), emb.tobytes(), _save_crop(crop, f"cam-{cam + '-' if cam else ''}{path.stem}-p{k}.jpg")))
            face_id = cur.lastrowid
            person, sim = b.nearest("face", emb, need=CAM_FACE)        # a far, blurry camera face must match much better than a photo: a wrong "that's the owner" is worse than "unknown"
            status = "auto" if person else "unknown"
        cur = c.execute("INSERT OR IGNORE INTO subjects(at,view,snap,kind,x,y,w,h,conf,crop,face,person,sim,status,note,cam) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (at, view, (cam + ":" if cam else "") + path.name, "person", box[0], box[1], box[2] - box[0], box[3] - box[1], box[4], _save_crop(crop, f"cam-{cam + '-' if cam else ''}{path.stem}-p{k}.jpg"), face_id, person, round(sim, 3), status,
                         None if found else "no face visible", cam))
        if cur.rowcount:
            n += 1
            e = np.frombuffer(c.execute("SELECT emb FROM faces WHERE id=?", (face_id,)).fetchone()[0], dtype=np.float32) if face_id else None
            c.execute("UPDATE subjects SET track=? WHERE id=?", (_track(c, "person", view, at, e, (box[0], box[1], box[2], box[3]), cur.lastrowid), cur.lastrowid))
    for k, box in enumerate(b.animals(img)):                                          # animals: head+body crop
        kind = box[5] if box[5] in HOUSEHOLD else "strange"
        crop = _crop(img, box)
        emb = b.pet_print(crop)
        name = _save_crop(crop, f"cam-{cam + '-' if cam else ''}{path.stem}-a{k}.jpg")
        cur = c.execute("INSERT INTO faces(photo,x,y,w,h,score,emb,crop,source) VALUES (?,?,?,?,?,?,?,?,'pet_cam')",
                        ((cam + ":" if cam else "") + path.name, box[0], box[1], box[2] - box[0], box[3] - box[1], box[4], emb.tobytes(), name))
        fid = cur.lastrowid
        person, sim = b.nearest("pet", emb)
        cur = c.execute("INSERT OR IGNORE INTO subjects(at,view,snap,kind,x,y,w,h,conf,crop,face,person,sim,status,note,cam) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (at, view, (cam + ":" if cam else "") + path.name, kind, box[0], box[1], box[2] - box[0], box[3] - box[1], box[4], name, fid, person, round(sim, 3), "auto" if person else "unknown",
                         f"detector said {box[5]}" if kind == "strange" or box[5] != kind else None, cam))
        if cur.rowcount:
            n += 1
            c.execute("UPDATE subjects SET track=? WHERE id=?", (_track(c, kind, view, at, emb, (box[0], box[1], box[2], box[3]), cur.lastrowid), cur.lastrowid))
    return n


def pet_photos(b: Brain) -> int:
    """Fingerprint the cats in Echo's photo library: captions the owner wrote (Milo / Daisy) are his labels; the rest are cats to name."""
    import sqlite3 as sq
    mem = sq.connect(f"file:{F.ROOT / 'data' / 'memory.sqlite'}?mode=ro", uri=True)
    done = {r[0] for r in b.c.execute("SELECT photo FROM faces WHERE source='pet_photo'")}
    n = 0
    for source, text in mem.execute("SELECT source, content FROM memories WHERE source LIKE 'photo:%' AND hidden IS NULL AND content LIKE '%collection%'"):
        sha = source.split(":", 1)[1][:16]
        if sha in done or not re.search(r"\b(cat|kitten|tabby|calico)\b", text, re.I):
            continue
        f = next(iter((F.DATA / "derived" / "photos" / "view-v1").glob(f"{sha}.*")), None)
        img = cv2.imread(str(f)) if f else None
        if img is None:
            continue
        cap = (re.search(r"the owner says: (.*?)(?: What the photo shows|$)", text, re.S) or [None, ""])[1]
        who = "Milo" if re.search("Milo", cap) and not re.search("Daisy", cap) else "Daisy" if re.search("Daisy", cap) and not re.search("Milo", cap) else None
        for k, box in enumerate(b.animals(img, conf=0.3, up=1)):
            if box[5] != "cat":
                continue
            crop = _crop(img, box)
            emb = b.pet_print(crop)
            cur = b.c.execute("INSERT INTO faces(photo,x,y,w,h,score,emb,crop,source) VALUES (?,?,?,?,?,?,?,?,'pet_photo')",
                              (sha, box[0], box[1], box[2] - box[0], box[3] - box[1], box[4], emb.tobytes(), _save_crop(crop, f"pet-{sha}-{k}.jpg")))
            if who and len(cap) < 120:
                F.label_face(b.c, cur.lastrowid, who)
            n += 1
    b.c.commit()
    return n


def _recent_minutes() -> float | None:
    """--recent N: only pictures saved in the last N minutes (the security sweep asks for this right after a person was near the house, so a stranger
    is judged in about a minute without chewing through the whole backlog, which is left for the night run). None = no limit."""
    if "--recent" in sys.argv:
        try:
            return float(sys.argv[sys.argv.index("--recent") + 1])
        except (IndexError, ValueError):
            return 30.0
    return None


def queue(done: set[str]) -> list[tuple[str, Path]]:
    """Pictures not looked at yet, from EVERY camera: [(camera name, file)], the front camera's first. Its keys in snaps_done are the plain file names (as before); other cameras' are "name:file"."""
    out = []
    recent = _recent_minutes()
    cutoff = time.time() - recent * 60 if recent else 0.0
    for cam, folder in CAMS():
        for p in sorted(folder.glob("*.jpg")):
            key = (cam + ":" if cam else "") + p.name
            if key not in done and "_boxed" not in p.name and "-zoom" not in p.name and SNAP_RE.match(p.name):
                if cutoff and p.stat().st_mtime < cutoff:
                    continue
                out.append((cam, p))
    return out


def run_once(b: Brain) -> int:
    done = {r[0] for r in b.c.execute("SELECT snap FROM snaps_done")}
    todo = queue(done)
    b.reload_known()
    total = 0
    for cam, p in todo:
        beat("identity")
        found = process(b, p, cam)
        b.c.execute("INSERT OR REPLACE INTO snaps_done VALUES (?,?,?)", ((cam + ":" if cam else "") + p.name, time.time(), found))
        b.c.commit()
        total += found
    return len(todo), total


def report(c: sqlite3.Connection) -> None:
    for kind, st, n in c.execute("SELECT kind, status, COUNT(*) FROM subjects GROUP BY kind, status ORDER BY 1, 2"):
        print(f"  {kind:<8} {st:<8} {n}")
    print("  tracks:", c.execute("SELECT COUNT(DISTINCT track) FROM subjects").fetchone()[0])


def pending_pictures() -> list[tuple[str, Path]]:
    conn = F.db()
    done = {r[0] for r in conn.execute("SELECT snap FROM snaps_done")} if conn.execute("SELECT 1 FROM sqlite_master WHERE name='snaps_done'").fetchone() else set()
    conn.close()
    return queue(done)


if __name__ == "__main__":
    conn = F.db()
    conn.executescript(SUBJECTS)
    if "cam" not in {r[1] for r in conn.execute("PRAGMA table_info(subjects)")}:      # a database made before there was a second camera
        conn.execute("ALTER TABLE subjects ADD COLUMN cam TEXT NOT NULL DEFAULT ''")
        conn.commit()
    brain: Brain | None = None
    while True:
        beat("identity")
        if "--pets" in sys.argv or pending_pictures():
            brain = brain or Brain(conn)                  # the models (about 1 GB) are loaded only while there is work ...
            if "--pets" in sys.argv:
                print("cat photos fingerprinted:", pet_photos(brain))
                sys.argv.remove("--pets")
            pics, found = run_once(brain)
            if pics:
                F.regroup(conn, "face")
                F.regroup(conn, "pet")
                try:                                           # the owner 11-26: only the top 10 visits stay waiting on the Who? screen
                    from core import identity as _identity
                    _identity.trim_waiting(10)
                except Exception as e:  # noqa: BLE001
                    print("trim_waiting failed:", e, flush=True)
                print(time.strftime("%H:%M:%S"), f"{pics} new pictures, {found} subjects", flush=True)
                report(conn)
            if "--loop" in sys.argv:                       # ... and let go again once the queue is empty
                brain = None
                import gc
                gc.collect()
        if "--loop" not in sys.argv:
            break
        time.sleep(60)
