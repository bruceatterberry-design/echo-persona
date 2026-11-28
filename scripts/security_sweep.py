"""Echo's night security sweep and person tracking (the owner, 2026-11-19).

    .venv-watch/bin/python scripts/security_sweep.py              # run as a service (LaunchAgent com.echopersona.sweep)
    .venv-watch/bin/python scripts/security_sweep.py --once --force   # one sweep right now, even in daylight (a test; it really moves the camera)

What it does (rules in echolink/sweeplogic.py, greetings in echolink/greet.py):
  * Once an hour from dusk until dawn (the camera service's own "dark" flag) it points the camera at each saved view in turn, looks for PEOPLE (not cats, not raccoons),
    and gives the camera back to its normal schedule. It never starts over an SOS, the white light, or someone steering the camera from the Home screen.
  * A person near the house (any hour), or any person during a night sweep, is FOLLOWED for up to 3 minutes: a picture every ~5 s, the camera nudged gently to keep them
    in view (at most 6 nudges). The pictures are saved where scripts/identity_worker.py reads them, so faces are matched and the owner / the loved one / friends are named, and a visit
    gets one track number.
  * Afterwards the visit is judged: if nobody could be named and it was near the house (any hour; the street stays quiet), the owner is texted once (the existing camera_door_night kind) and a line is added to the
    Camera alerts. the owner and the loved one seen: now and then Echo sends a greeting (echolink/greet.py).
It drives the camera ONLY through core/watchcontrol.py (the same checked commands as the Home screen's buttons) and reads pictures the camera service already writes.
Pictures stay on this Mac; the only network use is the flower picture for a greeting.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import watchcontrol  # noqa: E402
from echolink import followme, greet, hello, morning, notify  # noqa: E402
from echolink.heartbeat import beat  # noqa: E402
from echolink import sweeplogic as L  # noqa: E402

CAM = os.environ.get("SWEEP_CAM", "").strip().lower()     # "" = the front camera; "patio" runs a second copy for the patio camera with its own files (same naming as WATCH_CAM in watch_service.py)
if CAM and not re.fullmatch(r"[a-z0-9]{1,12}", CAM):
    raise SystemExit(f"SWEEP_CAM={CAM!r} is not a camera name: refusing to start rather than use the wrong camera's files")
SUFFIX = f"-{CAM}" if CAM else ""
LABEL = f" ({CAM} camera)" if CAM else ""
BEAT = "sweep" + SUFFIX                                        # heartbeat name: data/watch/hb-sweep-patio.json for the patio copy
WATCH = ROOT / "data" / f"watch{SUFFIX}"
LIVE, LIVE_FLAG, SNAPS = WATCH / "live.jpg", WATCH / "live.watch", WATCH / "snaps"
PERSON_CONF = 0.25          # lower than the camera service's 0.3: at night, in infrared, people are fainter
TRAVEL_S = 7.0              # the camera needs a few seconds to turn and focus
SAMPLE_S = 5.0
LOOK_PROMPT = ('This is a security camera picture of a house carport and yard. List every ANIMAL you can see (ignore people, cars, plants). '
               'Reply as JSON only: {"animals":[{"kind":"cat|dog|raccoon|opossum|skunk|fox|coyote|deer|bird|squirrel|other","color":"short","confidence":0-1}]}. '
               'If there is no animal, use an empty list. Only say raccoon if you can clearly see a raccoon face mask or ringed tail.')
PEST = {"raccoon", "opossum", "skunk", "fox", "coyote", "deer", "other"}      # not a household cat or dog: worth a line in the alerts
MAX_VLM_PER_SWEEP = 3
FOLLOW_S = 2.0              # while following a named person: a picture every 2 seconds
FOLLOW_LOST = 5             # this many pictures in a row without the person = lost
FOLLOW_NEAR_FIRST = ["back door", "treat time", "cats area", "raccoon path", "side yard", "street"]


def say(*a) -> None:
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def _json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _append(path: Path, rec: dict) -> None:
    with path.open("a") as f:
        f.write(json.dumps(rec) + "\n")


class Sweeper:
    def __init__(self) -> None:
        self.yolo = None
        self.sleep = time.sleep
        self.ours_until = 0.0
        self.gov = L.NudgeGovernor()           # no twitching: see echolink/sweeplogic.py
        self.moves = 0                         # camera moves made by this program (logged to data/watch/moves.jsonl: wear on the mechanism)
        self.state_path = WATCH / "sweep_state.json"
        self.state = _json(self.state_path, {})
        self.events_pos = (WATCH / "events.jsonl").stat().st_size if (WATCH / "events.jsonl").exists() else 0   # only NEW events start a follow-up

    # ---- the camera (only through the checked commands)
    def status(self) -> dict:
        return _json(WATCH / "status.json", {})

    def cmd(self, args: dict) -> bool:
        r = watchcontrol.apply(args, ROOT, None, CAM)
        if r.get("ok") and args.get("do") != "release":
            self.ours_until = time.time() + 290
        if r.get("ok") and args.get("do") in ("goto", "nudge"):
            self.moves += 1
            try:
                _append(WATCH / "moves.jsonl", {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "do": args["do"], "name": args.get("name", "")})
            except OSError:
                pass
        return bool(r.get("ok"))

    def near(self):
        """Views where a person counts as near the house: the front camera's own list (None = the default in sweeplogic); on another camera every view it has."""
        return None if not CAM else frozenset(self.view_positions())

    def release(self) -> None:
        self.cmd({"do": "release"})
        self.ours_until = 0.0

    def frame(self, after: float, timeout: float = 14.0):
        """A picture taken AFTER `after` (the service writes live.jpg only while live.watch is fresh, so keep touching it)."""
        end = time.time() + timeout
        while time.time() < end:
            LIVE_FLAG.touch()
            try:
                if LIVE.stat().st_mtime > after + 0.5:
                    img = cv2.imread(str(LIVE))
                    if img is not None:
                        return img
            except OSError:
                pass
            time.sleep(0.4)
        return None

    # ---- looking for people
    def persons(self, img) -> list[tuple[float, float, float, float, float]]:
        if self.yolo is None:
            from ultralytics import YOLO
            self.yolo = YOLO(str(WATCH / "models" / "yolo11s.pt"))
        r = self.yolo.predict(img, classes=[0], conf=PERSON_CONF, imgsz=1280, verbose=False)[0]
        return [(*b.xyxy[0].tolist(), float(b.conf)) for b in r.boxes if min(b.xyxy[0][2] - b.xyxy[0][0], b.xyxy[0][3] - b.xyxy[0][1]) >= 30]

    def view_positions(self) -> dict:
        """{view name: (pan, tilt)} from the saved views (config/watch_views.json), for planning one efficient pass."""
        out = {}
        for k, v in (_json(ROOT / "config" / f"watch_views{SUFFIX}.json", {}).get("views") or {}).items():
            try:
                out[k] = (float(v["pan"]), float(v["tilt"]))
            except (KeyError, TypeError, ValueError):
                out[k] = (0.0, 0.0)
        return out

    def scene(self, img):
        """One look at a picture: (person boxes, vehicle count). People are what is followed; vehicles are only counted (an unfamiliar car in the yard at night is worth a line in the log)."""
        if self.yolo is None:
            from ultralytics import YOLO
            self.yolo = YOLO(str(WATCH / "models" / "yolo11s.pt"))
        r = self.yolo.predict(img, classes=[0, 2, 3, 5, 7], conf=PERSON_CONF, imgsz=1280, verbose=False)[0]
        people = [(*b.xyxy[0].tolist(), float(b.conf)) for b in r.boxes if int(b.cls) == 0 and min(b.xyxy[0][2] - b.xyxy[0][0], b.xyxy[0][3] - b.xyxy[0][1]) >= 30]
        return people, sum(1 for b in r.boxes if int(b.cls) != 0 and float(b.conf) >= 0.4)

    def animals(self, img) -> list:
        """Animal-shaped things in the picture (tiled and enlarged: they are small at this distance): [(x1,y1,x2,y2,conf,kind)]. The detector cannot tell a raccoon from a cat, so any hit is shown to Echo's vision model."""
        if self.yolo is None:
            from ultralytics import YOLO
            self.yolo = YOLO(str(WATCH / "models" / "yolo11s.pt"))
        import cv2
        names = {14: "bird", 15: "cat", 16: "dog", 17: "horse", 18: "sheep", 19: "cow", 21: "bear"}
        H, W = img.shape[:2]
        out = []
        for y in sorted({*range(0, max(1, H - 270 + 1), 190), max(0, H - 270)}):
            for x in sorted({*range(0, max(1, W - 480 + 1), 336), max(0, W - 480)}):
                tile = cv2.resize(img[y:y + 270, x:x + 480], None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
                for b in self.yolo.predict(tile, classes=list(names), conf=0.25, imgsz=960, verbose=False)[0].boxes:
                    x1, y1, x2, y2 = (v / 3 for v in b.xyxy[0].tolist())
                    out.append((x + x1, y + y1, x + x2, y + y2, float(b.conf), names[int(b.cls)]))
        return out

    def vlm(self, img) -> list[dict]:
        """Echo's own vision model (local) names the animals in a picture: [{"kind", "color", "confidence"}]. Used only when the detector saw something animal-shaped."""
        import base64
        import io
        import urllib.request
        from PIL import Image
        im = Image.fromarray(img[:, :, ::-1])
        im.thumbnail((1024, 1024))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        from echolink import vision                                     # this Mac first, the tower as backup
        res = vision.ask_json(buf.getvalue(), LOOK_PROMPT)
        return [a for a in (res.get("animals") or []) if isinstance(a, dict)] if isinstance(res, dict) else []

    def save(self, img, view: str) -> str:
        name = f"{time.strftime('%Y%m%d-%H%M%S')}-{view.replace(' ', '_')}.jpg"
        cv2.imwrite(str(SNAPS / name), img, [cv2.IMWRITE_JPEG_QUALITY, 90])
        return name

    # ---- following one person
    def follow(self, view: str, img, boxes, night: bool) -> None:
        started, misses, nudges, last_save = time.time(), 0, 0, 0.0
        snaps: list[str] = []
        self.gov.reset()
        say(f"following a person on {view}")
        try:
            if boxes and img is not None and (known := self.known_faces()):
                who = self.identify(img, max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1])), known)
                if who:
                    self.recognized(who, f"visit:{int(started)}")
        except Exception as e:  # noqa: BLE001
            say("recognition check failed:", type(e).__name__)
        while True:
            beat(BEAT)
            if boxes:
                misses = 0
                if time.time() - last_save >= 8:
                    snaps.append(self.save(img, view))
                    last_save = time.time()
                big = max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
                n = L.nudge_for(big[:4], img.shape[1], img.shape[0])
                if n and nudges < L.MAX_NUDGES and self.gov.allow(n[0], n[1], time.time()) and self.cmd({"do": "nudge", "dx": n[0], "dy": n[1], "minutes": 5}):
                    self.gov.done(time.time())
                    nudges += 1
                    self.sleep(1.5)
            else:
                misses += 1
            if L.follow_done(misses, started, time.time()):
                break
            self.sleep(SAMPLE_S)
            t0 = time.time()
            img = self.frame(t0 - 1)
            boxes = self.persons(img) if img is not None else []
            if img is None:
                misses += 1
        if snaps:
            _append(WATCH / "visits.jsonl", {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "ts": time.time(), "view": view, "snaps": snaps, "night": night, "judged": False})
        say(f"visit over on {view}: {len(snaps)} pictures, {nudges} nudges")

    # ---- "follow me": look for ONE named person by face, lock on, follow (echolink/followme.py has the rules)
    def known_faces(self) -> dict:
        """{name: matrix of that person's labelled face fingerprints} for every named person (the others are needed to tell people apart)."""
        import numpy as np
        out: dict = {}
        try:
            c = sqlite3.connect(ROOT / "data" / "faces" / "faces.sqlite", timeout=5)
            for emb, name, src in c.execute("""SELECT f.emb, lower(p.name), f.source FROM faces f LEFT JOIN people p ON p.id=f.person
                                               WHERE f.by='owner' AND f.source IN ('photo','cam_face','seed_owner') AND (p.name IS NOT NULL OR f.source='seed_owner')"""):
                v = np.frombuffer(emb, dtype=np.float32)
                if v.shape[0] == 128:
                    out.setdefault("owner" if src == "seed_owner" else name, []).append(v)
            c.close()
        except sqlite3.Error:
            pass
        return {k: np.stack(v) for k, v in out.items()}

    def is_target(self, img, box, who: str, known: dict) -> bool:
        """Is the person in this box the one we are looking for? Read the face (enlarged: the camera is far away) and compare with every named person's labelled faces."""
        import cv2
        import face_scan as F
        x1, y1, x2, y2 = (int(v) for v in box[:4])
        pad = int(0.15 * max(x2 - x1, y2 - y1))
        crop = img[max(0, y1 - pad): y2 + pad, max(0, x1 - pad): x2 + pad]
        if crop.size == 0:
            return False
        big = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC) if crop.shape[1] < 400 else crop
        if getattr(self, "_face_engine", None) is None:
            self._face_engine = F.Engine()
        found = self._face_engine.faces(big)
        if not found:
            return False
        _, emb = max(found, key=lambda t: t[0][2] * t[0][3])
        sims = {name: float((m @ emb).max()) for name, m in known.items()}
        return followme.decide(sims, who)

    def identify(self, img, box, known: dict) -> str | None:
        """Which of the owner / the loved one / Jamie is this person (by face), or None. Used while following anyone, so a recognised family member gets a nod and a text."""
        import cv2
        import face_scan as F
        x1, y1, x2, y2 = (int(v) for v in box[:4])
        pad = int(0.15 * max(x2 - x1, y2 - y1))
        crop = img[max(0, y1 - pad): y2 + pad, max(0, x1 - pad): x2 + pad]
        if crop.size == 0 or not known:
            return None
        big = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC) if crop.shape[1] < 400 else crop
        if getattr(self, "_face_engine", None) is None:
            self._face_engine = F.Engine()
        found = self._face_engine.faces(big)
        if not found:
            return None
        _, emb = max(found, key=lambda t: t[0][2] * t[0][3])
        sims = {name: float((m @ emb).max()) for name, m in known.items()}
        return next((w for w in hello.WHO if followme.decide(sims, w)), None)

    def nod(self) -> None:
        """The camera's own greeting: tilt up, down, up, down (two small nods). Only ever at a fresh recognition."""
        for dx, dy in hello.NOD:
            self.cmd({"do": "nudge", "dx": dx, "dy": dy, "minutes": 5})
            self.sleep(0.9)
        self.gov.reset()

    def run_text(self, who: str) -> None:
        """The text after the nod, in the background (writing it takes the local model a few seconds and must not stall the camera)."""
        def go():
            r = greet.send_recognition(ROOT, hello.WHO[who])
            say("recognition text:", (r or {}).get("sent", "nothing due") if r else "nothing due")
        threading.Thread(target=go, daemon=True).start()

    def recognized(self, who: str, key: str, force: bool = False) -> None:
        """A fresh recognition of the owner, the loved one or Jamie: the camera nods, then the loved one or the owner is texted a greeting for the time of day. Jamie: the nod only. Then the following goes on as before."""
        if not hello.claim(ROOT, who, key, force=force):
            return
        say(f"recognised {who}: camera nod")
        self.nod()
        if who in ("owner", "loved_one"):
            self.run_text(who)

    def stop_following(self, why: str) -> None:
        cur = followme.request(ROOT)
        if cur:
            followme._write(WATCH / "follow.json", {**cur, "until": time.time()})
        followme.set_status(ROOT, state="done", who=(cur or {}).get("who"), view="", why=why)

    def follow_me(self, req: dict) -> None:
        who = req["who"]
        known = self.known_faces()
        if who not in known:
            self.stop_following("I have no labelled face for them")
            return
        self.gov.reset()
        say(f"follow: looking for {who}")
        first_cycle = True
        locked, prev, view, misses, nudges, last_snap, snaps, lost_on = False, None, "", 0, 0, 0.0, [], ""
        try:
            while (cur := followme.request(ROOT)) and cur.get("who") == who:
                beat(BEAT)
                st = self.status()
                if st.get("sos") or st.get("light") or (st.get("hold") and time.time() > self.ours_until):
                    self.stop_following("the camera was needed for something else")
                    return
                if not locked:
                    followme.set_status(ROOT, state="searching", who=who, view=view, since=cur.get("since"), lost_on=lost_on)
                    here = view or self.status().get("view") or ""
                    stops = ([None] if first_cycle else []) + [v for v in L.route(self.view_positions(), here) if not (first_cycle and v == here)]    # look where the camera already is FIRST, then one pass along the views
                    first_cycle = False
                    for v in stops:
                        if not followme.request(ROOT):
                            break
                        t0 = time.time()
                        if v is None:                                      # no move at all: whoever is in this picture now
                            img = self.frame(t0 - 1)
                            v = here or "custom"
                        else:
                            if not self.cmd({"do": "goto", "name": v, "minutes": 5}):
                                continue
                            self.sleep(TRAVEL_S)
                            img = self.frame(t0 + TRAVEL_S - 1)
                        for box in (self.persons(img) if img is not None else []):
                            if self.is_target(img, box, who, known):
                                locked, prev, view, misses, nudges, lost_on = True, box[:4], v, 0, 0, ""
                                say(f"follow: found {who} on {v}")
                                followme.set_status(ROOT, state="following", who=who, view=v, since=cur.get("since"))
                                snaps.append(self.save(img, v))
                                self.gov.reset()
                                self.recognized(who, str(cur.get("id") or cur.get("since")), force=True)       # the camera nods and a text goes out, ONCE; the following goes on
                                break
                        if locked:
                            break
                    if not locked:
                        view = ""
                        self.sleep(3)
                    continue
                self.sleep(FOLLOW_S)
                img = self.frame(time.time() - 1)
                boxes = self.persons(img) if img is not None else []
                nb = followme.pick_same(prev, [b[:4] for b in boxes], size=(img.shape[1], img.shape[0])) if img is not None and boxes else None
                if nb is None:
                    misses += 1
                    if misses >= FOLLOW_LOST:
                        say(f"follow: lost {who} on {view}")
                        followme.set_status(ROOT, state="searching", who=who, view=view, since=cur.get("since"), lost_on=view)       # keep saying where they were lost while looking again
                        lost_on, locked = view, False
                    continue
                misses, prev = 0, nb
                followme.set_status(ROOT, state="following", who=who, view=view, since=cur.get("since"))
                if time.time() - last_snap >= 8:
                    snaps.append(self.save(img, view))
                    last_snap = time.time()
                n = L.nudge_for(nb, img.shape[1], img.shape[0])
                if n and self.gov.allow(n[0], n[1], time.time()) and self.cmd({"do": "nudge", "dx": n[0], "dy": n[1], "minutes": 5}):
                    self.gov.done(time.time())
                    nudges += 1
        finally:
            if followme.status(ROOT).get("state") != "done":
                followme.set_status(ROOT, state="done", who=who, view=view, why="time was up or you said stop")
            self.release()
            self.yolo = None
            if snaps:
                _append(WATCH / "visits.jsonl", {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "ts": time.time(), "view": view or "street", "snaps": snaps[-12:], "night": False, "judged": True, "verdict": "followed"})
            say(f"follow: finished ({len(snaps)} pictures)")

    # ---- the hourly sweep
    def sweep(self, night: bool = True) -> dict:
        """One pass around the perimeter: one sweep from the end nearest the camera to the other (alternating direction by itself), looking for PEOPLE (followed, identified, judged), PESTS
        (a raccoon or other non-household animal: Echo's vision model confirms what the detector saw) and VEHICLES (counted). Skips the move to where the camera already is."""
        pos = self.view_positions()
        here = self.status().get("view")
        order = L.route(pos, here)
        rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "views": [], "people": 0, "vehicles": 0, "animals": [], "pests": [], "route": order}
        moves0, vlm_left = self.moves, MAX_VLM_PER_SWEEP
        self.state["last_sweep"] = time.time()
        self.state_path.write_text(json.dumps(self.state))
        say("sweep begins:", " > ".join(order))
        try:
            for v in order:
                beat(BEAT)
                t0 = time.time()
                if v == here and not self.status().get("hold"):
                    img = self.frame(t0 - 1)                              # already there: no move
                else:
                    if not self.cmd({"do": "goto", "name": v, "minutes": 5}):
                        continue
                    self.sleep(TRAVEL_S)
                    img = self.frame(t0 + TRAVEL_S - 1)
                here = None
                if img is None:
                    rec["views"].append({"view": v, "picture": False, "people": 0})
                    continue
                boxes, cars = self.scene(img)
                rec["vehicles"] += cars
                rec["views"].append({"view": v, "picture": True, "people": len(boxes), "vehicles": cars})
                if (found := self.animals(img)) and vlm_left > 0:
                    vlm_left -= 1
                    try:
                        for a in self.vlm(img):
                            kind, conf = str(a.get("kind", "other")).lower()[:20], float(a.get("confidence") or 0)
                            if kind in PEST and conf >= 0.6:
                                rec["pests"].append({"view": v, "kind": kind, "conf": round(conf, 2)})
                                self.pest(v, img, kind, conf)
                            elif kind in ("cat", "dog", "bird", "squirrel"):
                                rec["animals"].append({"view": v, "kind": kind})
                    except Exception as e:  # noqa: BLE001
                        say("animal check failed:", type(e).__name__)
                if boxes:
                    rec["people"] += len(boxes)
                    if L.should_follow(v, night, in_sweep=True, near=sw.near()):
                        self.follow(v, img, boxes, night)
        finally:
            self.release()
            self.yolo = None
        rec["seconds"] = round(time.time() - self.state["last_sweep"])
        rec["moves"] = self.moves - moves0
        _append(WATCH / "sweeps.jsonl", rec)
        say(f"sweep done in {rec['seconds']} s, {rec['moves']} camera moves: {rec['people']} people, {len(rec['pests'])} pests, {rec['vehicles']} vehicles")
        return rec

    def pest(self, view: str, img, kind: str, conf: float) -> None:
        """A raccoon (or another non-household animal) seen on a sweep: a picture, a line in the animals log and in the Camera alerts. At most one alert per kind per half hour."""
        key = f"pest:{kind}"
        if time.time() - float(self.state.get(key, 0)) < 1800:
            return
        self.state[key] = time.time()
        self.state_path.write_text(json.dumps(self.state))
        snap = self.save(img, f"{kind}_{view}".replace(" ", "_"))
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        _append(WATCH / "animals.jsonl", {"at": now, "view": view, "kind": kind, "said": kind, "color": "", "conf": round(conf, 2), "people": 0, "sharp": 0, "snap": snap})
        _append(WATCH / "alerts.jsonl", {"at": now, "kind": f"{kind}_night", "title": f"Possible {kind} near the house{LABEL}", "text": f"Echo's night watch saw what looks like a {kind} on the '{view}' view{LABEL}. Open the picture to check.", "loud": False, "images": [snap]})
        say(f"pest: {kind} on {view}")

    # ---- a person appeared on a near-house view (event from the camera service): follow if still there
    def new_person_events(self) -> list[dict]:
        p = WATCH / "events.jsonl"
        if not p.exists():
            return []
        size = p.stat().st_size
        if size < self.events_pos:
            self.events_pos = 0
        with p.open() as f:
            f.seek(self.events_pos)
            lines = f.read().splitlines()
            self.events_pos = f.tell()
        out = []
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if any(isinstance(s, dict) and s.get("what") == "person" for s in e.get("seen") or []):
                out.append(e)
        return out

    # ---- after a visit: who was it?
    def judge_visits(self) -> None:
        path = WATCH / "visits.jsonl"
        rows = [r for r in (_json_line(x) for x in path.read_text().splitlines()[-60:])] if path.exists() else []
        changed = False
        db = ROOT / "data" / "faces" / "faces.sqlite"
        for v in rows:
            if v.get("judged") or time.time() - v.get("ts", 0) < 90:
                continue
            try:
                c = sqlite3.connect(db, timeout=5)
                marks = ",".join("?" * len(v["snaps"]))
                done = c.execute(f"SELECT COUNT(*) FROM snaps_done WHERE snap IN ({marks})", v["snaps"]).fetchone()[0]
                subj = [{"status": r[0], "name": r[1]} for r in c.execute(
                    f"SELECT s.status, p.name FROM subjects s LEFT JOIN people p ON p.id=s.person WHERE s.kind='person' AND s.snap IN ({marks})", v["snaps"])]
                c.close()
            except sqlite3.Error:
                continue
            if done < len(v["snaps"]) and time.time() - v["ts"] < 600:
                if v.get("view") in L.NEAR_HOUSE:
                    self.identify_now()                               # 2026-11-24: the full worker only runs 01:00-05:00, so a stranger was never judged: look at the fresh pictures now
                continue                                              # the identity worker has not looked at these yet
            verdict = L.judge(subj, set())
            v["judged"], v["verdict"], changed = True, verdict, True
            if verdict == "unknown" and v["view"] in L.NEAR_HOUSE:      # the owner, 2026-11-24: text for an unfamiliar person near the house at ANY hour (the street, where deliveries and passers-by are, stays quiet)
                self.alert(v)
        if changed:
            path.write_text("".join(json.dumps(r) + "\n" for r in rows))

    _identify = {"proc": None, "at": 0.0}

    def identify_now(self) -> None:
        """Start ONE short, low-priority face check on the last 30 minutes of pictures (not the backlog); never two at once, at most one a minute."""
        import subprocess
        st = self._identify
        if (st["proc"] and st["proc"].poll() is None) or time.time() - st["at"] < 60:
            return
        st["at"] = time.time()
        try:
            st["proc"] = subprocess.Popen(["nice", "-n", "15", sys.executable, str(ROOT / "scripts" / "identity_worker.py"), "--recent", "30"],
                                          cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            say("face check started for a person near the house")
        except OSError as e:
            say("face check could not start:", type(e).__name__)

    def alert(self, v: dict) -> None:
        when = time.strftime("%-I:%M %p", time.localtime(v["ts"]))
        text = f"Echo's camera saw someone he could not name near the house at {when} ({v['view']}). See the Camera alerts in the Home screen."
        _append(WATCH / "alerts.jsonl", {"at": v["at"], "kind": "person_night", "title": "Someone unfamiliar near the house" + LABEL, "text": text, "loud": False, "images": v["snaps"][:2]})
        say("alert:", notify.send("camera_door_night", text))


def _json_line(s: str) -> dict:
    try:
        return json.loads(s)
    except ValueError:
        return {"judged": True}


def main() -> None:
    sw = Sweeper()
    if "--once" in sys.argv:
        sw.sweep(night="--force" not in sys.argv or bool(sw.status().get("dark")))
        return
    say("security sweep service started")
    while True:
        try:
            beat(BEAT)
            now, st = time.time(), sw.status()
            if not CAM and (req := followme.request(ROOT)) and not st.get("sos") and not st.get("light") and not (st.get("hold") and now > sw.ours_until):
                sw.follow_me(req)                                            # "follow me": this takes priority over the hourly sweep and runs until the request ends
                time.sleep(3)
                continue
            ok, why = L.should_sweep(st, float(sw.state.get("last_sweep", 0)), now, sw.ours_until)
            if ok:
                sw.sweep(night=True)
            elif not st.get("hold") and not st.get("sos") and not st.get("light"):
                for e in sw.new_person_events():                         # a person the camera service itself noticed on a near-house view
                    if L.should_follow(str(e.get("view", "")), bool(st.get("dark")), near=sw.near()):
                        t0 = time.time()
                        img = sw.frame(t0 - 1, timeout=10)
                        boxes = sw.persons(img) if img is not None else []
                        if boxes:
                            sw.follow(str(e["view"]), img, boxes, bool(st.get("dark")))
                        sw.release()
                        sw.yolo = None
                        break
            sw.judge_visits()
            r = "not yet" if CAM else morning.send_if_due(ROOT)                                       # the owner's one text around 7 AM about the night (echolink/morning.py)
            if r not in ("not yet", "too late", "already sent"):
                say("morning report:", r)
        except Exception as e:  # noqa: BLE001
            say("loop error:", type(e).__name__, str(e)[:120])
            try:
                sw.release()
            except Exception:  # noqa: BLE001
                pass
        time.sleep(20)


if __name__ == "__main__":
    main()
