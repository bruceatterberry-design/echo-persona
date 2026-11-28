"""Echo's camera service: moves the Tapo camera between its saved views on a schedule, watches for people / cats / animals,
checks for packages after a delivery, learns where the cats are at which hour, and raises alerts.

Private + local: login in config/watch.json (never printed), views in config/watch_views.json, everything written to data/watch/.
Frames never leave this Mac. Run by LaunchAgent com.echopersona.watch with the detector environment (.venv-watch).

Schedule (the owner, 2026-11-16):
  * 11:00-14:00 the camera stays on Street (deliveries).
  * After dark: Raccoon path 60%, Street 25%, Cats area 7.5%, Back door 7.5%.
  * Otherwise Street 60%; the other 40% is spread over the other views. First 14 days = even sweeps (learning);
    afterwards weighted toward where cats/people were seen at that hour, keeping a share of random sweeps.
  * A person on Street in the delivery window -> go look at the steps / back door, compare with the last calm picture,
    and if something new is lying there -> alert with a zoomed crop (digital zoom: the camera has no optical zoom).
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import math
import os
import random
import re
import select
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

import cv2
import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAM = os.environ.get("WATCH_CAM", "").strip().lower()           # "" = the front camera (unchanged); e.g. WATCH_CAM=back runs a second copy for the back camera with its own files
if CAM and not re.fullmatch(r"[a-z0-9]{1,12}", CAM):
    raise SystemExit(f"WATCH_CAM={CAM!r} is not a camera name (1-12 lowercase letters or digits): refusing to start rather than use the wrong camera's files")
SUFFIX = f"-{CAM}" if CAM else ""
DATA = os.path.join(ROOT, "data", "watch" + SUFFIX)
SNAPS, ALERTS, REFS = (os.path.join(DATA, d) for d in ("snaps", "alerts", "refs"))
CMD, LIVE = os.path.join(DATA, "command.json"), os.path.join(DATA, "live.jpg")
SNAPSHOTS = os.path.join(DATA, "snapshots")
SNAP_DONE = os.path.join(DATA, "snapshot_done.json")
LIGHT_SAVED = os.path.join(DATA, "light_saved.json")      # the camera's own night settings, kept while the white light is on so they can be put back exactly
LIVE_WATCH = os.path.join(DATA, "live.watch")        # the core touches this whenever a screen asks for the live picture      # a Home screen's request / the latest frame for its live view
sys.path.insert(0, ROOT)
from core.rtsp_input import input_args  # noqa: E402  (camera logins stay out of ffmpeg's command line)
from core import watchcontrol  # noqa: E402  (stdlib only: the same checks the core makes)
PAN_SIGN, TILT_SIGN = -1, 1          # screen "left" = a higher pan number on this camera; "up" = a higher tilt number (checked on the real camera)
MODEL = os.path.join(DATA, "models", "yolo11n.pt")
W, H, SW, SH, FPS = 1280, 720, 320, 180, 2
GRAB_TIMEOUT = 25        # seconds without a new picture = the stream stalled
DETECT_EVERY = 1        # detection looks at 2 frames a second. The LIVE view has its own ffmpeg (below), so this loop doesn't carry it.
PAN_SPEED, TILT_SPEED, MOVE_DEADMAN = 0.5, 0.18, 1.4   # hold-to-turn: speeds (fractions of the camera's maximum) and how long it keeps turning after the last 'move' (the app repeats every ~0.6 s)
PIXEL_DELTA, MIN_AREA, CALM_SECONDS = 28, 0.004, 6
SLOT_SECONDS = int(os.environ.get("WATCH_SLOT", "75"))          # how long one stop on a view lasts
SETTLE_SECONDS = 7                                              # frames thrown away while the camera is still turning
EVENT_MAX_HOLD = 240                                            # an event can keep the camera in place this long at most
LOCK_HOURS = (11, 14)                                           # Street only (deliveries)
DELIVERY_HOURS = (11, 14)
LEARNING_DAYS = 14
LAT, LON_WEST = 36.5043, -88.8742                               # Riverside, KY (same town as core/alerts.py); west is NEGATIVE in the sunrise equation
ALL_VIEWS = ["street", "side yard", "raccoon path", "cats area", "treat time", "back door"]
DOOR_VIEWS = {"back door", "treat time", "cats area"}           # a person here = someone at the house
SEEN = {"person": "person", "cat": "cat", "dog": "dog", "bear": "animal", "bird": "bird", "horse": "animal", "sheep": "animal",
        "cow": "animal", "truck": "vehicle", "bus": "vehicle", "car": "vehicle", "motorcycle": "vehicle"}
ALERT_COOLDOWN = {"person_at_door": 600, "package": 300, "delivery": 600, "raccoon": 900, "camera_sos": 20}
# SOS (the owner, 2026-11-16): the white light flashes for about a minute and the owner is texted. NO siren: the TCW30 (firmware 1.3.1) refuses every local request to sound it
# (startManualAlarm, play_alarm, setAlarmConfig all answer METHOD_DO_NOT_EXIST), so the SOS must never claim one. Echo's spoken warning in the ROOM is off (the owner does not want it;
# config/watch.json "sos": {"room_voice": false}); a sound recorded INTO the camera can play from its speaker ("custom_audio_id"). The words below are TRUE on purpose:
# nobody is told police are coming unless they are. (the owner chose: no automatic 911 call.)
SOS_SECONDS = 60
SOS_WARNING = "Attention. You are being recorded, and the homeowner has been alerted."
# What is the animal? Echo's own model (qwen3.5 reads pictures), asked on this Mac only; nothing is sent anywhere.
VISION_URL = "http://127.0.0.1:11434/api/chat"
VISION_MODEL = "qwen3.5:9b-q4_K_M"
LOOK_VIEWS = {"cats area", "treat time", "raccoon path"}        # where a still cat or a raccoon is worth a slow, regular look
CAT_VIEWS = {"cats area", "treat time", "raccoon path", "back door"}


def _spot_views(base: set[str]) -> set[str]:
    """The front camera keeps its own lists. Another camera (patio): the views it has that are named for cats or a raccoon path."""
    if not CAM:
        return base
    return {v for v in load("watch_views.json")["views"] if any(k in v for k in ("raccoon", "racoon", "cat", "patio"))}
SAMPLE_EVERY = 150                                              # seconds between sample looks on one view
MIN_LOOK_GAP = 45                                               # never two looks closer than this (each takes ~7 s of the model)
LOOK_PROMPT = ('This is a security camera picture of a house carport and yard. List every ANIMAL you can see (ignore people, cars, plants). '
               'Reply as JSON only: {"animals":[{"kind":"cat|dog|raccoon|opossum|bird|squirrel|other","color":"short","confidence":0-1,"where":"short"}],"people":0-9}. '
               'If there is no animal, use an empty list. Only say raccoon if you can clearly see a raccoon face mask or ringed tail.')
_last_alert: dict[str, float] = {}


def say(*a) -> None:
    print(dt.datetime.now().strftime("%H:%M:%S"), *a, flush=True)


def load(name: str) -> dict:
    if name in ("watch.json", "watch_views.json", "watch_zones.json"):          # this camera's own config file ("watch-back.json" for the back camera)
        stem, dot, ext = name.partition(".")
        name = f"{stem}{SUFFIX}{dot}{ext}"
    return json.load(open(os.path.join(ROOT, "config", name)))


# ---------------------------------------------------------------- sun (is it dark?)
def sun_times(day: dt.date) -> tuple[dt.datetime, dt.datetime]:
    """Local sunrise/sunset (NOAA 'sunrise equation'; good to a couple of minutes)."""
    n = round(day.toordinal() + 1721424.5 + 0.5 - 2451545.0 + 0.0008)
    jstar = n - LON_WEST / 360.0
    m = (357.5291 + 0.98560028 * jstar) % 360
    mr = math.radians(m)
    c = 1.9148 * math.sin(mr) + 0.02 * math.sin(2 * mr) + 0.0003 * math.sin(3 * mr)
    lam = math.radians((m + c + 180 + 102.9372) % 360)
    jt = 2451545.0 + jstar + 0.0053 * math.sin(mr) - 0.0069 * math.sin(2 * lam)
    sin_d = math.sin(lam) * math.sin(math.radians(23.44))
    cos_d = math.cos(math.asin(sin_d))
    lat = math.radians(LAT)
    cos_w = (math.sin(math.radians(-0.833)) - math.sin(lat) * sin_d) / (math.cos(lat) * cos_d)
    w = math.degrees(math.acos(max(-1.0, min(1.0, cos_w))))
    off = dt.timedelta(seconds=time.localtime().tm_gmtoff)
    to_local = lambda j: dt.datetime(2000, 1, 1, 12) + dt.timedelta(days=j - 2451545.0) + off  # noqa: E731
    return to_local(jt - w / 360.0), to_local(jt + w / 360.0)


def is_dark(t: dt.datetime) -> bool:
    rise, sset = sun_times(t.date())
    return t < rise - dt.timedelta(minutes=15) or t > sset + dt.timedelta(minutes=15)


# ---------------------------------------------------------------- camera (ONVIF) - login never printed
class Camera:
    PT = "http://www.onvif.org/ver20/ptz/wsdl"

    def __init__(self):
        self.c = load("watch.json")["camera"]
        self.views = load("watch_views.json")["views"]
        self.view: str | None = None
        self.ptz = any(v.get("preset_token") for v in self.views.values())      # a fixed camera has no presets and never turns

    def _call(self, body: str) -> str:
        nonce = os.urandom(16)
        created = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        dig = base64.b64encode(hashlib.sha1(nonce + created.encode() + self.c["password"].encode()).digest()).decode()
        hdr = ('<s:Header><Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">'
               f'<UsernameToken><Username>{self.c["username"]}</Username><Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{dig}</Password>'
               f'<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{base64.b64encode(nonce).decode()}</Nonce>'
               f'<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">{created}</Created></UsernameToken></Security></s:Header>')
        env = f'<?xml version="1.0"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">{hdr}<s:Body>{body}</s:Body></s:Envelope>'
        req = urllib.request.Request(f"http://{self.c['ip']}:{self.c['onvif_port']}/onvif/service", data=env.encode(),
                                     headers={"Content-Type": "application/soap+xml"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read().decode("utf-8", "replace")

    def goto(self, view: str) -> bool:
        tok = self.views[view].get("preset_token")
        if not tok:                                                                # a fixed camera (or a view with no saved position): nothing to turn to
            self.view = view
            return True
        try:
            self._call(f'<GotoPreset xmlns="{self.PT}"><ProfileToken>profile_1</ProfileToken><PresetToken>{tok}</PresetToken></GotoPreset>')
        except Exception as e:  # noqa: BLE001
            say("camera move failed:", type(e).__name__)
            return False
        self.view = view
        return True

    def move(self, dx: int, dy: int) -> bool:
        if not self.ptz:
            return False
        """Start turning and keep turning until stop() (or the dead-man timer). dx -1 = look left, +1 = right; dy +1 = up, -1 = down (as you see the picture).
        On this camera a NEGATIVE pan velocity raises the pan number (= looks left) and a POSITIVE tilt velocity looks up (checked on the real camera)."""
        try:
            self._call(f'<ContinuousMove xmlns="{self.PT}" xmlns:tt="http://www.onvif.org/ver10/schema"><ProfileToken>profile_1</ProfileToken>'
                       f'<Velocity><tt:PanTilt x="{dx * PAN_SPEED:.3f}" y="{dy * TILT_SPEED:.3f}"/></Velocity></ContinuousMove>')
        except Exception as e:  # noqa: BLE001
            say("camera move failed:", type(e).__name__)
            return False
        self.view = "custom"
        return True

    def stop(self) -> None:
        try:
            self._call(f'<Stop xmlns="{self.PT}"><ProfileToken>profile_1</ProfileToken><PanTilt>true</PanTilt><Zoom>false</Zoom></Stop>')
        except Exception as e:  # noqa: BLE001
            say("camera stop failed:", type(e).__name__)

    def position(self) -> tuple[float, float] | None:
        try:
            t = self._call(f'<GetStatus xmlns="{self.PT}"><ProfileToken>profile_1</ProfileToken></GetStatus>')
        except Exception:  # noqa: BLE001
            return None
        m = re.search(r'PanTilt[^>]*x="([-\d.]+)"[^>]*y="([-\d.]+)"', t)
        return (float(m.group(1)), float(m.group(2))) if m else None

    def nudge(self, dx: int, dy: int) -> bool:
        """One small step: dx -1 = look left, +1 = right; dy +1 = up, -1 = down (as you see the picture). Stays inside the camera's range."""
        if not self.ptz:
            return False
        pos = self.position()
        if pos is None:
            return False
        x = max(-1.0, min(1.0, pos[0] + PAN_SIGN * dx * watchcontrol.STEP))
        y = max(-1.0, min(1.0, pos[1] + TILT_SIGN * dy * watchcontrol.STEP))
        try:
            self._call(f'<AbsoluteMove xmlns="{self.PT}" xmlns:tt="http://www.onvif.org/ver10/schema"><ProfileToken>profile_1</ProfileToken>'
                       f'<Position><tt:PanTilt x="{x:.4f}" y="{y:.4f}"/></Position></AbsoluteMove>')
        except Exception as e:  # noqa: BLE001
            say("camera nudge failed:", type(e).__name__)
            return False
        self.view = "custom"
        return True

    def rtsp(self, stream: str = "stream2") -> str:
        u = urllib.parse.quote(self.c["username"], safe="")
        p = urllib.parse.quote(self.c["password"], safe="")
        return f"rtsp://{u}:{p}@{self.c['ip']}:{self.c['rtsp_port']}/{stream}"


