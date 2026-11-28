"""Provider adapters behind ONE interface. No provider-specific assumption leaks out: callers see ask(prompt, system) -> text and a few attributes.
  ollama   local model on this Mac (Echo's own Ollama; same keep-alive as Echo so it never unloads his model)
  claude   the owner's Claude account through core/claude_helper.py (hardened: no tools/files/memory; shares its daily cap; job "evolve" must be switched on)
  openai   any OpenAI-compatible chat endpoint (GPT, and many local servers)
  gemini   Google Gemini
  peer     a generic JSON-over-HTTPS peer, e.g. Peer (a friend's Claude-based AI). Host must be added to the allow-list by the owner.
HTTP adapters go through net.check (allow-list), take keys only from net.secret (Keychain/env), and use an injectable transport so they are tested without
the network. Only the Ollama adapter is run against a real service here; openai/gemini/peer are TESTED AGAINST FAKES ONLY and have never talked to the real services."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Protocol

import httpx

from . import net


class ProviderError(Exception):
    pass


class Adapter(Protocol):
    id: str
    kind: str
    where: str            # local | cloud | peer

    def configured(self) -> tuple[bool, str]: ...
    def ask(self, prompt: str, system: str = "", max_tokens: int = 500, timeout: float = 60) -> str: ...


Transport = Callable[[str, dict, dict, float], dict]


def http_post(url: str, headers: dict, body: dict, timeout: float) -> dict:
    net.check(url)
    r = httpx.post(url, headers=headers, json=body, timeout=timeout, follow_redirects=False)      # redirects are not followed: they could leave the allow-list
    r.raise_for_status()
    return r.json()


@dataclass
class OllamaAdapter:
    id: str = "local-ollama"
    kind: str = "ollama"
    where: str = "local"
    model: str = "qwen3.5:9b-q4_K_M"
    host: str = "http://127.0.0.1:11434"
    keep_alive: str = "24h"
    transport: Transport = http_post

    def configured(self):
        return True, ""

    def ask(self, prompt, system="", max_tokens=500, timeout=60):
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        d = self.transport(self.host + "/api/chat", {}, {"model": self.model, "messages": msgs, "stream": False, "think": False, "keep_alive": self.keep_alive,
                                                         "options": {"temperature": 0.3, "num_predict": max_tokens}}, timeout)
        try:
            return str(d["message"]["content"])
        except (KeyError, TypeError) as e:
            raise ProviderError("unexpected Ollama answer") from e


@dataclass
class ClaudeAdapter:
    helper: object = None          # core.claude_helper.ClaudeHelper
    id: str = "claude"
    kind: str = "claude"
    where: str = "cloud"

    def configured(self):
        if self.helper is None:
            return False, "Claude helper not attached"
        return (True, "") if self.helper.allowed("evolve") else (False, "Claude helper off, over its daily cap, or job 'evolve' not switched on in config/claude.json")

    def ask(self, prompt, system="", max_tokens=500, timeout=120):
        out = self.helper.ask("evolve", (system + "\n\n" if system else "") + prompt, timeout=int(timeout))
        if out is None:
            raise ProviderError("Claude helper gave no answer")
        return str(out)


@dataclass
class OpenAIAdapter:
    id: str = "gpt"
    kind: str = "openai"
    where: str = "cloud"
    model: str = ""
    base_url: str = "https://api.openai.com/v1"
    transport: Transport = http_post

    def configured(self):
        if not self.model:
            return False, "no model set in config"
        return (True, "") if net.secret(self.id) else (False, "no key (Keychain item echo-evolve/" + self.id + ")")

    def ask(self, prompt, system="", max_tokens=500, timeout=60):
        key = net.secret(self.id)
        if not key:
            raise ProviderError("no key")
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        d = self.transport(self.base_url.rstrip("/") + "/chat/completions", {"Authorization": "Bearer " + key},
                           {"model": self.model, "messages": msgs, "max_tokens": max_tokens, "temperature": 0.3}, timeout)
        try:
            return str(d["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as e:
            raise ProviderError("unexpected answer shape") from e


@dataclass
class GeminiAdapter:
    id: str = "gemini"
    kind: str = "gemini"
    where: str = "cloud"
    model: str = ""
    transport: Transport = http_post

    def configured(self):
        if not self.model:
            return False, "no model set in config"
        return (True, "") if net.secret(self.id) else (False, "no key (Keychain item echo-evolve/" + self.id + ")")

    def ask(self, prompt, system="", max_tokens=500, timeout=60):
        key = net.secret(self.id)
        if not key:
            raise ProviderError("no key")
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.3}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        d = self.transport(f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent", {"x-goog-api-key": key}, body, timeout)
        try:
            return str(d["candidates"][0]["content"]["parts"][0]["text"])
        except (KeyError, IndexError, TypeError) as e:
            raise ProviderError("unexpected answer shape") from e


@dataclass
class PeerAdapter:
    """Generic peer (Peer, or any future AI service): POST {"messages": [...], "max_tokens": n} -> {"reply": "..."}. The peer's URL must be on the protected allow-list."""
    id: str = "peer"
    kind: str = "peer"
    where: str = "peer"
    url: str = ""
    transport: Transport = http_post

    def configured(self):
        if not self.url:
            return False, "no url in config"
        try:
            net.check(self.url)
        except net.NetworkDenied as e:
            return False, str(e)
        return True, ""

    def ask(self, prompt, system="", max_tokens=500, timeout=90):
        key = net.secret(self.id)
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        d = self.transport(self.url, {"Authorization": "Bearer " + key} if key else {}, {"messages": msgs, "max_tokens": max_tokens}, timeout)
        if not isinstance(d, dict) or not isinstance(d.get("reply"), str):
            raise ProviderError("unexpected answer shape")
        return d["reply"]


