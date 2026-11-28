"""Echo Link web apps.

public_app: the phones' door (port 8771, TLS with the pinned certificate, home networks + Tailscale). Only hello,
pairing and sign-in work without a session; everything else needs a signed-in, still-linked phone.
admin_app: the Mac-only page (127.0.0.1:8772, never shared through Tailscale): show a QR code, approve a phone and pick
the owner or the loved one, revoke, history. Browser pages on other sites can't drive it: POSTs need a custom header (blocked
cross-site by CORS) and the Host must be this Mac.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
import secrets
import shutil
import subprocess
import os
import time
from pathlib import Path

import httpx
import segno
import websockets
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse

from documents.store import Documents
from echolink.link import ADMIN_PORT, Link, LinkError
from echolink.callagent import CallAgent, shared_agent, store_name
from echolink import camera, world
from echolink.features import Features
from echolink.macphone import MacPhone, PhoneError, dialable

FEATURES_FILE = Path(os.environ.get("ECHOLINK_FEATURES") or Path(__file__).resolve().parents[1] / "config" / "echolink_features.json")

MAX_BODY = 64 * 1024
MAX_AUDIO = 25 * 1024 * 1024
MAX_CHUNK = 4 * 1024 * 1024
MAX_UPLOAD = 200 * 1024 * 1024
UPLOAD_KEEP_S = 7 * 86400          # unfinished uploads are dropped after a week
CORE = "http://127.0.0.1:8765"
CORE_WS = "ws://127.0.0.1:8765/ws"
FACES = ("neutral", "smiling", "thoughtful", "concerned", "attentive", "joy", "surprised", "sad", "angry", "bewildered")
TO_PHONE_DROP = {"stand_down", "hear", "history"}      # Mac-window matters; phones never get the shared history
log = logging.getLogger("echolink")


def _guard(app: FastAPI) -> None:
    @app.exception_handler(LinkError)
    async def _link_error(_req, e: LinkError):
        return JSONResponse({"error": e.msg}, status_code=e.status)

    @app.middleware("http")
    async def _limit(req: Request, nxt):
        limit = MAX_AUDIO if req.url.path == "/v1/stt" else MAX_CHUNK + 1024 if req.url.path.startswith(
            "/v1/uploads/") else MAX_BODY
        if int(req.headers.get("content-length") or 0) > limit:
            return JSONResponse({"error": "too large"}, status_code=413)
        return await nxt(req)


DOC_MESSAGES = ("doc_account", "doc_connect", "doc_status", "doc_decision", "doc_redo")


def _doc_message(m: dict) -> str | None:
    """The only extra controls a phone may send: about ONE document draft (Core checks it is that person's own).
    Rebuilt field by field, so nothing else can ride along."""
    did = m.get("id")
    if not isinstance(did, str) or not re.fullmatch(r"[A-Za-z0-9-]{8,64}", did):
        return None
    out: dict = {"type": m["type"], "id": did}
    if m["type"] == "doc_account":
        out["ok"] = m.get("ok") is True
    elif m["type"] == "doc_decision":
        out["approve"] = m.get("approve") is True
        out["edit"] = m.get("edit") is True
    elif m["type"] == "doc_redo":
        out["changes"] = str(m.get("changes", ""))[:500]
        out["remember"] = m.get("remember") is not False         # default: remember it for next time
    return json.dumps(out)


def from_phone(raw: str) -> str | None:
    """What a phone may send Echo: something said or typed. The person is NOT taken from the phone (Core uses the one
    the Mac fixed when the phone was linked), and window-only controls are dropped."""
    try:
        m = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(m, dict) and m.get("type") == "stop" and len(m) == 1:
        return json.dumps({"type": "stop"})            # the Stop button: the only control a phone may send
    if isinstance(m, dict) and m.get("type") == "clear_search_history" and len(m) == 1:
        return json.dumps({"type": "clear_search_history"})   # the History bar's "Clear history": whose history is decided by Core, never by the phone
    if isinstance(m, dict) and isinstance(m.get("type"), str) and m["type"] in DOC_MESSAGES:
        return _doc_message(m)                         # the loved one's documents (core/chatdoc.py): confirm account, sign in, approve, redo
    if not isinstance(m, dict) or m.get("type") or not isinstance(m.get("text"), str) or not m["text"].strip():
        return None
    out = {"text": m["text"][:20000]}      # long directives: Core saves them whole (core/directives.py)
    if m.get("how") in ("voice", "typed"):
        out["how"] = m["how"]
    if isinstance(m.get("doc"), str) and re.fullmatch(r"[a-f0-9]{12}", m["doc"]):
        out["doc"] = m["doc"]                        # "ask Echo about this document" (Core checks it is theirs)
    g = m.get("group")
    if isinstance(g, dict):                          # "Echo joins in": Core cleans it again and keeps nothing
        out["group"] = {"with": str(g.get("with", ""))[:40], "asker": "guest" if g.get("asker") == "guest" else "owner",
                        "lines": [{"who": x.get("who"), "text": str(x.get("text", ""))[:400]}
                                  for x in (g.get("lines") or [])[-12:] if isinstance(x, dict)]}
    t = m.get("task")
    if isinstance(t, dict) and t.get("kind") in ("call_prep", "after_call", "text_draft"):
        out["task"] = {"kind": t["kind"], "who": str(t.get("who", ""))[:40]}
    imgs = m.get("images")
    if isinstance(imgs, list) and imgs and all(isinstance(b, str) and len(b) <= 2_000_000 for b in imgs[:3]):
        out["images"] = imgs[:3]                     # Show Echo: Core checks them again and never stores them
        out["camera"] = m["camera"] if m.get("camera") in ("front", "file") else "back"      # "file": a picture chosen in a NewTricks page, not the live camera
    return json.dumps(out)


def to_phone(raw: str) -> str | None:
    try:
        m = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    return None if isinstance(m, dict) and m.get("type") in TO_PHONE_DROP else raw


class Uploads:
    """Chunked, resumable uploads (data/echolink/uploads/<id>/): the device sends pieces at the offset the Mac reports,
    so a dropped connection or an app restart continues where it stopped; the whole file's sha256 is checked."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _m(self, uid: str) -> dict | None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,40}", uid):
            return None
        try:
            return json.loads((self.root / uid / "meta.json").read_text())
        except (OSError, json.JSONDecodeError):
            return None

    def _w(self, m: dict) -> None:
        (self.root / m["id"] / "meta.json").write_text(json.dumps(m))

    def start(self, s: dict, body: dict) -> dict:
        size, sha = int(body.get("size") or 0), str(body.get("sha256", "")).lower()
        if not (0 < size <= MAX_UPLOAD) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise HTTPException(400, "size (up to 200 MB) and sha256 needed")
        if body.get("kind") != "scan":
            raise HTTPException(400, "unknown kind")
        now = time.time()
        for d in list(self.root.iterdir()):                 # resume the same file from the same device; tidy old ones
            m = self._m(d.name)
            if m and now - m["at"] > UPLOAD_KEEP_S:
                shutil.rmtree(d, ignore_errors=True)
            elif m and m["device_id"] == s["device_id"] and m["sha256"] == sha and m["size"] == size:
                return {"upload_id": m["id"], "offset": (d / "data.part").stat().st_size}
        uid = secrets.token_urlsafe(18)
        (self.root / uid).mkdir(mode=0o700)
        (self.root / uid / "data.part").touch(mode=0o600)
        self._w({"id": uid, "device_id": s["device_id"], "user": s["user"], "size": size, "sha256": sha, "at": now,
                 "kind": "scan", "name": str(body.get("name", ""))[:80], "folder": str(body.get("folder", ""))[:40],
                 "tags": [str(t)[:30] for t in (body.get("tags") or [])][:10]})
        return {"upload_id": uid, "offset": 0}

    def status(self, s: dict, uid: str) -> dict:
        m = self._m(uid)
        if not m or m["device_id"] != s["device_id"]:
            raise HTTPException(404, "no such upload")
        return {"offset": (self.root / uid / "data.part").stat().st_size, "size": m["size"]}

    def put(self, s: dict, uid: str, offset: int, chunk: bytes, docs: Documents) -> dict:
        m = self._m(uid)
        if not m or m["device_id"] != s["device_id"]:
            raise HTTPException(404, "no such upload")
        part = self.root / uid / "data.part"
        have = part.stat().st_size
        if offset != have:
            return {"offset": have, "resend_from": have}        # the device continues from here
        if have + len(chunk) > m["size"]:
            raise HTTPException(400, "more than announced")
        with part.open("ab") as f:
            f.write(chunk)
        have += len(chunk)
        if have < m["size"]:
            return {"offset": have}
        h = hashlib.sha256()
        with part.open("rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        if h.hexdigest() != m["sha256"]:
            shutil.rmtree(self.root / uid, ignore_errors=True)
            raise HTTPException(422, "the file arrived damaged; send it again")
        with part.open("rb") as f:
            if f.read(5) != b"%PDF-":
                shutil.rmtree(self.root / uid, ignore_errors=True)
                raise HTTPException(415, "only PDF scans")
        doc = docs.add(m["user"], part, m["name"], m["folder"], m["tags"], m["sha256"])
        shutil.rmtree(self.root / uid, ignore_errors=True)
        return {"offset": have, "done": True, "doc_id": doc["id"]}



OWNER_ONLY_PLUGINS = frozenset({"echo-accumulator"})      # the owner, 2026-11-25: "I only want Echo Accumulator on my tablet": hidden from every other person's tablet and refused if asked for


def for_tablet(v, user: str = "owner"):
    """The tablet's plugin list has Load/Offload only: leave out cards for plugins that aren't built yet (they can't be loaded), and the plugins that are only for the owner's tablet."""
    if isinstance(v, dict) and isinstance(v.get("available"), list):
        v = {**v, "available": [p for p in v["available"] if p.get("status") != "planned"]}
    if isinstance(v, dict) and user != "owner":
        v = {k: ([p for p in x if not (isinstance(p, dict) and p.get("id") in OWNER_ONLY_PLUGINS)] if isinstance(x, list) else x) for k, x in v.items()}
    return v


def public_app(link: Link, core: str = CORE, core_ws: str = CORE_WS, connect=None, docs: Documents | None = None,
               uploads_dir: Path | None = None) -> FastAPI:
    app = FastAPI(title="Echo Link", docs_url=None, redoc_url=None, openapi_url=None)
    features = Features(FEATURES_FILE)
    _guard(app)
    connect = connect or websockets.connect
    docs = docs or Documents()
    uploads = Uploads(uploads_dir or link.data / "uploads")

    def session(authorization: str) -> dict:
        return link.session(authorization.removeprefix("Bearer ").strip())

    @app.get("/v1/hello")
    def hello():
        return link.hello()

    @app.post("/v1/pair/start")
    async def pair_start(req: Request):
        try:
            body = await req.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(400, "send JSON") from None
        if not isinstance(body, dict):
            raise HTTPException(400, "send a JSON object")
        return link.start_pair(body, req.client.host if req.client else "")

    @app.get("/v1/pair/{pair_id}")
    def pair_status(pair_id: str):
        return link.pair_status(pair_id)

    @app.post("/v1/auth/challenge")
    async def challenge(req: Request):
        body = await req.json()
        return link.challenge(str(body.get("device_id", "")))

    @app.post("/v1/auth/session")
    async def sign_in(req: Request):
        b = await req.json()
        return link.sign_in(str(b.get("device_id", "")), str(b.get("challenge", "")), str(b.get("sig", "")))

    @app.get("/v1/me")
    def me(authorization: str = Header("")):
        s = session(authorization)
        d = next(d for d in link.devices() if d["id"] == s["device_id"])
        return {"device_id": d["id"], "user": d["user"], "device": d["name"], "mac": link.identity["name"],
                "features": features.resolve(d["user"], d["id"])}     # the menu this person's device shows (echolink/features.py)

    @app.get("/v1/ping")
    def ping(authorization: str = Header("")):
        session(authorization)
        return {"ok": True}

    @app.websocket("/v1/ws")
    async def conversation(ws: WebSocket):
        """The conversation, passed to Core's /ws as a phone of the linked person. Ends if the phone is removed."""
        try:
            s = link.session(ws.headers.get("authorization", "").removeprefix("Bearer ").strip())
        except LinkError:
            await ws.close(code=4401)
            return
        await ws.accept()
        tag = f"{s['user']}/{id(ws) % 10000}"
        log.info("phone link OPEN %s (from %s)", tag, getattr(ws.client, "host", "?"))      # 11-12: to see a doubled link (a stale one next to a new one) when an answer repeats
        try:
            try:
                core_key = (link.data / "core.key").read_text().strip()      # the core's gateway key: proves this IS the gateway, not a program claiming ?user=
            except OSError:
                core_key = ""
            async with connect(f"{core_ws}?client=phone&user={s['user']}", max_size=8 * 1024 * 1024,
                               ping_interval=None, additional_headers={"X-Echolink-Key": core_key}) as up:
                async def phone_to_core():
                    while True:
                        if (out := from_phone(await ws.receive_text())) is not None:
                            link.session(ws.headers.get("authorization", "").removeprefix("Bearer ").strip())
                            await up.send(out)

                async def core_to_phone():
                    async for raw in up:
                        if (out := to_phone(raw if isinstance(raw, str) else raw.decode())) is not None:
                            await ws.send_text(out)

                tasks = [asyncio.create_task(phone_to_core()), asyncio.create_task(core_to_phone())]
                done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in pending:
                    t.cancel()
                for t in done:
                    if (e := t.exception()) and isinstance(e, LinkError):
                        await ws.close(code=4401)          # removed on the Mac while connected
                        return
        except (OSError, websockets.WebSocketException) as e:
            log.warning("Echo is not answering: %s", type(e).__name__)
            await ws.send_json({"type": "error", "text": "Echo isn't answering on the Mac right now. I'll keep trying."})
        except WebSocketDisconnect:
            pass
        log.info("phone link CLOSED %s", tag)
        try:
            await ws.close()
        except RuntimeError:
            pass

    @app.get("/v1/face/{expression}")
    async def face(expression: str, authorization: str = Header("")):
        """Echo's face for the middle of the ring (front pose, mouth at rest), one picture per feeling. The phone keeps
        a copy so the ring still shows him when the Mac can't be reached."""
        session(authorization)
        if expression not in FACES:
            raise HTTPException(404, "unknown expression")
        async with httpx.AsyncClient(base_url=core, timeout=10) as c:
            r = await c.get(f"/api/face/atlas/frames/C-{expression}-m0-e0.jpg")
        if r.status_code != 200:
            raise HTTPException(503, "face not available")
        return Response(r.content, media_type="image/jpeg")

    # --- uploads and documents (each person sees only their own) ---------------------------------------------------
    @app.post("/v1/uploads")
    async def upload_start(req: Request, authorization: str = Header("")):
        return uploads.start(session(authorization), await req.json())

    @app.get("/v1/uploads/{uid}")
    def upload_status(uid: str, authorization: str = Header("")):
        return uploads.status(session(authorization), uid)

    @app.put("/v1/uploads/{uid}")
    async def upload_put(uid: str, req: Request, authorization: str = Header(""), upload_offset: int = Header(...)):
        s = session(authorization)
        chunk = await req.body()
        if len(chunk) > MAX_CHUNK:
            raise HTTPException(413, "pieces of 4 MB at most")
        return await asyncio.to_thread(uploads.put, s, uid, upload_offset, chunk, docs)

    @app.get("/v1/docs")
    def docs_list(q: str = "", authorization: str = Header("")):
        return {"docs": docs.list(session(authorization)["user"], q[:200])}

    @app.get("/v1/docs/{doc_id}")
    def doc_get(doc_id: str, authorization: str = Header("")):
        user = session(authorization)["user"]
        meta = docs.get(user, doc_id)
        if not meta:
            raise HTTPException(404, "no such document")
        return {**meta, "text": docs.pages(user, doc_id)}

    @app.get("/v1/docs/{doc_id}/{which}")
    def doc_file(doc_id: str, which: str, authorization: str = Header("")):
        p = docs.file(session(authorization)["user"], doc_id, which)
        if not p:
            raise HTTPException(404, "not available")
        return Response(p.read_bytes(), media_type="image/jpeg" if which == "thumb" else "application/pdf")

    @app.patch("/v1/docs/{doc_id}")
    async def doc_edit(doc_id: str, req: Request, authorization: str = Header("")):
        b = await req.json()
        meta = docs.update(session(authorization)["user"], doc_id, b.get("name"), b.get("folder"), b.get("tags"))
        if not meta:
            raise HTTPException(404, "no such document")
        return meta

    @app.delete("/v1/docs/{doc_id}")
    def doc_delete(doc_id: str, authorization: str = Header("")):
        try:
            ok = docs.delete(session(authorization)["user"], doc_id)
        except ValueError:
            ok = False
        if not ok:
            raise HTTPException(404, "no such document")
        return {"deleted": doc_id}

    # --- notes after a call (kept on the Mac, per person; only what the owner chose to save) --------------------------
    notes_root = link.data.parent / "calls"            # data/calls/<person>/notes.jsonl

    @app.post("/v1/calls/notes")
    async def call_note_add(req: Request, authorization: str = Header("")):
        user = session(authorization)["user"]
        b = await req.json()
        text = str(b.get("text", "")).strip()[:8000]
        if not text:
            raise HTTPException(400, "empty note")
        rec = {"id": secrets.token_hex(6), "at": time.strftime("%Y-%m-%d %H:%M"), "who": str(b.get("who", ""))[:40],
               "text": text}
        d = notes_root / user
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (d / "notes.jsonl").open("a") as f:
            f.write(json.dumps(rec) + "\n")
        (d / "notes.jsonl").chmod(0o600)
        return rec

    @app.get("/v1/calls/notes")
    def call_notes(authorization: str = Header("")):
        try:
            lines = (notes_root / session(authorization)["user"] / "notes.jsonl").read_text().splitlines()
        except OSError:
            lines = []
        return {"notes": [json.loads(x) for x in reversed(lines[-200:]) if x.strip()]}

    # --- texts and calls through this Mac (the owner's iPhone number); each one approved on the tablet first ----------
    phone = MacPhone(notes_root)

    def owner_only(authorization: str) -> str:
        user = session(authorization)["user"]
        if user != "owner":
            raise HTTPException(403, "Only the owner's devices can text and call from his number.")
        return user

    def phone_call(fn, *a):
        try:
            return fn(*a)
        except PhoneError as e:
            raise HTTPException(409, str(e))

    @app.get("/v1/phone/contacts")
    async def phone_contacts(authorization: str = Header("")):
        owner_only(authorization)
        return {"contacts": await asyncio.to_thread(phone_call, phone.contacts)}

    @app.post("/v1/phone/text")
    async def phone_text(req: Request, authorization: str = Header("")):
        user = owner_only(authorization)
        b = await req.json()
        if b.get("approved") is not True:
            raise HTTPException(400, "the owner has to approve it first.")
        return await asyncio.to_thread(phone_call, phone.text, user, str(b.get("name", ""))[:80], str(b.get("number", "")),
                                       str(b.get("text", "")))

    @app.post("/v1/phone/call")
    async def phone_dial(req: Request, authorization: str = Header("")):
        user = owner_only(authorization)
        b = await req.json()
        if b.get("approved") is not True:
            raise HTTPException(400, "the owner has to approve it first.")
        return await asyncio.to_thread(phone_call, phone.call, user, str(b.get("name", ""))[:80], str(b.get("number", "")))

    # --- Echo makes the call himself: plan (the owner sees the exact opening) → the owner approves → live transcript ------
    agent = shared_agent(notes_root)

    @app.post("/v1/echocall/plan")
    async def echocall_plan(req: Request, authorization: str = Header("")):
        owner_only(authorization)
        b = await req.json()
        name, number = str(b.get("name", ""))[:80].strip(), str(b.get("number", ""))
        if not name:
            raise HTTPException(400, "Who should Echo call?")
        try:
            num = dialable(number)
        except PhoneError as e:
            raise HTTPException(400, str(e))
        c = await asyncio.to_thread(agent.plan, name, num, str(b.get("request", ""))[:500], bool(b.get("business")))
        return c.public()

    def stock_caller(authorization: str, call_id: str | None = None) -> str:
        """the owner's devices may place any Echo call. the loved one's tablet may place ONLY a store stock check (the Meal Planner), which the owner approved on 2026-11-25; the call goes
        out on the owner's phone line. She cannot text, plan any other kind of call, or start, watch or end a call that is not a stock check."""
        user = session(authorization)["user"]
        if user == "owner":
            return user
        if user == "loved_one" and (call_id is None or getattr(agent.calls.get(call_id), "kind", "") == "stock"):
            return user
        raise HTTPException(403, "Only the owner's devices can text and call from his number.")

    @app.post("/v1/echocall/stock/plan")
    async def echocall_stock_plan(req: Request, authorization: str = Header("")):
        stock_caller(authorization)
        return await asyncio.to_thread(stock_plan, agent, await req.json())

    @app.post("/v1/echocall/{call_id}/start")
    async def echocall_start(call_id: str, req: Request, authorization: str = Header("")):
        stock_caller(authorization, call_id)
        b = await req.json()
        if b.get("approved") is not True:
            raise HTTPException(400, "the owner has to approve it first.")
        facts = b.get("facts") if isinstance(b.get("facts"), dict) else {}
        try:
            return agent.start(call_id, facts, b.get("may_agree") if isinstance(b.get("may_agree"), str) else None).public()
        except KeyError:
            raise HTTPException(404, "no such call")
        except RuntimeError as e:
            raise HTTPException(409, str(e))

    @app.get("/v1/echocall/{call_id}")
    def echocall_status(call_id: str, authorization: str = Header("")):
        stock_caller(authorization, call_id)
        c = agent.calls.get(call_id)
        if not c:
            raise HTTPException(404, "no such call")
        return c.public()

    @app.post("/v1/echocall/{call_id}/end")
    def echocall_end(call_id: str, authorization: str = Header("")):
        stock_caller(authorization, call_id)
        agent.end(call_id)
        return {"ending": call_id}

    @app.get("/v1/phone/lookup")
    async def phone_lookup(q: str = "", authorization: str = Header("")):
        """A place that isn't in the contacts: its number from the web (shown with its source; the owner approves)."""
        owner_only(authorization)
        q = q.strip()[:120]
        if not q:
            raise HTTPException(400, "What should Echo look up?")
        from echolink.lookup import find_number
        return await asyncio.to_thread(find_number, q)

    # --- the side window next to Echo: weather and photos (calendar is the tablet's own; web sources come from Core)
    def dataset_root() -> str:
        import yaml
        try:
            return yaml.safe_load((Path(__file__).resolve().parent.parent / "config" / "storage.yaml").read_text())[
                "dataset_root"]
        except Exception:  # noqa: BLE001
            return "/Volumes/External storage/EchoPersona-Data"

    @app.get("/v1/panel/weather")
    async def panel_weather(authorization: str = Header("")):
        session(authorization)
        from core import noaa
        from echolink import panel
        try:                       # NOAA first (2026-11-12, the owner); Open-Meteo only if NOAA can't be reached, so the card is never blank
            return await asyncio.to_thread(noaa.get)
        except Exception:  # noqa: BLE001
            pass
        try:
            return await asyncio.to_thread(panel.weather)
        except Exception:  # noqa: BLE001
            raise HTTPException(503, "The weather service can't be reached right now.")

    @app.get("/v1/panel/sky")
    async def panel_sky(view: str = "auto", authorization: str = Header("")):
        session(authorization)       # the sky over home + the NASA events Echo last read: Core computes both (the same data as the Mac's sky.html)
        try:
            r = await asyncio.to_thread(httpx.get, f"{CORE}/api/sky", params={"view": view if view in ("auto", "evening", "dawn") else "auto"}, timeout=15)
            r.raise_for_status()
            return r.json()
        except Exception:  # noqa: BLE001
            raise HTTPException(503, "The sky chart can't be made right now.")

    @app.get("/v1/panel/photos")
    async def panel_photos(q: str = "", authorization: str = Header("")):
        session(authorization)
        from echolink import panel
        try:
            return await asyncio.to_thread(panel.photos, dataset_root(), q[:200])
        except FileNotFoundError:
            raise HTTPException(503, "The photo drive isn't connected.")

    # --- the menus: Memories, Discoveries, Notifications, Echo's World (echolink/world.py; read-only views, each also needs its feature on this device)
    def need(authorization: str, feature: str) -> dict:
        s = session(authorization)
        if feature not in features.resolve(s["user"], s["device_id"]):
            raise HTTPException(403, "This isn't switched on for this device.")
        return s

    def core_json(path: str, default):
        try:
            r = httpx.get(world.CORE + path, timeout=10)
            r.raise_for_status()
            return r.json()
        except Exception:  # noqa: BLE001  (Echo's core busy or down: an empty view, not an error)
            return default

    @app.get("/v1/memories")
    async def memories_list(q: str = "", limit: int = 30, authorization: str = Header("")):
        need(authorization, "memories")
        allm = await asyncio.to_thread(core_json, "/api/memory", [])
        return {"memories": world.memories(allm if isinstance(allm, list) else [], q[:200], limit), "total": len(allm) if isinstance(allm, list) else 0}

    @app.get("/v1/discoveries")
    async def discoveries_list(authorization: str = Header("")):
        need(authorization, "discoveries")
        return await asyncio.to_thread(world.discoveries)

    @app.post("/v1/discoveries/{pid}/{decision}")
    async def discoveries_decide(pid: str, decision: str, authorization: str = Header("")):
        need(authorization, "discoveries")
        try:
            return await asyncio.to_thread(world.decide, pid, decision)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except Exception:  # noqa: BLE001
            raise HTTPException(503, "The Dream Bridge can't be reached right now.")

    # --- Echo's friendly greetings (echolink/greet.py): each person can turn THEIR OWN off and back on from the System page (the loved one, 2026-11-18)
    @app.get("/v1/greetings")
    def greetings_get(authorization: str = Header("")):
        s = need(authorization, "system")
        from echolink import greet
        return {"user": s["user"], "on": greet.is_on(Path(__file__).resolve().parents[1], s["user"]) if s["user"] in ("owner", "loved_one") else False, "available": s["user"] in ("owner", "loved_one")}

    @app.post("/v1/greetings")
    async def greetings_set(request: Request, authorization: str = Header("")):
        s = need(authorization, "system")
        from echolink import greet
        body = await request.json()
        if s["user"] not in ("owner", "loved_one") or not isinstance(body, dict) or not isinstance(body.get("on"), bool):
            raise HTTPException(400, "bad request")
        greet.set_on(Path(__file__).resolve().parents[1], s["user"], body["on"])
        return {"user": s["user"], "on": body["on"]}

    @app.get("/v1/notifications")
    async def notifications_list(authorization: str = Header("")):
        s = need(authorization, "notifications")
        goals = (await asyncio.to_thread(core_json, "/api/goals", {})).get("goals", [])
        disc = await asyncio.to_thread(world.discoveries) if s["user"] == "owner" else {}
        return world.notifications(s["user"], disc, goals, cleared=world.cleared_ids(s["user"]))

    @app.post("/v1/notifications/clear")
    async def notifications_clear(authorization: str = Header("")):
        s = need(authorization, "notifications")
        goals = (await asyncio.to_thread(core_json, "/api/goals", {})).get("goals", [])
        disc = await asyncio.to_thread(world.discoveries) if s["user"] == "owner" else {}
        now = world.notifications(s["user"], disc, goals)          # everything showing, ignoring earlier clears
        n = world.clear_all(s["user"], [i["id"] for i in now["items"]])
        return {"cleared": n}

    # --- Camera alerts (feature "camera"): the quiet list from the carport camera service, with pictures (echolink/camera.py)
    @app.get("/v1/camera/alerts")
    async def camera_alerts(cam: str = "", authorization: str = Header("")):
        s = need(authorization, "camera")
        w = camera.watch_dir(cam)
        return camera.alerts(s["user"], w, cleared=camera.cleared_ids(s["user"], w), cam=cam)

    @app.post("/v1/camera/alerts/clear")
    async def camera_alerts_clear(cam: str = "", authorization: str = Header("")):
        s = need(authorization, "camera")
        w = camera.watch_dir(cam)
        return {"cleared": camera.clear_all(s["user"], [i["id"] for i in camera.alerts(s["user"], w, cam=cam)["items"]], w)}

    @app.get("/v1/camera/state")
    async def camera_state(cam: str = "", authorization: str = Header("")):
        need(authorization, "camera")
        camera.watch_dir(cam)
        return await asyncio.to_thread(core_raw, "GET", "/api/watch/state" + (f"?cam={cam}" if cam else ""))

    @app.post("/v1/camera/control")
    async def camera_control(request: Request, authorization: str = Header("")):
        """A button in the app's Camera screen. Only these few fields go on; the Mac checks them again (core/watchcontrol.py)."""
        need(authorization, "camera")
        try:
            b = await request.json()
        except ValueError:
            raise HTTPException(400, "Bad request.")
        body = {k: b.get(k) for k in ("do", "name", "dx", "dy", "minutes", "on") if isinstance(b, dict) and k in b}
        if isinstance(b, dict) and b.get("cam"):
            camera.watch_dir(str(b["cam"]))                                       # refuses anything that is not a camera name
            body["cam"] = str(b["cam"]).strip().lower()
        return await asyncio.to_thread(core_raw, "POST", "/api/watch/control", body)

    @app.post("/v1/camera/snapshot")
    async def camera_snapshot(cam: str = "", authorization: str = Header("")):
        """A full-quality still from the camera, as a JPEG (the Mac keeps a copy too)."""
        need(authorization, "camera")
        camera.watch_dir(cam)
        return await asyncio.to_thread(core_raw, "POST", "/api/watch/snapshot" + (f"?cam={cam}" if cam else ""))

    @app.get("/v1/camera/live")
    async def camera_live(cam: str = "", authorization: str = Header("")):
        """The live picture as a continuous stream, relayed from the Mac's core. Plain pass-through of the bytes."""
        need(authorization, "camera")
        camera.watch_dir(cam)

        async def relay():
            try:
                async with httpx.AsyncClient(timeout=None) as c:
                    async with c.stream("GET", world.CORE + "/api/watch/live" + (f"?cam={cam}" if cam else "")) as r:
                        async for chunk in r.aiter_raw():
                            yield chunk
            except Exception:  # noqa: BLE001
                return
        return StreamingResponse(relay(), media_type="multipart/x-mixed-replace; boundary=frame", headers={"Cache-Control": "no-store"})

    @app.get("/v1/camera/h264")
    async def camera_h264(request: Request, cam: str = "", hq: int = 0, authorization: str = Header("")):
        """The camera's own H.264 video for the tablet's hardware decoder, relayed from the Mac's core (plain pass-through of the bytes)."""
        need(authorization, "camera")
        camera.watch_dir(cam)
        q = [f"cam={cam}"] if cam else []
        if hq:
            q.append("hq=1")

        async def relay():
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(None, connect=5.0)) as c:
                    async with c.stream("GET", world.CORE + "/api/watch/h264" + ("?" + "&".join(q) if q else "")) as r:
                        if r.status_code != 200:
                            return
                        async for chunk in r.aiter_raw():
                            if await request.is_disconnected():
                                return
                            yield chunk
            except Exception:  # noqa: BLE001
                return
        return StreamingResponse(relay(), media_type="video/mp2t", headers={"Cache-Control": "no-store"})

    @app.get("/v1/camera/image/{name}")
    async def camera_image(name: str, cam: str = "", authorization: str = Header("")):
        need(authorization, "camera")
        p = camera.image_path(name, camera.watch_dir(cam))
        if p is None:
            raise HTTPException(404, "No such picture.")
        return Response(p.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    # --- NewTricks plugins: the same list the Mac page shows (Core /api/plugins), the owner's tablet only (feature "newtricks")
    def need_plugin(authorization: str, pid: str) -> dict:
        """The NewTricks gate, plus: a the owner-only plugin does not exist for anyone else."""
        s = need(authorization, "newtricks")
        if pid in OWNER_ONLY_PLUGINS and s["user"] != "owner":
            raise HTTPException(404, "No such plugin.")
        return s

    def core_plugins(method: str, path: str, user: str = "owner"):
        try:
            r = httpx.request(method, world.CORE + path, headers={"x-echo-admin": "1"}, timeout=60)
        except Exception:  # noqa: BLE001
            raise HTTPException(503, "Echo's core can't be reached right now.")
        if r.status_code >= 400:
            try:
                msg = r.json().get("detail", "")
            except ValueError:
                msg = ""
            raise HTTPException(400 if r.status_code == 400 else 502, msg or "That didn't go through.")
        return for_tablet(r.json(), user)

    @app.get("/v1/plugins")
    async def plugins_list(authorization: str = Header("")):
        s = need(authorization, "newtricks")
        return await asyncio.to_thread(core_plugins, "GET", "/api/plugins", s["user"])

    @app.post("/v1/plugins/refresh")
    async def plugins_refresh(authorization: str = Header("")):
        s = need(authorization, "newtricks")
        return await asyncio.to_thread(core_plugins, "POST", "/api/plugins/refresh", s["user"])

    # --- a plugin's own screens on the tablet: the app's web view asks for them here (one tight set of paths; nothing else of the Mac)
    def core_raw(method: str, path: str, body=None):
        try:
            r = httpx.request(method, world.CORE + path, headers={"x-echo-admin": "1"}, json=body, timeout=60)
        except Exception:  # noqa: BLE001
            raise HTTPException(503, "Echo's core can't be reached right now.")
        if r.status_code >= 400:
            raise HTTPException(404 if r.status_code == 404 else 502, "That didn't go through.")
        keep = {k: v for k, v in r.headers.items() if k.lower() in ("content-security-policy", "x-content-type-options", "cache-control")}
        return Response(r.content, media_type=r.headers.get("content-type", "application/octet-stream"), headers=keep)

    @app.get("/v1/plugins/sdk.js")
    async def plugin_sdk(authorization: str = Header("")):
        need(authorization, "newtricks")
        return await asyncio.to_thread(core_raw, "GET", "/api/plugins/sdk.js")

    @app.get("/v1/plugins/{pid}/ui/{rel:path}")
    async def plugin_ui(pid: str, rel: str, authorization: str = Header("")):
        need_plugin(authorization, pid)
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", pid) or not re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", rel) or ".." in rel:
            raise HTTPException(400, "Bad request.")
        return await asyncio.to_thread(core_raw, "GET", f"/api/plugins/{pid}/ui/{rel}")

    @app.get("/v1/watch/image/{name}")
    async def watch_image(name: str, cam: str = "", authorization: str = Header("")):
        """The camera pictures the Home plugin's screens show on a tablet (same feature gate as the plugin screens themselves)."""
        need(authorization, "newtricks")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}\.jpg", name):
            raise HTTPException(400, "Bad request.")
        camera.watch_dir(cam)
        return await asyncio.to_thread(core_raw, "GET", f"/api/watch/image/{name}" + (f"?cam={cam}" if cam else ""))

    @app.post("/v1/plugins/{pid}/call")
    async def plugin_call(pid: str, request: Request, authorization: str = Header("")):
        need_plugin(authorization, pid)
        b = await request.json()
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", pid):
            raise HTTPException(400, "Bad request.")
        return await asyncio.to_thread(core_raw, "POST", f"/api/plugins/{pid}/call", {"tool": str(b.get("tool", ""))[:40], "args": b.get("args") if isinstance(b.get("args"), dict) else {}})

    @app.get("/v1/plugins/{pid}/store")
    async def plugin_store_all(pid: str, authorization: str = Header("")):
        need_plugin(authorization, pid)
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", pid):
            raise HTTPException(400, "Bad request.")
        return await asyncio.to_thread(core_raw, "GET", f"/api/plugins/{pid}/store")

    @app.put("/v1/plugins/{pid}/store/{key}")
    async def plugin_store_put(pid: str, key: str, request: Request, authorization: str = Header("")):
        need_plugin(authorization, pid)
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", pid) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,80}", key):
            raise HTTPException(400, "Bad request.")
        return await asyncio.to_thread(core_raw, "PUT", f"/api/plugins/{pid}/store/{key}", {"value": (await request.json()).get("value")})

    @app.get("/v1/plugins/{pid}/secrets")
    async def plugin_secret_names(pid: str, authorization: str = Header("")):
        need_plugin(authorization, pid)
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", pid):
            raise HTTPException(400, "Bad request.")
        return await asyncio.to_thread(core_raw, "GET", f"/api/plugins/{pid}/secrets")

    @app.put("/v1/plugins/{pid}/secret/{name}")
    async def plugin_secret_put(pid: str, name: str, request: Request, authorization: str = Header("")):
        need_plugin(authorization, pid)
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", pid) or not re.fullmatch(r"[a-z][a-z0-9_]{1,30}", name):
            raise HTTPException(400, "Bad request.")
        return await asyncio.to_thread(core_raw, "PUT", f"/api/plugins/{pid}/secret/{name}", {"value": str((await request.json()).get("value", ""))[:600]})

    @app.delete("/v1/plugins/{pid}/secret/{name}")
    async def plugin_secret_clear(pid: str, name: str, authorization: str = Header("")):
        need_plugin(authorization, pid)
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", pid) or not re.fullmatch(r"[a-z][a-z0-9_]{1,30}", name):
            raise HTTPException(400, "Bad request.")
        return await asyncio.to_thread(core_raw, "DELETE", f"/api/plugins/{pid}/secret/{name}")

    @app.get("/v1/tower")
    async def tower_status(authorization: str = Header("")):
        need(authorization, "newtricks")
        return await asyncio.to_thread(core_raw, "GET", "/api/tower")

    @app.post("/v1/plugins/{pid}/{action}")
    async def plugins_change(pid: str, action: str, authorization: str = Header("")):
        s_user = need_plugin(authorization, pid)["user"]
        if action not in ("load", "offload") or not pid.replace("-", "").isalnum() or len(pid) > 40:
            raise HTTPException(400, "Bad request.")
        return await asyncio.to_thread(core_plugins, "POST", f"/api/plugins/{pid}/{action}", s_user)

    # --- the lines Echo says again and again (echolink/voicestats.py): the owner's tablet keeps his voice for just those
    freq_cache: dict = {"at": 0.0, "phrases": []}

    @app.get("/v1/voice/frequent")
    async def voice_frequent(authorization: str = Header("")):
        s = session(authorization)
        from echolink import voicestats
        if s["user"] != "owner":
            return {"voice": voicestats.voice_token(), "phrases": []}
        if time.time() - freq_cache["at"] > 3600:
            freq_cache["phrases"] = await asyncio.to_thread(voicestats.survey)
            freq_cache["at"] = time.time()
        return {"voice": voicestats.voice_token(), "phrases": freq_cache["phrases"]}

    world_photos = {"busy": False}

    @app.get("/v1/world")
    async def world_view(authorization: str = Header("")):
        s = need(authorization, "world")
        from echolink import panel
        try:
            weather = await asyncio.to_thread(panel.weather)
        except Exception:  # noqa: BLE001
            weather = {}
        photos = {}
        if s["user"] == "owner" and not world_photos["busy"]:
            # 2026-11-15: the external drive stopped answering and Echo's World hung on the photo index (the tablet looked frozen). Wait 4 s at most,
            # show the rest without photos, and don't start another read while one is still stuck on the drive.
            world_photos["busy"] = True
            task = asyncio.create_task(asyncio.to_thread(panel.photos, dataset_root(), ""))
            task.add_done_callback(lambda _t: world_photos.update(busy=False))
            try:
                photos = await asyncio.wait_for(asyncio.shield(task), 4)
            except Exception:  # noqa: BLE001  (timeout or an unreadable drive)
                photos = {}
        goals = (await asyncio.to_thread(core_json, "/api/goals", {})).get("goals", [])
        return world.world(weather, photos, goals, s["user"])

    @app.get("/v1/panel/webimage")
    async def panel_webimage(u: str = "", authorization: str = Header("")):
        """A picture Echo found on the web (Wikimedia only), fetched by the Mac so the tablet never visits other sites."""
        session(authorization)
        from core import imagesearch
        if not imagesearch.allowed_image(u):
            raise HTTPException(400, "not an allowed picture address")
        def get():
            r = httpx.get(u, headers=imagesearch.UA, timeout=15, follow_redirects=False)
            if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/") or len(r.content) > 6_000_000:
                raise HTTPException(502, "picture unavailable")
            return r
        r = await asyncio.to_thread(get)
        return Response(r.content, media_type=r.headers["content-type"], headers={"Cache-Control": "max-age=86400"})

    @app.get("/v1/panel/radar")
    async def panel_radar(authorization: str = Header("")):
        """The latest NOAA radar picture for home (radar.weather.gov), fetched by the Mac; the tablet never visits the site itself."""
        session(authorization)
        from core import noaa
        def get():
            w = noaa.get(with_alerts=False)
            r = httpx.get(w["radar"]["image"], headers=noaa.UA, timeout=20, follow_redirects=False)
            if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/") or len(r.content) > 3_000_000:
                raise HTTPException(502, "radar unavailable")
            return r
        try:
            r = await asyncio.to_thread(get)
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001
            raise HTTPException(502, "radar unavailable")
        return Response(r.content, media_type=r.headers["content-type"], headers={"Cache-Control": "max-age=120"})

    @app.get("/v1/panel/photo/{pid}")
    def panel_photo(pid: str, authorization: str = Header("")):
        session(authorization)
        from echolink import panel
        f = panel.photo_file(dataset_root(), pid)
        if not f:
            raise HTTPException(404, "no such photo")
        return Response(f.read_bytes(), media_type="image/jpeg")

    @app.get("/v1/phone/history")
    def phone_history(authorization: str = Header("")):
        return {"items": phone.history(owner_only(authorization))}

    @app.post("/v1/stt")
    async def stt(req: Request, authorization: str = Header(""), mode: str = "direct"):
        """Speech to text on the Mac (the phone records; Echo's own recogniser writes it down). mode=conversation is a follow-up turn
        (the same rules as the Mac's): noise that Whisper hears in silence is dropped, and `end` says he asked to stop ("that's all")."""
        who = session(authorization)
        mode = "conversation" if mode == "conversation" else "direct"
        body = await req.body()
        if len(body) > MAX_AUDIO:
            raise HTTPException(413, "audio too large")
        async with httpx.AsyncClient(base_url=core, timeout=60) as c:
            r = await c.post("/api/stt", content=body, params={"mode": mode, "via": "tablet", "user": str(who.get("user", ""))[:20]})
        if r.status_code != 200:
            raise HTTPException(r.status_code if r.status_code < 500 else 503, "speech not understood")
        j = r.json()   # who spoke, from the voice (only "owner" when his voice profile is sure; else unknown)
        out = {"text": j.get("text", ""), "speaker": j.get("speaker") or "unknown"}
        if mode == "conversation":
            out["end"] = bool(j.get("end"))
        return out

    @app.post("/v1/tts")
    async def tts(req: Request, authorization: str = Header("")):
        """Echo's voice for a reply, streamed as raw 16-bit mono PCM (sample rate in X-Sample-Rate)."""
        who = session(authorization)
        text = str((await req.json()).get("text", ""))[:600]
        c = httpx.AsyncClient(base_url=core, timeout=httpx.Timeout(60, connect=5))
        r = await c.send(c.build_request("POST", "/api/tts/stream", json={"text": text, "channel": "tablet", "user": str(who.get("user", ""))[:20]}), stream=True)
        if r.status_code != 200:
            await r.aclose()
            await c.aclose()
            raise HTTPException(503, "Echo's voice isn't available right now")

        async def pump():
            try:
                async for chunk in r.aiter_raw():
                    yield chunk
            finally:
                await r.aclose()
                await c.aclose()
        return StreamingResponse(pump(), media_type="application/octet-stream",
                                 headers={"X-Sample-Rate": r.headers.get("X-Sample-Rate", "24000")})

    return app


