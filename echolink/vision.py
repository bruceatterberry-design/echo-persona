"""One door for "look at this camera picture and answer": Echo's picture model on THIS Mac first, the tower as a backup.

Why (2026-11-24 log review): the camera service asked a model (qwen3.5:9b) that the owner had replaced with the text-only Qwen 8B, so every look failed
(about 4,000 HTTP errors since 11-19) and Echo said he could not see the cameras. The model is back on this Mac; if the Mac cannot answer
(model missing, out of memory, busy past the timeout) the tower's Ollama is tried (the owner, 2026-11-24: "Mac first, tower backup").
Pictures go ONLY to those two machines of the house, are not saved, and nothing is sent anywhere else. Standard library only.
"""
from __future__ import annotations

import base64
import json
import time
import urllib.request

MODEL = "qwen3.5:9b-q4_K_M"
TOWER_MODEL = "qwen3.5:9b"
# 2026-11-24 (the owner, "use #1"): the TOWER only. A look on this Mac loaded the 6.6 GB picture model and, with OLLAMA_MAX_LOADED_MODELS=1,
# pushed Echo's own model out of memory: every reply then re-read the whole prompt from scratch (~50 s). To put the Mac back first:
# HOSTS = [("this Mac", "http://127.0.0.1:11434", MODEL), ("the tower", ...)]
HOSTS = [("the tower", "http://192.168.0.10:11434", TOWER_MODEL)]


class TowerDown(RuntimeError):
    """The tower could not answer, so nothing can look. str() is the sentence Echo can tell the user."""
KEEP_ALIVE = "2m"      # the 6.6 GB picture model lets go of the Mac's memory two minutes after the last look (Echo's own model needs it)


def _chat(host: str, model: str, prompt: str, jpeg: bytes, json_mode: bool, timeout: float) -> str:
    body = {"model": model, "stream": False, "think": False, "keep_alive": KEEP_ALIVE, "options": {"temperature": 0},
            "messages": [{"role": "user", "content": prompt, "images": [base64.b64encode(jpeg).decode()]}]}
    if json_mode:
        body["format"] = "json"
    req = urllib.request.Request(host + "/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return str(json.loads(r.read())["message"]["content"])


def HOSTS_USED(hosts):
    return list(hosts or HOSTS)


def ask(jpeg: bytes, prompt: str, json_mode: bool = False, timeout: float = 120.0, hosts=None) -> tuple[str, str]:
    """(answer, where it was answered: "this Mac" / "the tower"). Raises RuntimeError("...") only if every machine failed."""
    errors = []
    for name, host, model in (hosts or HOSTS):
        try:
            return _chat(host, model, prompt, jpeg, json_mode, timeout), name
        except Exception as e:  # noqa: BLE001  (a refused connection, a 404 for a missing model, a timeout: try the next machine)
            errors.append(f"{name}: {type(e).__name__}")
    raise TowerDown("The tower is down, so I cannot look right now." if len(HOSTS_USED(hosts)) == 1 and HOSTS_USED(hosts)[0][0] == "the tower"
                    else "no machine could look: " + "; ".join(errors))


def ask_json(jpeg: bytes, prompt: str, timeout: float = 120.0, hosts=None) -> dict:
    text, _ = ask(jpeg, prompt, json_mode=True, timeout=timeout, hosts=hosts)
    res = json.loads(text)
    return res if isinstance(res, dict) else {}