@dataclass
class FakeAdapter:
    """For tests and dry runs: answers from a script."""
    id: str = "fake"
    kind: str = "fake"
    where: str = "local"
    replies: list = None
    calls: list = None

    def configured(self):
        return True, ""

    def ask(self, prompt, system="", max_tokens=500, timeout=1):
        self.calls = (self.calls or []) + [prompt]
        r = (self.replies or ["{}"]).pop(0) if self.replies else "{}"
        if isinstance(r, Exception):
            raise r
        return r


KINDS = {"ollama": OllamaAdapter, "openai": OpenAIAdapter, "gemini": GeminiAdapter, "peer": PeerAdapter}   # + "tower" below, once TowerAdapter exists


def default_helper():
    """The same Claude helper Echo uses (config/claude.json, data/claude-usage.json), so its login, switches and daily cap apply. None if unavailable."""
    try:
        from core.claude_helper import ClaudeHelper
        from evolve import paths
        return ClaudeHelper(paths.ROOT / "config" / "claude.json", paths.ROOT / "data" / "claude-usage.json")
    except Exception:  # noqa: BLE001
        return None


def _kinds():
    return KINDS | {"tower": TowerAdapter}


def build(cfg_providers: dict, helper=None) -> dict[str, "Adapter"]:
    """Adapters for every provider in config (enabled or not; the workflow checks `enabled` and the budget)."""
    out: dict = {}
    for pid, c in (cfg_providers or {}).items():
        if not isinstance(c, dict) or not isinstance(pid, str) or not pid.replace("-", "").isalnum():
            continue
        kind = c.get("kind", pid)
        if kind == "claude":
            out[pid] = ClaudeAdapter(helper=helper or default_helper(), id=pid)
        elif kind in _kinds():
            allowed = {k: v for k, v in c.items() if k in ("model", "base_url", "url", "host") and isinstance(v, str)} if kind != "tower" else {}
            out[pid] = _kinds()[kind](id=pid, **allowed)
    return out


def timed(a: "Adapter", prompt: str, system: str, max_tokens: int, timeout: float) -> tuple[str, int]:
    t = time.time()
    r = a.ask(prompt, system, max_tokens, timeout)
    return r, round((time.time() - t) * 1000)


@dataclass
class TowerAdapter:
    """The Tower's model as a collaborator, through the Dream Bridge (evolve.research, task hypothesize). Slow (~25 s) and uses the Tower's own research budget rules; its
    answer is turned into the same JSON shape the other agents give (claims = its hypotheses). Never sent anything the outbound guard refused."""
    id: str = "tower"
    kind: str = "tower"
    where: str = "tower"
    post: Callable = None
    poll_s: float = 3.0

    def configured(self):
        from evolve import dream
        if not dream.trusted_identity():
            return False, "Tower not trusted yet (python -m evolve tower-trust)"
        return True, ""

    def ask(self, prompt, system="", max_tokens=500, timeout=150):
        import json
        import uuid
        from evolve import dream
        post = self.post or dream._post
        q = prompt.split("Question:", 1)[-1].split("\n\nContext", 1)[0].strip()[:600]
        h = post({"op": "health"}, 5)
        exp = dream.trusted_identity()
        if h.get("status") != "ok" or (h.get("gpu") or {}).get("name") != (exp or {}).get("gpu_name"):
            raise ProviderError("Tower offline or not the trusted one")
        job = str(uuid.uuid4())
        r = post({"op": "submit", "job_id": job, "capability": dream.CAP, "input": {"task": "hypothesize", "question": q, "context": [], "limits": {"max_hypotheses": 4, "max_tokens": 700}}}, 8)
        t0 = time.time()
        while r.get("state") in ("queued", "running") and time.time() - t0 < timeout:
            time.sleep(self.poll_s)
            r = post({"op": "status", "job_id": job}, 5)
            if r.get("state") == "done":
                r = post({"op": "result", "job_id": job}, 8) | {"state": "done"}
        if r.get("state") != "done" or not isinstance(r.get("result"), dict):
            raise ProviderError(f"Tower job {r.get('state') or r.get('status')}: {r.get('reason_code', '')}")
        clean, _ = dream.clean_result(r["result"], job, exp["gpu_name"])
        items = (clean or {}).get("items") or []
        hyp = [i for i in items if i["kind"] == "hypothesis"]
        return json.dumps({"answer": " ".join(i["text"] for i in hyp)[:1500] or "no testable hypothesis", "claims": [i["text"] for i in hyp][:8],
                           "confidence": round(sum(i["confidence"] for i in hyp) / len(hyp), 2) if hyp else 0.0, "sources": []})
