"""Find and fingerprint every face in Echo's approved photos, then group matching faces (Echo face recognition, step 1, 2026-11-18).

Run with the camera venv (it has OpenCV 5 with YuNet + SFace; Echo's core venv does not):
    .venv-watch/bin/python scripts/face_scan.py            # scan new photos, then regroup, then print a summary
    .venv-watch/bin/python scripts/face_scan.py --regroup  # only regroup (after the owner named a group)

Everything stays on this Mac: data/faces/faces.sqlite (fingerprints = 128 numbers per face, NOT pictures) and small crops in data/faces/crops.
Nothing here names anyone: groups are "Person N" until the owner names one; the owner's own approved Face Library crops (status "owner") are the only seed.
Photos the loved one removed (status removed_loved_one) are never scanned. Standard library + numpy + OpenCV.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DATA = Path("/Volumes/External storage/EchoPersona-Data")
MODELS = ROOT / "models" / "face-id"
OUT = ROOT / "data" / "faces"
SAME = 0.363          # OpenCV's published cosine threshold for SFace "same person"
LINK = 0.45           # to join a group the average match must be a bit stricter than "same" (a wrong merge is worse than two groups)
MIN_FACE = 48         # px: smaller faces are too blurry to fingerprint
MIN_SCORE = 0.8       # detector confidence

SCHEMA = """
CREATE TABLE IF NOT EXISTS faces(id INTEGER PRIMARY KEY, photo TEXT NOT NULL, x REAL, y REAL, w REAL, h REAL, score REAL, emb BLOB NOT NULL,
  crop TEXT, source TEXT NOT NULL DEFAULT 'photo', person INTEGER, sim REAL, by TEXT);
