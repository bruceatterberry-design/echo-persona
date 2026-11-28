"""Echo's second voice: Vui Nano (Fluxions AI, Apache 2.0) on Apple's MLX, local only. Same interface as the Qwen3-TTS voice service (../tts/service.py):
  POST /speak  {"text": "...", "voice": "abraham"?}  -> audio/wav (24 kHz mono 16-bit)
  POST /stream {"text": "...", "voice": "abraham"?}  -> chunked raw PCM s16le mono as it is generated (X-Sample-Rate header: 24000)
  GET  /health                                       -> {"ok": bool, "model": ..., "voice": ..., "loaded": bool}
Runs in its own environment (~/Echo/tts_vui) so nothing it needs can clash with the core or the other voice. Binds to 127.0.0.1 only. One generation at a
time (the MLX engine has one row). The text of a request is never logged. Inline tags the model understands: [breath] [laugh] [hesitate] [sigh] and others.

Why it exists (the owner, 2026-11-19): a small, fast, conversational voice for everyday speech, the tablets over Tailscale and phone calls (all of them reach the
voice through the core's /api/tts and /api/tts/stream, so this is the only place that has to change). Selected by config/voice.json {"engine": "vui"}.
"""
from __future__ import annotations

import io
import itertools
import json
import os
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("VUI_TELEMETRY", "0")      # no anonymous usage events from the library

import numpy as np  # noqa: E402

PORT = int(os.environ.get("ECHO_VUI_PORT", "8768"))
VOICE_CFG = Path.home() / "Echo" / "config" / "voice.json"      # {"vui_voice": "owner", "vui_temperature": 0.7, "vui_rep_penalty": 0.0}
MAX_CHARS = 1200
RATE = 24000

state: dict = {"engine": None, "error": None, "voices": {}, "default": None}
LOCK = threading.Lock()


def cfg() -> dict:
    try:
        return json.loads(VOICE_CFG.read_text())
    except (OSError, ValueError):
        return {}


def limit_memory() -> None:
    """MLX keeps every freed buffer in a cache that has no real limit: after hours of speech this service held 11 GB (2026-11-19: it squeezed the whole Mac into swap, so
    speech crawled and tests were killed). The cache is capped at 1 GB here (a smaller cache made every sentence slower: buffers had to be made again each time)."""
    import mlx.core as mx
    mx.set_cache_limit(1024 * 1024 * 1024)


IDLE_S = float(os.environ.get("ECHO_VUI_IDLE_S", "900"))     # 11-24: unload after this many quiet seconds (it held about 4 GB the whole day while the main voice is Qwen3-TTS)
USED = {"at": 0.0, "loading": False}


def unload() -> None:
    """Give ALL the memory back. Clearing the MLX cache was measured not to shrink the process (it stayed at 3.3 GB), so the service simply ends and launchd
    starts a fresh, tiny one (KeepAlive; about 10 s); the next request loads the model again and, until it is ready, the caller's own fallback voice speaks."""
    print(f"{time.strftime('%H:%M:%S')} Vui Nano idle: exiting to free its memory (launchd restarts a fresh, tiny service)", flush=True)
    os._exit(0)


def ensure_loading() -> None:
    """First request after an unload (or after start): load in the background; this request gets 'loading' and the caller uses its fallback voice."""
    if state["engine"] is not None or USED["loading"]:
        return
    USED["loading"] = True

    def go():
        try:
            load()
            state["error"] = None
        except Exception as e:  # noqa: BLE001
            state["error"] = type(e).__name__
            print("load failed:", type(e).__name__, str(e)[:200], flush=True)
        finally:
            USED["loading"] = False
            USED["at"] = time.time()
    threading.Thread(target=go, daemon=True).start()


def reaper() -> None:
    while True:
        time.sleep(30)
        if state["engine"] is not None and not USED["loading"] and time.time() - USED["at"] > IDLE_S and not LOCK.locked():
            try:
                unload()
            except Exception as e:  # noqa: BLE001
                print("unload failed:", type(e).__name__, flush=True)


def load() -> None:
    from vui.engine import Engine
    limit_memory()
    t = time.perf_counter()
    state["engine"] = Engine()
    state["default"] = str(cfg().get("vui_voice") or "owner")
    voice(state["default"])                          # fetch the default voice prompt now, so the first sentence isn't slow
    with LOCK:                                        # one tiny generation: compiles/warms the MLX kernels
        for _ in get_row(None).stream("Ready.", gen()):
            pass
    print(f"{time.strftime('%H:%M:%S')} Vui Nano ready in {time.perf_counter() - t:.1f}s, voice {state['default']}", flush=True)