HEARTBEAT = os.path.join(DATA, "heartbeat.json")


def beat() -> None:
    """Tell scripts/watch_watchdog.py this service's main loop is alive (written about every 15 s while pictures arrive). A service that is running but frozen stops writing this."""
    try:
        tmp = HEARTBEAT + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"ts": time.time(), "pid": os.getpid()}, f)
        os.replace(tmp, HEARTBEAT)
    except OSError:
        pass


def open_stream(url: str) -> subprocess.Popen:
    cmd = ["ffmpeg", "-loglevel", "error", *input_args(url), "-vf", f"fps={FPS},scale={W}:{H}",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- schedule
def read_events(days: int = 21) -> list[dict]:
    p = os.path.join(DATA, "events.jsonl")
    out, cutoff = [], dt.datetime.now() - dt.timedelta(days=days)
    if not os.path.exists(p):
        return out
    for line in open(p):
        try:
            e = json.loads(line)
            if dt.datetime.fromisoformat(e["start"]) >= cutoff:
                out.append(e)
        except Exception:  # noqa: BLE001
            continue
    return out


def phase() -> str:
    p = os.path.join(DATA, "state.json")
    st = json.load(open(p)) if os.path.exists(p) else {}
    if "first_run" not in st:
        st["first_run"] = dt.date.today().isoformat()
        os.makedirs(DATA, exist_ok=True)
        json.dump(st, open(p, "w"))
    days = (dt.date.today() - dt.date.fromisoformat(st["first_run"])).days
    return "learning" if days < LEARNING_DAYS else "routine"


def weights(t: dt.datetime, ph: str, events: list[dict]) -> dict[str, float]:
    own = list(load("watch_views.json")["views"])
    rest = rest_view()
    if rest == "street" and LOCK_HOURS[0] <= t.hour < LOCK_HOURS[1]:
        return {"street": 1.0}
    night = {"raccoon path": 0.60, "street": 0.25, "cats area": 0.075, "back door": 0.075}
    if is_dark(t):
        if all(v in own for v in night):                              # the front camera's own night plan, exactly as before
            return night
        spots = [v for v in own if any(k in v for k in ("raccoon", "racoon", "cat"))]      # another camera: favour its raccoon / cat views after dark
        if spots:
            others_n = [v for v in own if v not in spots and v != rest]
            w = {v: 0.60 / len(spots) for v in spots}
            w[rest] = w.get(rest, 0) + 0.25
            for v in others_n:
                w[v] = 0.15 / len(others_n)
            return w
    others = [v for v in own if v != rest]
    if not others:
        return {rest: 1.0}
    w = {rest: 0.60}
    uniform = 0.40 / len(others)
    if ph == "learning":
        w.update({v: uniform for v in others})
        return w
    seen = {v: 0 for v in others}                                   # cats / people seen at this hour (+-1) on each view
    for e in events:
        if e.get("view") in seen and any(s["what"] in ("cat", "person", "animal") for s in e.get("seen", [])):
            if abs(dt.datetime.fromisoformat(e["start"]).hour - t.hour) <= 1:
                seen[e["view"]] += 1
    total = sum(seen.values())
    for v in others:
        w[v] = 0.40 * (0.5 * (1 / len(others)) + 0.5 * ((seen[v] / total) if total else 1 / len(others)))
    return w


def rest_view() -> str:
    """This camera's own resting view (the front camera: Street). A camera with other views never reaches for the front camera's names."""
    c = load("watch_views.json")
    return c["rest_view"] if c.get("rest_view") in c["views"] else next(iter(c["views"]))


def pick_view(t: dt.datetime, ph: str, events: list[dict]) -> str:
    w = weights(t, ph, events)
    own = set(load("watch_views.json")["views"])                    # the schedule names the front camera's views; keep only the ones THIS camera has
    w = {v: x for v, x in w.items() if v in own and x > 0} or {rest_view(): 1.0}
    return random.choices(list(w), weights=list(w.values()))[0]


# ---------------------------------------------------------------- detection
def small_gray(frame: np.ndarray) -> np.ndarray:
    return np.asarray(Image.fromarray(frame).convert("L").resize((SW, SH), Image.BILINEAR), dtype=np.int16)


def detect(model, frame: np.ndarray) -> list[dict]:
    r = model(frame, verbose=False, conf=0.25, imgsz=1280)[0]
    out = []
    for b in r.boxes:
        name = model.names[int(b.cls)]
        if name in SEEN:
            x1, y1, x2, y2 = (round(float(v)) for v in b.xyxy[0])
            out.append({"what": SEEN[name], "conf": round(float(b.conf), 2), "box": [x1, y1, x2, y2]})
    return out


def score(dets: list[dict]) -> float:
    return sum(d["conf"] * (2 if d["what"] == "person" else 1) for d in dets if d["what"] != "vehicle")


def save_jpg(frame: np.ndarray, folder: str, stem: str) -> str:
    os.makedirs(folder, exist_ok=True)
    name = f"{stem}.jpg"
    Image.fromarray(frame).save(os.path.join(folder, name), quality=88)
    return name


# ---------------------------------------------------------------- alerts
def text_owner(kind: str, message: str, urgent: bool = False) -> None:
    """Text to OWNER only, through the shared helper (echolink/notify.py: his number + the on/off list live in config/alerts.json,
    one daily cap and no-repeat rule for everything in Echo that texts him)."""
    sys.path.insert(0, ROOT)
    from echolink import notify
    result = notify.send(kind, message, urgent=urgent)
    say("text to the owner:", kind, "->", result)
    if result.startswith("failed"):                                  # Messages was busy or slow (a failed text used to be lost): try again a few times
        def retry() -> None:
            for wait in (45, 150, 400):
                time.sleep(wait)
                r = notify.send(kind, message, urgent=urgent)
                say("text to the owner (retry):", kind, "->", r)
                if not r.startswith("failed"):
                    return
        threading.Thread(target=retry, daemon=True).start()


def alert(kind: str, title: str, text: str, images: list[str], loud: bool = False) -> None:
    """Every alert goes to the tablets' quiet Camera alerts list (data/watch/alerts.jsonl). Only `loud` ones also text the owner."""
    now = time.time()
    if now - _last_alert.get(kind, 0) < ALERT_COOLDOWN.get(kind, 300):
        return
    _last_alert[kind] = now
    rec = {"at": dt.datetime.now().isoformat(timespec="seconds"), "kind": kind, "title": title, "text": text, "images": images, "loud": loud}
    with open(os.path.join(DATA, "alerts.jsonl"), "a") as f:
        f.write(json.dumps(rec) + "\n")
    say("ALERT:", "(loud)" if loud else "(quiet)", title, "-", text)
    if loud:                                                         # in the background: a slow or hung text must NEVER delay the SOS (it did once: ~50 s)
        threading.Thread(target=text_owner, daemon=True, args=(
            {"package": "camera_package", "camera_sos": "camera_sos"}.get(kind, "camera_door_night"),
            ("Echo camera: SOS was pressed. The camera's white light is flashing." if kind == "camera_sos"
             else f"Echo camera: {title}. Open Camera alerts on your tablet to see the picture.")), kwargs={"urgent": kind == "camera_sos"}).start()
    try:                                                          # banner on the Mac (no picture, no text leaves the Mac)
        subprocess.run(["osascript", "-e", f'display notification "{text[:120]}" with title "Echo: {title}"'], timeout=5, capture_output=True)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- package check
def find_new_object(ref: np.ndarray, cur: np.ndarray) -> tuple[int, int, int, int] | None:
    """Box around the biggest NEW thing lying in the lower part of the picture, or None. Brightness-matched so dusk/clouds don't fool it."""
    a = cv2.GaussianBlur(cv2.cvtColor(ref, cv2.COLOR_RGB2GRAY), (9, 9), 0).astype(np.float32)
    b = cv2.GaussianBlur(cv2.cvtColor(cur, cv2.COLOR_RGB2GRAY), (9, 9), 0).astype(np.float32)
    b *= (a.mean() + 1) / (b.mean() + 1)
    d = (np.abs(a - b) > 38).astype(np.uint8) * 255
    d[: int(H * 0.40)] = 0                                         # sky / trees / glass reflections: ignore the top
    d = cv2.morphologyEx(d, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    d = cv2.dilate(d, np.ones((15, 15), np.uint8))
    cnts, _ = cv2.findContours(d, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best = max(cnts, key=cv2.contourArea, default=None)
    if best is None or cv2.contourArea(best) < 0.012 * W * H:
        return None
    x, y, w, h = cv2.boundingRect(best)
    return x, y, x + w, y + h


def zoom_crop(frame: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    x1, y1, x2, y2 = box
    pw, ph = int((x2 - x1) * 0.4) + 20, int((y2 - y1) * 0.4) + 20
    x1, y1, x2, y2 = max(x1 - pw, 0), max(y1 - ph, 0), min(x2 + pw, W), min(y2 + ph, H)
    crop = Image.fromarray(frame[y1:y2, x1:x2])
    scale = min(1280 / crop.width, 960 / crop.height, 4.0)
    return np.asarray(crop.resize((int(crop.width * scale), int(crop.height * scale)), Image.LANCZOS))


H264_PORT_FILE = os.path.join(DATA, "h264.port")


class H264Server:
    """The camera's own H.264 video, passed through untouched (no re-encoding) as an MPEG-TS stream over plain HTTP on THIS Mac only (127.0.0.1).
    The core relays it to Echo Link and the tablet app plays it with the tablet's hardware video decoder. The camera's login stays in this service:
    ffmpeg is started here, the core and the app never see it. One ffmpeg per viewer, at most MAX_VIEWERS at once (the camera allows only a few video connections),
    and it is killed the moment the viewer goes away."""
    MAX_VIEWERS = 2

    def __init__(self, cam: "Camera") -> None:
        import http.server
        self.cam, self.slots = cam, threading.BoundedSemaphore(self.MAX_VIEWERS)
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"                     # no chunking: the stream just ends when ffmpeg ends

            def log_message(self, *a) -> None:                # quiet: the URL has no secrets, but there is nothing worth logging per request
                pass

            def do_GET(self) -> None:
                if not self.path.startswith("/h264"):
                    self.send_error(404)
                    return
                stream = "stream1" if "stream=1" in self.path else "stream2"
                if not outer.slots.acquire(blocking=False):
                    self.send_error(503, "Too many viewers")
                    return
                proc = None
                try:
                    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-flags", "low_delay", *input_args(outer.cam.rtsp(stream), low_delay=True),
                           "-an", "-c:v", "copy", "-bsf:v", "dump_extra", "-muxdelay", "0", "-muxpreload", "0", "-flush_packets", "1", "-f", "mpegts", "pipe:1"]
                    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    while True:
                        chunk = proc.stdout.read(8192)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    if proc is not None:
                        proc.kill()
                        proc.wait()
                    outer.slots.release()

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        with open(H264_PORT_FILE, "w") as f:                  # the core reads this to find the stream (a port number, no secret)
            f.write(str(self.httpd.server_address[1]))

    def start(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        say("H.264 stream ready on 127.0.0.1:%d" % self.httpd.server_address[1])


class Watcher:
    def __init__(self):
        from ultralytics import YOLO
        self.cam = Camera()
        self.model = YOLO(MODEL)
        self.model.predict(np.zeros((H, W, 3), dtype=np.uint8), verbose=False, imgsz=1280)
        self.proc: subprocess.Popen | None = None
        self.refs: dict[str, tuple[float, np.ndarray]] = {}       # last calm picture per view: (time, frame)
        self.events = read_events()
        self.events_at = time.time()
        self.last_look, self.last_sample, self.stale = 0.0, {}, False
        self.hold: dict | None = None                           # a person pointed the camera somewhere from a Home screen: {'view', 'until'}
        self.last_live, self.n = 0.0, 0
        self.interrupt = False                                  # the helper thread sets this when a request changes what the camera should do: the current stop ends
        self.moving_until = 0.0                                 # hold-to-turn dead-man: if no new 'move' arrives by then, the camera is told to stop
        self.live_proc: subprocess.Popen | None = None          # ffmpeg writing the live picture straight to data/watch/live.jpg while somebody watches
        self.live_started = 0.0
        self.light_until = 0.0                                  # when the white light switches itself off
        self.sos_active, self.sos_stop, self.sos_until = False, False, 0.0
        self._tapo = None                                       # Tapo's own control channel (pytapo), made on first use
        self.tapo_lock = threading.Lock()
        try:                                                    # a command file left from before a restart is old news
            self.cmd_seen = os.path.getmtime(CMD)
        except OSError:
            self.cmd_seen = 0.0
        os.makedirs(REFS, exist_ok=True)
        for v in ("back door", "treat time"):                     # survive restarts
            p = os.path.join(REFS, v.replace(" ", "_") + ".jpg")
            if os.path.exists(p) and time.time() - os.path.getmtime(p) < 6 * 3600:
                self.refs[v] = (os.path.getmtime(p), np.asarray(Image.open(p).convert("RGB")))

    # -- frames
    def grab(self) -> np.ndarray | None:
        """One picture from ffmpeg. 2026-11-18: this used to be a plain blocking read, and when the camera's stream stalled without closing (found at 11:31: no detections for four hours while the
        helper thread still answered commands) it waited forever. Now a picture that has not arrived within GRAB_TIMEOUT seconds counts as a lost stream: reconnect."""
        need = W * H * 3
        if not self.proc:
            self.reconnect()
            return None
        fd = self.proc.stdout.fileno()
        buf = bytearray()
        deadline = time.time() + GRAB_TIMEOUT
        while len(buf) < need:
            left = deadline - time.time()
            if left <= 0:
                say("camera stream stalled for", GRAB_TIMEOUT, "s: reconnecting")
                self.reconnect()
                return None
            ready, _, _ = select.select([fd], [], [], min(left, 5.0))
            if not ready:
                continue
            chunk = os.read(fd, need - len(buf))                       # the file descriptor only: never mixed with the buffered reader
            if not chunk:
                self.reconnect()
                return None
            buf += chunk
        if time.time() - getattr(self, "_beat_t", 0) > 15:
            self._beat_t = time.time()
            beat()
        return np.frombuffer(bytes(buf), dtype=np.uint8).reshape(H, W, 3)

    def reconnect(self) -> None:
        if self.proc:
            self.proc.kill()
        time.sleep(5)
        self.proc = open_stream(self.cam.rtsp())

    def go(self, view: str) -> None:
        if view != "custom" and self.cam.view != view and self.cam.goto(view):
            say("camera ->", view)
        end = time.time() + (3 if view == "custom" else SETTLE_SECONDS)       # throw away frames while it turns (a small nudge settles faster)
        while time.time() < end:
            f = self.grab()
            if f is not None:
                self.live(f)                                          # keep showing pictures while it turns: you see it pan in real time

    # -- one stop on one view
    def dwell(self, view: str, seconds: float) -> dict | None:
        """Watch the current view. Returns {'person_on_street': True} when a delivery check should follow."""
        self.go(view)
        t0, prev, ev, post = time.time(), None, None, None
        calm_frame = None
        while True:
            if self.interrupt:                                         # a request arrived (the helper thread handled it): end this stop, the new hold takes over
                self.interrupt = False
                break
            held = ev is not None and time.time() - ev["start_ts"] < EVENT_MAX_HOLD
            if time.time() - t0 >= seconds and not held:
                break
            frame = self.grab()
            if frame is None:
                prev = None
                continue
            self.live(frame)
            self.n += 1
            if self.n % DETECT_EVERY:                                   # detection looks at every third frame (2 a second), the live view at all of them
                continue
            if self.stale:                                              # the model took several seconds: frames queued up, start fresh
                self.stale, prev = False, None
                continue
            if view in _spot_views(LOOK_VIEWS) and ev is None and time.time() - self.last_sample.get(view, 0) > SAMPLE_EVERY \
                    and time.time() - self.last_look > MIN_LOOK_GAP:
                self.last_sample[view] = time.time()
                self.look(view, frame)                                  # a cat lying still never moves enough to be an "event"
                continue
            gray = small_gray(frame)
            now = dt.datetime.now()
            if prev is not None:
                changed = float((np.abs(gray - prev) > PIXEL_DELTA).mean())
                if changed >= MIN_AREA:
                    dets = detect(self.model, frame)
                    if ev is None:
                        ev = {"start": now, "start_ts": time.time(), "last": now, "seen": {}, "best": -1.0, "snap": None}
                    ev["last"] = now
                    for d in dets:
                        k = (d["what"], )
                        ev["seen"][k] = max(ev["seen"].get(k, 0), d["conf"])
                    s = score(dets)
                    if dets and (ev["snap"] is None or s > ev["best"]):
                        ev["best"] = s
                        ev["snap"] = save_jpg(frame, SNAPS, f"{now:%Y%m%d-%H%M%S}-{view.replace(' ', '_')}")
                    self.on_detection(view, dets, frame, ev)
                    calm_frame = None
                elif ev and (now - ev["last"]).total_seconds() >= CALM_SECONDS:
                    post = self.close_event(view, ev) or post
                    ev = None
                elif ev is None:
                    calm_frame = frame
            prev = gray
        if ev:
            post = self.close_event(view, ev) or post
        if calm_frame is not None and view in ("back door", "treat time"):       # remember how the doorstep looks when quiet
            self.refs[view] = (time.time(), calm_frame.copy())
            Image.fromarray(calm_frame).save(os.path.join(REFS, view.replace(" ", "_") + ".jpg"), quality=88)
        return post

    def on_detection(self, view: str, dets: list[dict], frame: np.ndarray, ev: dict) -> None:
        near = DOOR_VIEWS if not CAM else set(load("watch_views.json")["views"])     # another camera (patio): a person on ANY of its views is near the house
        if view in near and any(d["what"] == "person" and d["conf"] >= 0.5 for d in dets):
            snap = ev["snap"] or save_jpg(frame, SNAPS, f"{dt.datetime.now():%Y%m%d-%H%M%S}-door")
            alert("person_at_door", "Someone at the back door" if not CAM else f"Someone near the house ({CAM} camera)", f"A person was seen on the '{view}' camera view" + (f" of the {CAM} camera." if CAM else "."), [snap],
                  loud=is_dark(dt.datetime.now()))                      # by day it is usually family: quiet list only
        if view != "street" and any(d["what"] in ("cat", "dog", "animal", "bird") for d in dets) and time.time() - self.last_look > MIN_LOOK_GAP:
            self.look(view, frame)                                      # the quick detector saw something animal-shaped: ask the model what

    def close_event(self, view: str, ev: dict) -> dict | None:
        seen = [{"what": k[0], "best_conf": c} for k, c in sorted(ev["seen"].items())]
        names = ", ".join(sorted({s["what"] for s in seen})) or "movement"
        rec = {"type": "motion", "view": view, "start": ev["start"].isoformat(timespec="seconds"),
               "end": ev["last"].isoformat(timespec="seconds"), "seconds": round((ev["last"] - ev["start"]).total_seconds(), 1),
               "summary": f"{names} on {view}", "seen": seen, "snap": ev["snap"]}
        if not seen:
            return None                                                 # plain movement (leaves, wind): not worth keeping
        with open(os.path.join(DATA, "events.jsonl"), "a") as f:
            f.write(json.dumps(rec) + "\n")
        say("event:", rec["summary"], rec["snap"])
        if view == "street" and DELIVERY_HOURS[0] <= ev["start"].hour < DELIVERY_HOURS[1] \
                and any(s["what"] in ("person", "vehicle") and s["best_conf"] >= 0.5 for s in seen) and rec["seconds"] >= 4:
            return {"person_on_street": True}
        return None

    # -- what animal is it? (Echo's own model, local)
    def look(self, view: str, frame: np.ndarray) -> None:
        self.last_look, self.stale = time.time(), True
        try:
            im = Image.fromarray(frame)
            im.thumbnail((1024, 1024))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
            sys.path.insert(0, ROOT)
            from echolink import vision                                 # this Mac first, the tower as backup (11-24: the old model was gone, ~4,000 failed looks)
            res = vision.ask_json(buf.getvalue(), LOOK_PROMPT)
        except Exception as e:  # noqa: BLE001
            say("animal look failed:", type(e).__name__)
            return
        self.record_animals(view, frame, res if isinstance(res, dict) else {})

    def record_animals(self, view: str, frame: np.ndarray, res: dict) -> None:
        now = dt.datetime.now()
        sharp = float(cv2.Laplacian(cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
        try:
            people = int(res.get("people") or 0)
        except (TypeError, ValueError):
            people = 0
        snap = None
        for a in (x for x in (res.get("animals") or []) if isinstance(x, dict)):
            try:
                conf = float(a.get("confidence") or 0)
            except (TypeError, ValueError):
                continue
            said = str(a.get("kind", "other")).lower()[:20]
            if conf < 0.5:
                continue
            kind = "cat" if said == "dog" and view in _spot_views(CAT_VIEWS) else said        # the household has cats; a loafing cat can read as a dog
            snap = snap or save_jpg(frame, SNAPS, f"{now:%Y%m%d-%H%M%S}-{kind}")
            rec = {"at": now.isoformat(timespec="seconds"), "view": view, "kind": kind, "said": said, "color": str(a.get("color", ""))[:30],
                   "conf": round(conf, 2), "people": people, "sharp": round(sharp), "snap": snap}
            with open(os.path.join(DATA, "animals.jsonl"), "a") as f:
                f.write(json.dumps(rec) + "\n")
            say("animal:", kind, f"({a.get('color', '')}, {conf:.2f}) on", view, snap)
            if kind == "raccoon" and conf >= 0.7:
                alert("raccoon", "Possible raccoon", f"A raccoon-like animal was seen on the '{view}' view. Open the picture to check.", [snap])

    # -- delivery: look at the steps / back door and compare with the last quiet picture
    def delivery_check(self) -> None:
        say("delivery check: waiting for the visitor to leave")
        time.sleep(20)
        found = None
        for view in ("treat time", "back door"):
            ref = self.refs.get(view)
            if not ref or time.time() - ref[0] > 6 * 3600:
                say("no recent quiet picture of", view, "- skipping")
                continue
            self.go(view)
            frame = None
            for _ in range(3):                                          # wait while a person is still standing there
                frame = self.grab()
                if frame is not None and not any(d["what"] == "person" for d in detect(self.model, frame)):
                    break
                time.sleep(15)
            if frame is None:
                continue
            box = find_new_object(ref[1], frame)
            if box:
                found = (view, frame, box)
                break
        if found:
            view, frame, box = found
            stem = f"{dt.datetime.now():%Y%m%d-%H%M%S}-package"
            full = save_jpg(frame, ALERTS, stem + "-full")
            crop = save_jpg(zoom_crop(frame, box), ALERTS, stem + "-zoom")
            alert("package", "A package may have been delivered", f"Something new is on the '{view}' view (see the zoomed picture).", [crop, full], loud=True)
        else:
            rec = {"at": dt.datetime.now().isoformat(timespec="seconds"), "kind": "delivery_check", "text": "visitor on street; nothing new found at the steps or back door"}
            with open(os.path.join(DATA, "alerts.jsonl"), "a") as f:
                f.write(json.dumps(rec) + "\n")
            say("delivery check: nothing new")

    # -- the camera's white light (full-colour night light) and snapshots. Each runs on its own thread so a slow call never delays turning.
    def tapo(self):
        from pytapo import Tapo
        with self.tapo_lock:
            if self._tapo is None:
                c = self.cam.c
                self._tapo = Tapo(c["ip"], c["username"], c["password"])
            return self._tapo

    def set_light(self, on: bool, minutes: int = 10) -> None:
        """On = night-vision mode 'white light' + forced night; the camera's own settings are saved first so Off (or a restart) puts them back exactly."""
        try:
            t = self.tapo()
            if on:
                if not os.path.exists(LIGHT_SAVED):
                    saved = {"night_vision_mode": t.getNightVisionModeConfig()["image"]["switch"]["night_vision_mode"], "day_night": t.getDayNightMode()}
                    json.dump(saved, open(LIGHT_SAVED, "w"))
                t.setNightVisionModeConfig("wtl_night_vision")
                t.setDayNightMode("on")
                self.light_until = time.time() + minutes * 60
                say("white light on, for up to", minutes, "minutes")
            else:
                self.restore_light()
        except Exception as e:  # noqa: BLE001
            say("light failed:", type(e).__name__)
            self._tapo = None
        self.status(self.hold["view"] if self.hold else (self.cam.view or rest_view()), phase())

    def restore_light(self) -> None:
        try:
            saved = json.load(open(LIGHT_SAVED))
        except (OSError, ValueError):
            self.light_until = 0.0
            return
        try:
            t = self.tapo()
            t.setNightVisionModeConfig(saved["night_vision_mode"])
            t.setDayNightMode(saved["day_night"])
            os.remove(LIGHT_SAVED)
            self.light_until = 0.0
            say("white light off: the camera's own settings are back")
        except Exception as e:  # noqa: BLE001
            say("restoring the light failed (will try again):", type(e).__name__)
            self._tapo = None
            self.light_until = time.time() + 15

    def warning_file(self) -> str:
        """The spoken warning, recorded ONCE (Echo's voice, made louder) and kept, so an SOS starts talking at once and does not depend on the voice service at that moment.
        Falls back to the Mac's own voice if Echo's isn't available."""
        import wave
        path = os.path.join(DATA, "sos_warning_loud.wav")
        if os.path.exists(path) and os.path.getsize(path) > 10000:
            return path
        try:
            req = urllib.request.Request("http://127.0.0.1:8765/api/tts/stream", data=json.dumps({"text": SOS_WARNING}).encode(), headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=40) as r:
                rate = int(r.headers.get("X-Sample-Rate") or 24000)
                pcm = np.frombuffer(r.read(), dtype=np.int16).astype(np.float32)
            if len(pcm) < 4800 or float(np.abs(pcm).max()) < 200:
                raise ValueError("no audio")
            pcm = np.clip(pcm * (0.95 * 32767 / float(np.abs(pcm).max())), -32767, 32767).astype(np.int16)         # as loud as the file can be without distorting
            with wave.open(path, "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm.tobytes())
            return path
        except Exception as e:  # noqa: BLE001
            say("SOS: Echo's voice wasn't available for the warning, using the Mac's voice:", type(e).__name__)
            alt = os.path.join(DATA, "sos_warning_mac.aiff")
            if not (os.path.exists(alt) and os.path.getsize(alt) > 10000):
                subprocess.run(["say", "-o", alt, SOS_WARNING], timeout=30)
            return alt

    def speak_warning(self) -> None:
        """Play the warning on the Mac's speakers. The Mac's volume is raised for it (at least 85%, unmuted) and put back EXACTLY afterwards."""
        old = None
        try:
            r = subprocess.run(["osascript", "-e", 'set v to get volume settings\nreturn (output volume of v as text) & "," & (output muted of v as text)'], capture_output=True, text=True, timeout=10)
            vol, muted = r.stdout.strip().split(",")
            old = (int(vol), muted == "true")
            subprocess.run(["osascript", "-e", f"set volume output volume {max(old[0], 85)}\nset volume without output muted"], timeout=10)
        except Exception:  # noqa: BLE001
            old = None
        try:
            subprocess.run(["afplay", self.warning_file()], timeout=40)
        except Exception as e:  # noqa: BLE001
            say("SOS: could not play the warning:", type(e).__name__)
        finally:
            if old is not None:
                try:
                    subprocess.run(["osascript", "-e", f"set volume output volume {old[0]}" + ("\nset volume with output muted" if old[1] else "")], timeout=10)
                except Exception:  # noqa: BLE001
                    pass

    def sos_voice(self) -> None:
        while self.sos_active and not self.sos_stop:                     # the warning, again and again (about every 8 s) for as long as the SOS lasts
            self.speak_warning()
            for _ in range(12):
                if self.sos_stop or not self.sos_active:
                    return
                time.sleep(0.25)

    def sos_camera_sound(self, audio_id: int) -> None:
        """Play the camera's own recorded sound (id = its slot in the Tapo app) from the camera's speaker, again every ~12 s, until the SOS ends. Its own login, so it
        never shares a connection with the flashing."""
        t = None
        try:
            from pytapo import Tapo
            c = self.cam.c
            t = Tapo(c["ip"], c["username"], c["password"])
            while self.sos_active and not self.sos_stop:
                t.testUsrDefAudio(audio_id, True)
                for _ in range(48):
                    if self.sos_stop or not self.sos_active:
                        break
                    time.sleep(0.25)
        except Exception as e:  # noqa: BLE001
            say("SOS: the camera's own sound failed:", type(e).__name__)
        finally:
            try:
                if t is not None:
                    t.testUsrDefAudio(audio_id, False)                   # always tell the camera to stop playing
            except Exception:  # noqa: BLE001
                pass

    def run_sos(self) -> None:
        """Flash the camera's white lamp by switching day/night mode (the camera's own 'light alarm' can't be set to light-only on this firmware and would sound the
        siren). The camera's own settings are saved first and ALWAYS put back at the end, however it ends."""
        if self.sos_active:
            return
        self.sos_active, self.sos_stop = True, False
        self.sos_until = time.time() + SOS_SECONDS
        self.light_until = 0.0
        say("SOS: flashing the white light for", SOS_SECONDS, "seconds (no siren: this camera refuses to sound it from here)")
        alert("camera_sos", "SOS pressed", "SOS was pressed. The camera's white light is flashing. (This camera can't sound its siren from here, and nobody is called.)", [], loud=True)
        self.status(self.hold["view"] if self.hold else (self.cam.view or rest_view()), phase())
        sos_cfg = (load("watch.json").get("sos") or {})                  # config/watch.json: {"sos": {"room_voice": false, "custom_audio_id": null}}
        if sos_cfg.get("room_voice"):                                    # Echo's warning in the room (the owner: NOT wanted, so off by default)
            threading.Thread(target=self.sos_voice, daemon=True).start()
        audio_id = sos_cfg.get("custom_audio_id")                         # a sound recorded INTO the camera (in the Tapo app): plays from the camera's own speaker, outside
        if isinstance(audio_id, int) and not isinstance(audio_id, bool):
            threading.Thread(target=self.sos_camera_sound, args=(audio_id,), daemon=True).start()
        try:
            t = self.tapo()
            if not os.path.exists(LIGHT_SAVED):
                json.dump({"night_vision_mode": t.getNightVisionModeConfig()["image"]["switch"]["night_vision_mode"], "day_night": t.getDayNightMode()}, open(LIGHT_SAVED, "w"))
            t.setNightVisionModeConfig("wtl_night_vision")
            on = False
            while time.time() < self.sos_until and not self.sos_stop:
                on = not on
                t.setDayNightMode("on" if on else "off")
                time.sleep(0.4)
        except Exception as e:  # noqa: BLE001
            say("SOS flashing problem:", type(e).__name__)
            self._tapo = None
        finally:
            self.sos_active = False
            self.restore_light()
            say("SOS ended; the camera's settings are back")
            self.status(self.hold["view"] if self.hold else (self.cam.view or rest_view()), phase())

    def take_snapshot(self, cid: str) -> None:
        """A full-quality still (1080p) from the camera, kept in data/watch/snapshots; the core waits for snapshot_done.json with the same id."""
        os.makedirs(SNAPSHOTS, exist_ok=True)
        name = f"{dt.datetime.now():%Y%m%d-%H%M%S}-snapshot.jpg"
        out = os.path.join(SNAPSHOTS, name)
        ok = False
        try:
            r = subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", *input_args(self.cam.rtsp("stream1")),
                                "-frames:v", "1", "-q:v", "2", out], capture_output=True, timeout=20)
            ok = r.returncode == 0 and os.path.getsize(out) > 1000
        except Exception:  # noqa: BLE001
            ok = False
        if not ok and os.path.exists(LIVE):                          # fall back to the live picture rather than nothing
            try:
                shutil.copy(LIVE, out)
                ok = True
            except OSError:
                ok = False
        tmp = SNAP_DONE + f".{threading.get_ident()}.tmp"
        json.dump({"id": cid, "ok": ok, "name": name if ok else ""}, open(tmp, "w"))
        os.replace(tmp, SNAP_DONE)
        say("snapshot", "saved" if ok else "FAILED", name if ok else "")

    # -- requests from the Home screens / the app (checked by the core AND here). Handled by a helper thread that polls every 50 ms, so the
    #    video loop never delays a button press, and hold-to-turn stops by itself if the app goes quiet.
    def handle_command(self) -> None:
        try:
            mt = os.path.getmtime(CMD)
        except OSError:
            return
        if mt <= self.cmd_seen:
            return
        self.cmd_seen = mt
        try:
            raw = json.load(open(CMD))
            cmd = watchcontrol.validate(raw, self.cam.views)
        except (OSError, ValueError):
            raw, cmd = {}, None
        if cmd is None or time.time() - mt > 120:
            say("ignored a camera request (not valid or too old)")
            return
        now = time.time()
        if cmd["do"] == "snapshot":
            threading.Thread(target=self.take_snapshot, args=(str(raw.get("id", "")),), daemon=True).start()
            return
        if cmd["do"] == "light":
            threading.Thread(target=self.set_light, args=(cmd["on"], cmd["minutes"]), daemon=True).start()
            return
        if cmd["do"] == "sos":
            threading.Thread(target=self.run_sos, daemon=True).start()
            return
        if cmd["do"] == "sos_stop":
            self.sos_stop = True
            say("SOS stop requested")
            return
        if cmd["do"] == "move":
            if not self.cam.move(cmd["dx"], cmd["dy"]):
                return
            self.moving_until = now + MOVE_DEADMAN
            was_custom = bool(self.hold and self.hold["view"] == "custom")
            self.hold = {"view": "custom", "until": now + cmd["minutes"] * 60}
            if not was_custom:
                self.interrupt = True
                say("turning", cmd["dx"], cmd["dy"], "- held for", cmd["minutes"], "minutes")
            return
        if self.moving_until:                                       # any other request ends a turn in progress
            self.moving_until = 0.0
            self.cam.stop()
        if cmd["do"] == "stop":
            if self.hold and self.hold["view"] == "custom":
                self.hold["until"] = now + cmd["minutes"] * 60
            return
        if cmd["do"] == "goto":
            self.hold = {"view": cmd["name"], "until": now + cmd["minutes"] * 60}
            say("held on", cmd["name"], "for", cmd["minutes"], "minutes (asked from a screen)")
        elif cmd["do"] == "nudge":
            if not self.cam.nudge(cmd["dx"], cmd["dy"]):
                return
            self.hold = {"view": "custom", "until": now + cmd["minutes"] * 60}
            say("nudged", cmd["dx"], cmd["dy"], "- held for", cmd["minutes"], "minutes")
        else:
            self.hold = None
            say("released: back to the schedule")
        self.interrupt = True
        self.status(self.hold["view"] if self.hold else (self.cam.view or rest_view()), phase())

    def viewing(self) -> bool:
        """Is somebody watching the live picture? Yes for 12 s after a screen or the app last asked for it (they ask about once a second while watching)."""
        try:
            return time.time() - os.path.getmtime(LIVE_WATCH) < 12
        except OSError:
            return False

    def manage_live(self) -> None:
        """Run ffmpeg (15 pictures a second straight to live.jpg, no Python in the loop) only while somebody is watching."""
        running = self.live_proc is not None and self.live_proc.poll() is None
        if self.viewing() and not running and time.time() - self.live_started > 3:
            self.live_started = time.time()
            cmd = ["ffmpeg", "-y", "-nostdin", "-loglevel", "warning", "-flags", "low_delay", *input_args(self.cam.rtsp(), low_delay=True),
                   "-vf", "fps=15,scale=960:540", "-q:v", "7", "-f", "image2", "-update", "1", "-atomic_writing", "1", LIVE]
            self.live_proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=open(os.path.join(DATA, "live_ffmpeg.log"), "w"))
            say("live view started")
        elif not self.viewing() and running:
            self.live_proc.kill()
            self.live_proc = None
            say("live view stopped")

    def helper(self) -> None:
        while True:
            try:
                self.handle_command()
                if self.moving_until and time.time() > self.moving_until:       # the finger lifted (or the app went quiet): stop turning
                    self.moving_until = 0.0
                    self.cam.stop()
                self.manage_live()
                if self.light_until and time.time() > self.light_until:           # the white light never stays on past its time
                    self.light_until = time.time() + 15
                    threading.Thread(target=self.restore_light, daemon=True).start()
            except Exception as e:  # noqa: BLE001
                say("helper:", type(e).__name__)
            time.sleep(0.05)

    def live(self, frame: np.ndarray) -> None:
        """An occasional still for when nobody is watching (one every 15 s) so the live picture is never empty. While somebody watches, ffmpeg does it."""
        if self.live_proc is not None and self.live_proc.poll() is None:
            return
        now = time.time()
        if now - self.last_live < 15:
            return
        self.last_live = now
        try:
            small = cv2.resize(frame, (800, 450), interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", cv2.cvtColor(small, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 68])
            if ok:
                tmp = LIVE + ".py.tmp"
                with open(tmp, "wb") as f:
                    f.write(buf.tobytes())
                os.replace(tmp, LIVE)                                   # a screen never reads a half-written picture
        except OSError:
            pass

    def status(self, view: str, ph: str) -> None:
        hold = ({"view": self.hold["view"], "until": dt.datetime.fromtimestamp(self.hold["until"]).isoformat(timespec="seconds")} if self.hold else None)
        tmp = os.path.join(DATA, f"status.json.{threading.get_ident()}.tmp")
        json.dump({"view": view, "phase": ph, "at": dt.datetime.now().isoformat(timespec="seconds"), "dark": is_dark(dt.datetime.now()), "hold": hold,
                   "light": ({"on": True, "until": dt.datetime.fromtimestamp(self.light_until).isoformat(timespec="seconds")} if os.path.exists(LIGHT_SAVED) and not self.sos_active else None),
                   "sos": ({"on": True, "until": dt.datetime.fromtimestamp(self.sos_until).isoformat(timespec="seconds")} if self.sos_active else None)}, open(tmp, "w"))
        os.replace(tmp, os.path.join(DATA, "status.json"))

    def prune(self) -> None:
        """Pictures go after 10 days, alert pictures after 45, but a picture the Cat Roll can show (an animal sighting in the last 45 days) is kept."""
        cutoff = time.time() - 10 * 86400
        keep: set[str] = set()
        try:
            for line in open(os.path.join(DATA, "animals.jsonl")):
                r = json.loads(line)
                if time.time() - time.mktime(time.strptime(r["at"], "%Y-%m-%dT%H:%M:%S")) < 45 * 86400 and isinstance(r.get("snap"), str):
                    keep.add(r["snap"])
        except (OSError, ValueError, KeyError):
            pass
        try:                                                           # pictures the owner or the loved one pressed Keep on stay for good
            favs = json.load(open(os.path.join(ROOT, "data", "plugins", "store", "home.json"))).get("cat_prefs", {}).get("fav", [])
            keep.update(x for x in favs if isinstance(x, str))
            self.kept = set(x for x in favs if isinstance(x, str))
        except (OSError, ValueError, AttributeError):
            self.kept = set()
        if os.path.isdir(SNAPSHOTS):                                     # pictures you took yourself are kept for 90 days
            for n in os.listdir(SNAPSHOTS):
                p = os.path.join(SNAPSHOTS, n)
                if time.time() - os.path.getmtime(p) > 90 * 86400:
                    os.remove(p)
        for folder in (SNAPS, ALERTS):
            if os.path.isdir(folder):
                for n in os.listdir(folder):
                    p = os.path.join(folder, n)
                    if os.path.getmtime(p) < cutoff and (folder == SNAPS or time.time() - os.path.getmtime(p) > 45 * 86400) and not (folder == SNAPS and (n in keep or n in self.kept)):
                        os.remove(p)

    def run(self, limit: float | None = None) -> None:
        started, last_prune = time.time(), 0.0
        self.proc = open_stream(self.cam.rtsp())
        say("service started; phase", phase())
        if (load("watch.json").get("sos") or {}).get("room_voice"):
            threading.Thread(target=self.warning_file, daemon=True).start()   # only if the room voice is on: record the warning once, so it can talk at once
        if os.path.exists(LIGHT_SAVED):                                  # the service stopped while the white light was on: put the camera back first
            threading.Thread(target=self.restore_light, daemon=True).start()
        threading.Thread(target=self.helper, daemon=True).start()
        try:
            H264Server(self.cam).start()
        except OSError as e:
            say("H.264 stream server did not start:", type(e).__name__)
        try:
            while limit is None or time.time() - started < limit:
                t = dt.datetime.now()
                if time.time() - self.events_at > 600:
                    self.events, self.events_at = read_events(), time.time()
                if time.time() - last_prune > 86400:
                    self.prune(); last_prune = time.time()
                ph = phase()
                if self.hold and time.time() >= self.hold["until"]:
                    say("hold ended: back to the schedule")
                    self.hold = None
                view = self.hold["view"] if self.hold else pick_view(t, ph, self.events)
                self.status(view, ph)
                post = self.dwell(view, 15 if self.hold else SLOT_SECONDS)
                if post and post.get("person_on_street") and not self.hold:      # someone is steering the camera: don't take it away
                    self.delivery_check()
        finally:
            if self.proc:
                self.proc.kill()
            if self.live_proc:
                self.live_proc.kill()
            self.cam.stop()
            if os.path.exists(LIGHT_SAVED):
                self.restore_light()
            self.cam.goto(rest_view())


if __name__ == "__main__":
    Watcher().run(float(sys.argv[1]) if len(sys.argv) > 1 else None)