CREATE INDEX IF NOT EXISTS faces_photo ON faces(photo);
CREATE TABLE IF NOT EXISTS scanned(photo TEXT PRIMARY KEY, at REAL, faces INTEGER);
CREATE TABLE IF NOT EXISTS people(id INTEGER PRIMARY KEY, name TEXT, kind TEXT NOT NULL DEFAULT 'unknown', note TEXT, made REAL, relation TEXT);
"""


def db() -> sqlite3.Connection:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "crops").mkdir(exist_ok=True)
    c = sqlite3.connect(OUT / "faces.sqlite")
    c.executescript(SCHEMA)
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS people_name ON people(lower(name)) WHERE name IS NOT NULL")      # one person per name (a quick double save made twins)
    if "relation" not in {r[1] for r in c.execute("PRAGMA table_info(people)")}:      # database made before relations existed
        c.execute("ALTER TABLE people ADD COLUMN relation TEXT")
    OUT.chmod(0o700)
    return c


class Engine:
    def __init__(self) -> None:
        self.det = cv2.FaceDetectorYN.create(str(MODELS / "face_detection_yunet_2023mar.onnx"), "", (320, 320), MIN_SCORE, 0.3, 5000)
        self.rec = cv2.FaceRecognizerSF.create(str(MODELS / "face_recognition_sface_2021dec.onnx"), "")

    def faces(self, img: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
        """[(detection row, 128-d unit fingerprint)] for each usable face."""
        h, w = img.shape[:2]
        self.det.setInputSize((w, h))
        _, rows = self.det.detect(img)
        out = []
        for r in (rows if rows is not None else []):
            if min(r[2], r[3]) < MIN_FACE:
                continue
            f = self.rec.feature(self.rec.alignCrop(img, r)).reshape(-1).astype(np.float32)
            out.append((r, f / (np.linalg.norm(f) or 1.0)))
        return out


def scan(c: sqlite3.Connection, eng: Engine) -> int:
    idx = json.loads((DATA / "derived" / "photos" / "index-v1.json").read_text())["photos"]
    done = {r[0] for r in c.execute("SELECT photo FROM scanned")}
    n = 0
    for sha, p in idx.items():
        if p.get("status") != "approved" or sha in done:          # removed_loved_one and anything unreviewed are never scanned
            continue
        f = next(iter((DATA / "derived" / "photos" / "view-v1").glob(f"{sha[:16]}.*")), None)
        img = cv2.imread(str(f)) if f else None
        if img is None:
            continue
        found = eng.faces(img)
        for k, (r, emb) in enumerate(found):
            x, y, w, h = (max(0, int(v)) for v in r[:4])
            pad = int(0.25 * max(w, h))
            crop = img[max(0, y - pad): y + h + pad, max(0, x - pad): x + w + pad]
            name = f"{sha[:16]}-{k}.jpg"
            cv2.imwrite(str(OUT / "crops" / name), cv2.resize(crop, (160, 160)) if crop.size else crop)
            c.execute("INSERT INTO faces(photo,x,y,w,h,score,emb,crop) VALUES (?,?,?,?,?,?,?,?)",
                      (sha, x, y, w, h, float(r[14]), emb.tobytes(), name))
        c.execute("INSERT OR REPLACE INTO scanned VALUES (?,?,?)", (sha, time.time(), len(found)))
        n += 1
    c.commit()
    return n


def seed_owner(c: sqlite3.Connection, eng: Engine) -> int:
    """Fingerprints from the Face Library crops the owner approved as himself (status "owner"): the only identity Echo starts with."""
    if c.execute("SELECT 1 FROM faces WHERE source='seed_owner' LIMIT 1").fetchone():
        return 0
    fi = json.loads((DATA / "derived" / "face" / "index-v1.json").read_text())["photos"]
    n = 0
    for p in fi.values():
        for fc in p.get("faces", []):
            if fc.get("status") != "owner":
                continue
            img = cv2.imread(str(DATA / "derived" / "face" / "crops-v1" / fc["crop"]))
            found = eng.faces(img) if img is not None else []
            if found:
                best = max(found, key=lambda t: t[0][2] * t[0][3])
                c.execute("INSERT INTO faces(photo,score,emb,source,by) VALUES (?,?,?,?,?)", (fc["crop"], float(best[0][14]), best[1].tobytes(), "seed_owner", "owner"))
                n += 1
    c.commit()
    return n


def person_id(c: sqlite3.Connection, name: str) -> int:
    """The person called this (any capitalisation), made if new. "the owner" is the seeded self."""
    r = c.execute("SELECT id FROM people WHERE lower(name)=lower(?)", (name,)).fetchone()
    if r:
        return r[0]
    try:
        c.execute("INSERT INTO people(name,kind,note,made) VALUES (?,'person',?,?)", (name, "named by the owner " + time.strftime("%Y-%m-%d"), time.time()))
    except sqlite3.IntegrityError:                                         # two saves raced: the other one made it first
        return c.execute("SELECT id FROM people WHERE lower(name)=lower(?)", (name,)).fetchone()[0]
    return c.execute("SELECT last_insert_rowid()").fetchone()[0]


def label_face(c: sqlite3.Connection, face_id: int, name: str) -> None:
    """the owner said who this one face is. "stranger" = not someone Echo should name (its own unnamed person, so two strangers are never merged)."""
    name = " ".join(name.split())[:60]
    if not name:
        c.execute("UPDATE faces SET person=NULL, sim=NULL, by=NULL WHERE id=?", (face_id,))     # cleared: back to Echo's own grouping
    elif name.lower() in ("stranger", "a stranger"):
        c.execute("INSERT INTO people(kind,note,made) VALUES ('stranger','marked a stranger by the owner',?)", (time.time(),))
        c.execute("UPDATE faces SET person=?, sim=1, by='owner' WHERE id=?", (c.execute("SELECT last_insert_rowid()").fetchone()[0], face_id))
    else:
        c.execute("UPDATE faces SET person=?, sim=1, by='owner' WHERE id=?", (person_id(c, name), face_id))
    c.commit()


FAMILIES = {"face": ("photo", "seed_owner", "cam_face"), "pet": ("pet_photo", "pet_cam")}    # different fingerprints (128 vs 768 numbers) are never compared with each other
PET_SAME, PET_LINK, PET_NAMED = 0.55, 0.60, 0.55                                  # DINOv2: same cat ~0.65, different cat ~0.45 (2026-11-18 probe)
NAMED = 0.40          # a face joins a named person if it matches ANY face the owner labelled as them this well (labels from different ages all count)


def regroup(c: sqlite3.Connection, fam: str = "face") -> dict:
    """Faces the owner labelled (by='owner') are fixed and are what everyone else is matched against; the rest are matched to the nearest named person, else grouped as 'Person N'."""
    srcs = FAMILIES[fam]
    rows = c.execute(f"SELECT id, emb, source, person, by FROM faces WHERE source IN ({','.join('?' * len(srcs))})", srcs).fetchall()
    if not rows:
        return summary(c, fam)
    ids = [r[0] for r in rows]
    E = np.stack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
    same, link, named_t = (SAME, LINK, NAMED) if fam == "face" else (PET_SAME, PET_LINK, PET_NAMED)
    owner_row = c.execute("SELECT id FROM people WHERE kind='self' AND name='the owner'").fetchone() if fam == "face" else (0,)
    if not owner_row:
        c.execute("INSERT INTO people(name,kind,note,made) VALUES ('the owner','self','seeded from his approved Face Library crops',?)", (time.time(),))
        owner_row = (c.execute("SELECT last_insert_rowid()").fetchone()[0],)
    bid = owner_row[0]
    members: dict[int, list[int]] = {}                                    # named person -> row indexes of faces known to be them
    for i, r in enumerate(rows):
        if r[2] == "seed_owner":
            members.setdefault(bid, []).append(i)
        elif r[4] == "owner" and r[3]:
            members.setdefault(r[3], []).append(i)
    if fam == "face" and bid not in members:
        raise SystemExit("no seed")
    named_people = {p for p in members if c.execute("SELECT kind FROM people WHERE id=?", (p,)).fetchone()[0] != "stranger"}
    groups: dict[int, list[int]] = {}                                     # fresh unknown groups (average-link on their first face)
    order = sorted((i for i, r in enumerate(rows) if r[2] in ("photo", "cam_face", "pet_photo", "pet_cam") and not (r[4] == "owner" and r[3])),
                   key=lambda i: -c.execute("SELECT score*w FROM faces WHERE id=?", (ids[i],)).fetchone()[0])
    out: dict[int, tuple[int, float]] = {}
    for i in order:
        best, bs = None, -1.0
        for p in named_people:
            s = float((E[members[p]] @ E[i]).max())
            if s > bs:
                best, bs = p, s
        if best is not None and bs >= (same if best == bid else named_t):
            out[i] = (best, bs)
            continue
        gbest, gs = None, -1.0
        for g, mem in groups.items():
            s = float((E[mem] @ E[i]).mean())
            if s > gs:
                gbest, gs = g, s
        if gbest is not None and gs >= link:
            groups[gbest].append(i)
            out[i] = (gbest, gs)
        else:
            c.execute("INSERT INTO people(kind,made) VALUES ('unknown',?)", (time.time(),))
            pid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
            groups[pid] = [i]
            out[i] = (pid, 1.0)
    for i, (p, s) in out.items():
        c.execute("UPDATE faces SET person=?, sim=?, by='auto' WHERE id=?", (p, round(s, 3), ids[i]))
    c.execute("DELETE FROM people WHERE name IS NULL AND kind='unknown' AND id NOT IN (SELECT person FROM faces WHERE person IS NOT NULL)")
    c.commit()
    return summary(c, fam)


def summary(c: sqlite3.Connection, fam: str = "face") -> dict:
    q = c.execute(f"""SELECT p.id, COALESCE(p.name,'Person '||p.id), p.kind, COUNT(*), COUNT(DISTINCT f.photo) FROM people p
                     JOIN faces f ON f.person=p.id AND f.source IN ({",".join("'%s'" % x for x in FAMILIES[fam])}) AND f.source NOT LIKE 'seed%' GROUP BY p.id ORDER BY 5 DESC""").fetchall()
    return {"scanned_photos": c.execute("SELECT COUNT(*) FROM scanned").fetchone()[0],
            "photos_with_faces": c.execute("SELECT COUNT(*) FROM scanned WHERE faces>0").fetchone()[0],
            "faces": c.execute("SELECT COUNT(*) FROM faces WHERE source='photo'").fetchone()[0],
            "groups": [{"id": r[0], "name": r[1], "kind": r[2], "faces": r[3], "photos": r[4]} for r in q]}


def sheet(c: sqlite3.Connection) -> Path:
    """A local web page (file on this Mac only) of every group's faces, biggest first, for the owner to name."""
    html = ["<!doctype html><meta charset=utf-8><title>Who is who</title><style>body{font:16px system-ui;margin:20px;background:#111;color:#eee}",
            "h3{margin:22px 0 6px}img{width:110px;height:110px;object-fit:cover;margin:2px;border-radius:8px}.n{color:#9cf}</style>",
            "<h2>Echo's face groups</h2><p>Tell Claude, for example: <b>Person 3 is the loved one</b>, <b>Person 8 is a stranger</b>, or <b>Person 2 is Pat</b>. Faces stay on this Mac.</p>"]
    for g in summary(c)["groups"]:
        crops = [r[0] for r in c.execute("SELECT crop FROM faces WHERE person=? AND source='photo' ORDER BY score*w DESC LIMIT 14", (g["id"],))]
        html.append(f"<h3>{g['name']} <span class=n>(id {g['id']}, {g['faces']} faces in {g['photos']} photos)</span></h3>" + "".join(f"<img src='crops/{x}'>" for x in crops))
    out = OUT / "groups.html"
    out.write_text("\n".join(html))
    return out