CLONES = Path.home() / "Echo" / "models" / "vui-voices"       # voices built by make_voice.py from the owner's own recordings


def voice(name: str | None):
    """(segments, spk_emb, cond_bias) of a CLONED voice from CLONES/<name> (the owner's, built by make_voice.py), cached. the owner, 2026-11-19: "Only use my voice please":
    Vui's own shipped voices (maeve, abraham, rhian, harry) are never used unless config/voice.json says "vui_allow_presets": true; a missing clone is an error,
    and the core then speaks with Echo's usual voice instead."""
    import torch
    from vui.engine import Segment
    name = name or state["default"]
    if name not in state["voices"]:
        d = CLONES / name
        if (d / "voice.json").is_file() and (d / "codes.pt").is_file():
            meta, codes = json.loads((d / "voice.json").read_text()), torch.load(d / "codes.pt")
            spk = torch.load(d / "spk.pt") if (d / "spk.pt").is_file() else None          # the speaker fingerprint: re-injected before every chunk, so the voice can't drift to a stranger
            state["voices"][name] = ([Segment(sg["text"], c) for sg, c in zip(meta["segments"], codes)], spk, None)
        elif cfg().get("vui_allow_presets"):
            from vui.prompt_files import load_official_prompt
            text, codes, spk, bias = load_official_prompt(name, None, state["engine"].checkpoint)
            state["voices"][name] = ([Segment(text, codes)], spk, bias)
        else:
            raise FileNotFoundError(f"no cloned voice '{name}' in {CLONES} (run make_voice.py)")
    return state["voices"][name]


def gen(text: str = "", temperature: float | None = None):
    """Sampling settings. The length is capped by the words: about 0.65 s a word is generous (people say ~2.6 words a second), so a runaway generation (a stranger's
    voice carrying on, or seconds of silence after the sentence) is cut off instead of played."""
    from vui.engine import GenConfig
    c = cfg()
    n = len(text.split())
    cap = {"max_turn_secs": max(3.0, 0.65 * n + 2.0), "max_secs": max(4.0, 0.65 * n + 3.0)} if n else {}
    return GenConfig(temperature=float(temperature if temperature is not None else c.get("vui_temperature", 0.7)), rep_penalty=float(c.get("vui_rep_penalty", 0.0)), first_chunk_words=int(c.get("vui_first_chunk_words", 3)), **cap)


def get_row(name: str | None):
    """One long-lived MLX row with the voice already read in: between sentences it only rewinds to the end of the voice sample (no re-reading it each time).
    Called with LOCK held. Another voice means a new row."""
    name = name or state["default"]
    if state.get("row") is not None and state.get("row_voice") == name:
        state["row"].rewind()
        return state["row"]
    if state.get("row") is not None:
        state["row"].close()
        state["row"] = None
    segs, spk, bias = voice(name)
    row = state["engine"].new_row()
    row.prefill(segs, spk_emb=spk, cond_bias=bias)
    state["row"], state["row_voice"] = row, name
    return row


LEAD_KEEP_S, TAIL_KEEP_S, GAP_MAX_S = 0.04, 0.10, 0.45     # silence kept at the start / end of a sentence, and the longest silence left inside one
FRAME = 1920                                                  # one 80 ms frame at 24 kHz
QUIET = 0.008                                                 # a frame quieter than this (RMS) counts as silence


def synth_stream(text: str, name: str | None, cancel: threading.Event, temperature: float | None = None):
    """Yield int16 PCM bytes as soon as the model makes them (one 80 ms frame at a time), with the silence trimmed: Vui pads every sentence with up to a second and a half of
    quiet at the end, and the listener heard that as Echo "pausing too long between sentences" (the owner, 2026-11-19). Leading silence is cut to 0.04 s, trailing silence to
    0.1 s, and a long pause inside a sentence to 0.45 s; speech is never touched."""
    t, first, total, held, started = time.perf_counter(), None, 0, [], False
    with LOCK:
        row = get_row(name)
        for audio in row.stream(text, gen(text, temperature), cancel):
            a = np.asarray(audio, dtype=np.float32).reshape(-1)
            pcm = (np.clip(a, -1, 1) * 32767).astype(np.int16).tobytes()
            if float(np.sqrt(np.mean(a ** 2))) < QUIET:
                if not started and len(held) * FRAME / RATE >= LEAD_KEEP_S:
                    continue                                   # more silence before the first word than needed
                if len(held) * FRAME / RATE < GAP_MAX_S:
                    held.append(pcm)                           # might be a pause inside the sentence: keep for now
                continue
            started = True
            for h in held:
                first = first or time.perf_counter() - t
                total += len(h) // 2
                yield h
            held = []
            first = first or time.perf_counter() - t
            total += a.size
            yield pcm
        keep = int(TAIL_KEEP_S * RATE / FRAME + 0.999)          # the end of the sentence: only a short tail of the silence is let through
        for h in held[:keep]:
            total += len(h) // 2
            yield h
    import mlx.core as mx
    print(f"{time.strftime('%H:%M:%S')} streamed {total / RATE:.1f}s audio, first piece {first or 0:.2f}s, total {time.perf_counter() - t:.1f}s, memory held {mx.get_active_memory() / 1e6:.0f}+{mx.get_cache_memory() / 1e6:.0f} MB{' (cancelled)' if cancel.is_set() else ''}", flush=True)