def stock_plan(agent_, b: dict):
    """A stock check at a listed store (the Meal Planner plugin): who may be called is checked against config/store_numbers.json."""
    try:
        num = dialable(str(b.get("number", "")))
    except PhoneError as e:
        raise HTTPException(400, str(e))
    name = store_name(num)
    if not name:
        raise HTTPException(403, "Echo only phones the stores on its approved list.")
    items = b.get("items") if isinstance(b.get("items"), list) else []
    try:
        return agent_.plan_stock(name, num, [i for i in items if isinstance(i, dict)]).public()
    except ValueError as e:
        raise HTTPException(400, str(e))


def admin_app(link: Link, allowed_hosts: tuple[str, ...] = (f"127.0.0.1:{ADMIN_PORT}", f"localhost:{ADMIN_PORT}",
                                                            "testserver")) -> FastAPI:
    app = FastAPI(title="Echo Link (Mac)", docs_url=None, redoc_url=None, openapi_url=None)
    features = Features(FEATURES_FILE)
    _guard(app)

    @app.middleware("http")
    async def _mac_only(req: Request, nxt):
        if req.headers.get("host") not in allowed_hosts:              # DNS-rebinding guard
            return JSONResponse({"error": "Mac only"}, status_code=403)
        if req.method != "GET" and req.headers.get("x-echo-admin") != "1":   # no cross-site form posts
            return JSONResponse({"error": "missing header"}, status_code=403)
        return await nxt(req)

    @app.get("/", response_class=HTMLResponse)
    def page():
        return PAGE

    stock_agent = shared_agent(link.data.parent / "calls")

    # the Meal Planner plugin on the Mac (core proxies here): plan a store stock check, approve + start it, watch it, end it
    @app.post("/admin/stockcall/plan")
    async def admin_stock_plan(req: Request):
        return await asyncio.to_thread(stock_plan, stock_agent, await req.json())

    @app.post("/admin/stockcall/{call_id}/start")
    async def admin_stock_start(call_id: str, req: Request):
        b = await req.json()
        if b.get("approved") is not True:
            raise HTTPException(400, "It has to be approved first.")
        c = stock_agent.calls.get(call_id)
        if not c or c.kind != "stock":
            raise HTTPException(404, "no such call")
        try:
            return stock_agent.start(call_id).public()
        except RuntimeError as e:
            raise HTTPException(409, str(e))

    @app.get("/admin/stockcall/{call_id}")
    def admin_stock_status(call_id: str):
        c = stock_agent.calls.get(call_id)
        if not c or c.kind != "stock":
            raise HTTPException(404, "no such call")
        return c.public()

    @app.post("/admin/stockcall/{call_id}/end")
    def admin_stock_end(call_id: str):
        c = stock_agent.calls.get(call_id)
        if not c or c.kind != "stock":
            raise HTTPException(404, "no such call")
        stock_agent.end(call_id)
        return {"ending": call_id}


    @app.get("/admin/state")
    def state():
        ds = [{k: d.get(k) for k in ("id", "name", "user", "method", "paired", "last_seen", "revoked")}
              for d in link.devices()]
        return {"name": link.identity["name"], "pending": link.pending_list(), "devices": ds,
                "history": link.history(30)}

    @app.get("/admin/features")
    def features_state():
        ds = {d["id"]: {"name": d["name"], "user": d["user"]} for d in link.devices() if not d.get("revoked")}
        return features.describe() | {"devices_linked": ds, "shown": {i: features.resolve(v["user"], i) for i, v in ds.items()}}

    @app.post("/admin/features")
    async def features_set(req: Request):
        b = await req.json()
        try:
            e = features.set(str(b.get("scope")), str(b.get("who")), str(b.get("feature")), str(b.get("state")))
        except ValueError as ex:
            return JSONResponse({"error": str(ex)}, status_code=400)
        return {"ok": True, "entry": e}

    @app.post("/admin/qr")
    def qr():
        q = link.new_qr()
        buf = io.BytesIO()
        segno.make(q["payload"], error="m").save(buf, kind="svg", scale=6, border=2, dark="#111", light="#fff",
                                                  xmldecl=False, svgns=True)
        return {"svg": buf.getvalue().decode(), "expires_in": 300}

    @app.post("/admin/pair/{pair_id}")
    async def decide(pair_id: str, req: Request):
        b = await req.json()
        return link.decide(pair_id, str(b.get("decision", "")), str(b.get("code", "")) or None)

    @app.post("/admin/devices/{device_id}/revoke")
    def revoke(device_id: str):
        return link.revoke(device_id)

    @app.post("/admin/phone/selftest")
    async def phone_selftest():
        """Mac-only: switch the Phone app's sound to Echo's cables and back (asks for Accessibility the first time),
        and show the summary window, so the first real call has nothing left to set up."""
        from echolink.callagent import Call, CallAgent, PhoneApp
        out = {}
        try:
            await asyncio.to_thread(PhoneApp().route)
            await asyncio.to_thread(PhoneApp().unroute)
            out["phone_app"] = "ok"
        except Exception as e:  # noqa: BLE001
            out["phone_app"] = str(e)[:300]
        for app_name, script in (("messages", 'tell application "Messages" to count every account'),
                                 ("contacts", 'tell application "Contacts" to count people')):
            try:   # read-only: nothing is sent
                r = await asyncio.to_thread(subprocess.run, ["osascript", "-e", script], capture_output=True, text=True,
                                            timeout=60)
                out[app_name] = r.stdout.strip() if r.returncode == 0 else "ERROR: " + r.stderr.strip()[-300:]
            except Exception as e:  # noqa: BLE001
                out[app_name] = "ERROR: " + str(e)[:200]
        try:   # dry run: keypad + number, never presses Call
            out["dial_dry_run"] = await asyncio.to_thread(PhoneApp().dial, "+15555550100", True)
        except Exception as e:  # noqa: BLE001
            out["dial_dry_run"] = str(e)[:300]
        CallAgent.show_on_mac(Call("test", "", "", "", summary="Test only, no call was made. After a real call, the "
                                                               "summary appears here, titled with who Echo called."))
        out["window"] = "shown"
        return out

    return app


PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Echo Link</title><style>
body{margin:0;background:#0d0b09;color:#eee6d6;font:17px -apple-system,system-ui,sans-serif}
main{max-width:760px;margin:0 auto;padding:28px 18px}h1{color:#d8b25a;font-weight:500;margin:0 0 4px}
h2{color:#d8b25a;font-weight:500;font-size:19px;margin:28px 0 8px}.muted{color:#a89f8f;font-size:15px}
button{background:#d8b25a;color:#111;border:0;border-radius:10px;padding:11px 18px;font-size:16px;cursor:pointer;margin:4px 6px 4px 0}
button.alt{background:#2a241c;color:#eee6d6}button.deny{background:#5a2a24;color:#fff}
.card{background:#1a1611;border:1px solid #3a3020;border-radius:14px;padding:14px 16px;margin:8px 0}
.code{font-size:40px;letter-spacing:6px;color:#f3d48a;font-variant-numeric:tabular-nums}
#qr svg{background:#fff;border-radius:12px;max-width:300px;width:100%;height:auto}
table{width:100%;border-collapse:collapse;font-size:15px}td{padding:6px 4px;border-bottom:1px solid #2a241c}
</style></head><body><main>
<h1>Echo Link</h1><div class="muted" id="who"></div>
<h2>Link a phone</h2>
<div class="muted">Open Echo on the phone. Scan this code, or (on the home Wi-Fi) tap “Echo” in the list.</div>
<button onclick="showQR()">Show QR code</button><div id="qr"></div><div class="muted" id="qrt"></div>
<h2>Waiting for your answer</h2><div id="pending" class="muted">Nobody is waiting.</div>
<h2>Linked phones</h2><div id="devices" class="muted">None yet.</div>
<h2>History</h2><table id="hist"></table>
</main><script>
const H={"x-echo-admin":"1","content-type":"application/json"};let qrUntil=0;
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
async function post(u,b){const r=await fetch(u,{method:"POST",headers:H,body:JSON.stringify(b||{})});return r.json()}
async function showQR(){const q=await post("/admin/qr");document.getElementById("qr").innerHTML=q.svg;qrUntil=Date.now()+q.expires_in*1000}
async function decide(id,d){const box=document.getElementById("c_"+id);try{await post("/admin/pair/"+id,{decision:d,code:box?box.value.trim():""})}catch(e){alert("That number does not match the one on the phone.");return}if(d!=="deny"){document.getElementById("qr").innerHTML="";qrUntil=0}load()}
async function revoke(id,n){if(confirm("Remove "+n+"? It will be cut off now and must be linked again."))await post("/admin/devices/"+id+"/revoke");load()}
async function load(){const s=await (await fetch("/admin/state")).json();
document.getElementById("who").textContent=s.name;
const left=Math.max(0,Math.round((qrUntil-Date.now())/1000));
document.getElementById("qrt").textContent=qrUntil?(left?`Good for ${Math.floor(left/60)}:${String(left%60).padStart(2,"0")}, one phone.`:"Expired, show a new one."):"";
if(qrUntil&&!left)document.getElementById("qr").innerHTML="";
document.getElementById("pending").innerHTML=s.pending.length?s.pending.map(p=>`<div class="card">
<b>${esc(p.device)}</b> wants to link (${p.method==="qr"?"QR code":"found on the network"}).<br>
${p.method==="discover"?'<span class="muted">Type the number the PHONE is showing (it is not shown here, so a copy cannot be approved by mistake):</span><br><input id="c_'+p.pair_id+'" inputmode="numeric" maxlength="6" placeholder="6 digits">':'<span class="muted">Phone check number:</span><br><div class="code">'+esc(p.code)+'</div>'}
This phone is for: <button onclick="decide('${p.pair_id}','owner')">the owner</button><button onclick="decide('${p.pair_id}','loved_one')">the loved one</button>
<button class="deny" onclick="decide('${p.pair_id}','deny')">Don't link</button>
<div class="muted">${p.seconds_left} s left</div></div>`).join(""):"Nobody is waiting.";
const live=s.devices.filter(d=>!d.revoked);
document.getElementById("devices").innerHTML=live.length?live.map(d=>`<div class="card"><b>${esc(d.name)}</b>, ${d.user==="loved_one"?"the loved one":"the owner"}'s
<div class="muted">Linked ${esc(d.paired)} · last seen ${esc(d.last_seen||"not yet")}</div>
<button class="alt" onclick="revoke('${d.id}','${esc(d.name)}')">Remove</button></div>`).join(""):"None yet.";
document.getElementById("hist").innerHTML=s.history.map(h=>`<tr><td class="muted">${esc(h.at)}</td><td>${esc(h.event.replace("_"," "))}</td><td>${esc(h.device||"")}</td><td>${esc(h.user||"")}</td></tr>`).join("")}
load();setInterval(load,2000);
</script></body></html>"""