def name_group(c: sqlite3.Connection, pid: int, name: str) -> None:
    """the owner said who a whole group is (a face the group holds that he already labelled keeps its label): each face is labelled one by one so the name joins the existing person."""
    for (fid,) in c.execute("SELECT id FROM faces WHERE person=? AND source='photo' AND (by IS NOT 'owner')", (pid,)).fetchall():
        label_face(c, fid, name)


if __name__ == "__main__":
    conn = db()
    if "--name" in sys.argv:
        # --name "3=the loved one" "8=stranger" "2=a sister": all named from the same sheet, then ONE regroup (unnamed group numbers change on every regroup)
        for pair in sys.argv[sys.argv.index("--name") + 1:]:
            num, _, who = pair.partition("=")
            name_group(conn, int(num), who.strip())
        sys.argv.append("--regroup")
    eng = Engine()
    if "--regroup" not in sys.argv:
        print("seed faces (the owner):", seed_owner(conn, eng), "| new photos scanned:", scan(conn, eng))
    s = regroup(conn)
    print(json.dumps({k: v for k, v in s.items() if k != "groups"}))
    for g in s["groups"][:25]:
        print(f"  {g['name']:<12} {g['kind']:<8} {g['faces']:>3} faces in {g['photos']:>3} photos")
    print(f"  ... {max(0, len(s['groups']) - 25)} more small groups" if len(s["groups"]) > 25 else "")
    print("contact sheet:", sheet(conn))