def is_dead_air(pcm: bytes) -> bool:
    """No speech at all in this audio (the model sometimes fails on an odd sentence and makes seconds of silence): true when it is quieter than a whisper."""
    if not pcm:
        return True
    a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768
    return float(np.sqrt(np.mean(a ** 2))) < 0.008


def checked_start(text: str, name: str | None, cancel: threading.Event):
    """(pieces already made, the rest of the generator) once the first ~1.2 s sounds like speech. If it is dead air, stop and try ONCE more at a lower temperature; still
    dead air -> (None, None): the caller answers 500 and the core speaks with Echo's usual voice instead of playing silence."""
    for temp in (None, 0.5):
        g, buf, n = synth_stream(text, name, cancel, temp), [], 0
        for pcm in g:
            buf.append(pcm); n += len(pcm)
            if n >= int(1.2 * RATE) * 2:
                break
        if not is_dead_air(b"".join(buf)):
            return buf, g
        g.close()
        print("dead air at the start: retrying" if temp is None else "dead air again: giving up on this sentence", flush=True)
    return None, None


def wav_bytes(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(pcm)
    return buf.getvalue()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # the text of a request is never logged
        pass

    def _json(self, code: int, obj: dict) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self._json(200, {"ok": state["error"] is None, "model": "vui-nano-1.1", "voice": state["default"], "loaded": state["engine"] is not None, "error": state["error"]})
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path not in ("/speak", "/stream"):
            return self._json(404, {"error": "not found"})
        if state["engine"] is None:
            ensure_loading()
            return self._json(503, {"error": state["error"] or "loading"})
        USED["at"] = time.time()
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n > 10_000:
                return self._json(413, {"error": "too large"})
            body = json.loads(self.rfile.read(n))
            text, name = str(body.get("text", "")).strip()[:MAX_CHARS], body.get("voice")
        except (ValueError, json.JSONDecodeError):
            return self._json(400, {"error": "bad request"})
        if not text:
            return self._json(400, {"error": "empty text"})
        cancel = threading.Event()
        try:
            buf, rest = checked_start(text, name, cancel)
            if buf is None:
                return self._json(500, {"error": "no speech was made"})
            if self.path == "/speak":
                pcm = b"".join(buf) + b"".join(rest)
                wav = wav_bytes(pcm)
                self.send_response(200); self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(wav))); self.end_headers(); self.wfile.write(wav)
                return
            self.send_response(200); self.send_header("Content-Type", "application/octet-stream")
            self.send_header("X-Sample-Rate", str(RATE)); self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
            for pcm in itertools.chain(buf, rest):          # (a chain, not a list: the rest must still stream as it is made)
                self.wfile.write(f"{len(pcm):x}\r\n".encode() + pcm + b"\r\n"); self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            cancel.set()                       # barge-in: the listener hung up, stop generating
            print("stream cancelled by client", flush=True)
        except Exception as e:  # noqa: BLE001
            cancel.set()
            print("synthesis failed:", type(e).__name__, flush=True)
            try:
                self._json(500, {"error": "synthesis failed"})
            except OSError:
                pass


def main() -> None:
    # No load at start (11-24): the service is up and tiny; the model loads on the first request and is unloaded after IDLE_S of quiet.
    # ECHO_VUI_PRELOAD=1 restores the old behaviour (load at start).
    if os.environ.get("ECHO_VUI_PRELOAD") == "1":
        ensure_loading()
    threading.Thread(target=reaper, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    print(f"Vui voice service on 127.0.0.1:{PORT} (loads on first use, unloads after {IDLE_S:.0f}s idle)", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
