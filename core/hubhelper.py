"""Optional helper: the EchoLink Hub on this Mac (127.0.0.1:47810), which fronts the owner's tower and any other LAN machines.

Gives Echo the tower's power for CODING and other heavy text jobs, with no Claude subscription:
  auto   the best free node (the tower first, so Echo's own model stays free for the loved one)
  tower  the tower only            duo   one node drafts, another reviews, the first revises
Safe to lose: ask() returns None whenever the hub or every node is down, and the caller then works locally as before.
Never used for live conversation (that stays local and instant). Only text the caller passes in is sent, and only to
machines on the owner's own home network through the hub; nothing leaves the LAN. Config: config/hub.json.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from pathlib import Path

from core.claude_helper import HelperError, safe_error

log = logging.getLogger("echo.hub")
MODES = ("auto", "tower", "echo", "duo")
DEFAULT = {"enabled": True, "url": "http://127.0.0.1:47810", "mode": "auto", "timeout_s": 300}
SYSTEM = "You are a careful senior engineer. Answer the task directly and concisely. Give code in fenced blocks."


class HubHelper:
    def __init__(self, config_path: Path):
        self.config_path = config_path
        self.lock = threading.Lock()
        self.stats = {"calls": 0, "ok": 0, "failed": 0, "last_error": None, "last_ok": None}

    def config(self) -> dict:
        try:
            return DEFAULT | json.loads(self.config_path.read_text())
        except (OSError, json.JSONDecodeError):
            return dict(DEFAULT)

    def save_config(self, c: dict) -> None:
        self.config_path.write_text(json.dumps(c, indent=2) + "\n")

    def _get(self, path: str, timeout: float = 3):
        with urllib.request.urlopen(self.config()["url"] + path, timeout=timeout) as r:
            return json.load(r)

    def status(self) -> dict:
        c = self.config()
        out = {"enabled": c["enabled"], "mode": c["mode"], "hub_up": False, "nodes": {}, **self.stats}
        if not c["enabled"]:
            return out
        try:
            nodes = self._get("/status")["nodes"]
            out["hub_up"] = True
            out["nodes"] = {k: {"label": v["label"], "up": v["up"], "tps": v.get("last_tps")} for k, v in nodes.items() if v["enabled"]}
        except Exception:  # noqa: BLE001
            pass
        return out

    def ask(self, prompt: str, mode: str | None = None, system: str = SYSTEM, max_tokens: int = 1500) -> str | None:
        """One coding/heavy-text job. Returns the answer, or None: the caller then does it locally."""
        c = self.config()
        mode = mode or c["mode"]
        if not c["enabled"] or mode not in MODES or not prompt.strip():
            return None
        body = {"model": mode, "max_tokens": max_tokens, "messages": [{"role": "system", "content": system},
                                                                     {"role": "user", "content": prompt}]}
        with self.lock:   # one at a time: the tower's GPU is shared with dreams
            self.stats["calls"] += 1
            t0 = time.time()
            try:
                req = urllib.request.Request(c["url"] + "/v1/chat/completions", json.dumps(body).encode(),
                                             {"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=c["timeout_s"]) as r:
                    text = json.load(r)["choices"][0]["message"].get("content") or ""
                if not text.strip():
                    raise HelperError("empty answer")
            except Exception as e:  # noqa: BLE001 hub down, node down, timeout: all mean "do it locally"
                self.stats["failed"] += 1
                self.stats["last_error"] = f"{time.strftime('%H:%M')} {safe_error(e)}"
                log.warning("hub helper failed, using local model: %s", self.stats["last_error"])
                return None
            self.stats["ok"] += 1
            self.stats["last_ok"] = time.strftime("%Y-%m-%d %H:%M")
            log.info("hub helper %s ok ms=%d", mode, (time.time() - t0) * 1000)   # never the content
            return text
