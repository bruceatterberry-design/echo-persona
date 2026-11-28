"""Replaceable LLM backends behind one interface."""
from __future__ import annotations

import asyncio
import json
import time
import hashlib
import logging
from typing import AsyncIterator, Protocol

import httpx

from core.config import LLMConfig
from core.schema import RESPONSE_JSON_SCHEMA, EchoReply, parse_reply

Message = dict[str, str]  # {"role": "system"|"user"|"assistant", "content": str}
_THINK_TIMEOUT = object()   # marker: thinking ran past its time box before the first spoken word
_TOOL_ASKED = object()    # marker passed inside OllamaBackend.chat_stream when the model wanted a tool on a plain turn



_dlog = logging.getLogger("echo")


def _fp(kind: str, messages: list, tools, think=None, extra: str = "") -> None:
    """Diagnostics only (2026-11-26): fingerprint of what is really sent, so a warm read and the real reply can be compared when the model's cache is lost
    (hashes and counts, never text)."""
    try:
        sysm = next((m.get("content", "") for m in messages if m.get("role") == "system"), "")
        h = lambda x: hashlib.sha1(str(x).encode()).hexdigest()[:6]  # noqa: E731
        _dlog.info("sent %s: sys_head %s sys_len %d tools %s think %s msgs %d%s", kind, h(sysm[:400]), len(sysm),
                   (f"{len(tools)}/{h(json.dumps(tools, sort_keys=True))}" if tools else "none"), think, len(messages), (" " + extra) if extra else "")
    except Exception:  # noqa: BLE001
        pass

class LLMBackend(Protocol):
    name: str

    async def chat(self, messages: list[Message]) -> EchoReply: ...
    def chat_stream(self, messages: list[Message], model: str | None = None) -> AsyncIterator[str]: ...
    async def health(self) -> dict: ...


class EchoBackend:
    """Offline stand-in used by tests and when no model is available."""

    name = "echo"

    async def chat(self, messages: list[Message]) -> EchoReply:
        last = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        return EchoReply(text=f"(echo) {last}", expression="attentive", intensity=0.2)

    async def chat_stream(self, messages: list[Message], model: str | None = None) -> AsyncIterator[str]:
        r = await self.chat(messages)
        yield f"[{r.expression}] "
        for w in r.text.split(" "):
            yield w + " "

    async def health(self) -> dict:
        return {"ok": True, "backend": self.name}


THINKERS = ("qwen3", "deepseek-r1", "gpt-oss")      # models with a real thinking mode; any other model reasons step by step instead
COT_RULE = ("\n\nWork the question out step by step first, writing your working after the word Reasoning:. Then write the word Answer: and give ONLY "
            "the final answer, in one or two plain spoken sentences.")


def has_thinking_mode(model: str) -> bool:
    return str(model or "").lower().startswith(THINKERS)


def final_answer(text: str) -> str:
    """What follows the last "Answer:" in a step-by-step reply (the working before it is never shown or spoken); the whole text if there is none."""
    i = text.rfind("Answer:")
    return (text[i + 7:] if i >= 0 else text.split("Reasoning:")[-1]).strip()


class OllamaBackend:
    name = "ollama"

    def __init__(self, cfg: LLMConfig):
        self.cfg = cfg
        self.last_stats: dict = {}   # timings from the last streamed reply (counts/durations only, no text)
        self.client = httpx.AsyncClient(base_url=cfg.host, timeout=cfg.timeout_s)
        # Speed (2026-11-19, config/evolution.json "stable_tools"): a function returning the tool list to send with EVERY
        # reply, or None. Why: qwen3.5 puts the tool definitions FIRST in the system message, so a reply that carries tools
        # differs from one that doesn't from the very first token and the model re-reads the whole ~6,300-token prompt
        # (measured: first word 32 s median on tool turns vs 3.5 s, and the next plain turn often paid again).
        # Sending the same list on every turn keeps one shared beginning. The server sets this; None = off.
        self.stable_tools = None
        self.think_turns = 0          # replies that were allowed to think first (think_hard), and how many ran out of time and were answered normally
        self.think_timeouts = 0
        self.plain_tool_calls = 0     # plain turns where the model asked for a tool anyway (answered again without tools)

    def _body(self, messages: list[Message], **extra) -> dict:
        body = {"model": self.cfg.model, "messages": messages, "keep_alive": self.cfg.keep_alive,
                "options": {"temperature": self.cfg.temperature, **self.cfg.options}} | extra
        if self.cfg.think is not None:
            body["think"] = self.cfg.think
        return body

    async def chat(self, messages: list[Message]) -> EchoReply:
        r = await self.client.post("/api/chat", json=self._body(messages, stream=False, format=RESPONSE_JSON_SCHEMA))
        r.raise_for_status()
        return parse_reply(r.json()["message"]["content"])

    async def chat_stream(self, messages: list[Message], model: str | None = None, think_s: float | None = None, think_model: str | None = None,
                          think_messages: list[Message] | None = None) -> AsyncIterator[str]:
        """Plain-text streaming (no JSON mode), so speech can start on the first words.
        `model`: answer with this other model for this one reply (coding requests, llm.code_model): no thinking switch, no tools.
        `think_s`: a hard question (core/controller.py "reasoning"): let the model think first, for at most this many seconds; the thinking itself is
        never shown or spoken. If it hasn't started answering by then it is cut off and the question is answered the ordinary way.
        `think_model`: do the thinking-and-answering on this other model (it has its own runner, so the everyday model's saved prompt is untouched, and it
        lets go of the memory 10 minutes after the last hard question); `think_messages`: what it is sent (a shorter prompt, so it need not re-read everything)."""
        if model and model != self.cfg.model:
            async for p in self._stream_plain(messages, None, model):
                yield p
            return
        tl = self.stable_tools() if self.stable_tools else None
        if think_s and self.cfg.think is not None:
            self.think_turns += 1
            gave, timed = False, False
            other = think_model if think_model and think_model != self.cfg.model else None
            if other and not has_thinking_mode(other):      # e.g. llama3.1:8b: no thinking mode, so it reasons step by step in plain text; only the final answer is spoken
                base = list(think_messages or messages)
                if base and base[0].get("role") == "system":
                    base[0] = dict(base[0], content=base[0]["content"] + COT_RULE)
                else:
                    base = [{"role": "system", "content": COT_RULE.strip()}, *base]
                async def _collect() -> str:
                    acc = ""
                    async for p in self._stream_plain(base, None, other, None):
                        if p is not _TOOL_ASKED:
                            acc += p
                    return acc
                whole, timed = "", False
                try:
                    whole = await asyncio.wait_for(_collect(), think_s)
                except (asyncio.TimeoutError, httpx.HTTPError):    # too slow, or the model could not be reached: the everyday model answers instead
                    timed = True
                if whole and not timed and (ans := final_answer(whole)):
                    yield ans
                    return
                self.think_timeouts += int(timed)
                timed = False
                other, think_s = None, 0.0      # (the step-by-step try is over: answer the ordinary way below)
            agen = self._stream_plain(think_messages or messages if other else messages, None if other else tl, other, think_s) if think_s else None
            deadline, first = time.perf_counter() + (think_s or 0), None
            try:      # until the first spoken word the clock is real time (a model that is silent while it loads or reads must not hang the reply)
                if agen is None:
                    raise StopAsyncIteration
                while True:
                    p = await asyncio.wait_for(agen.__anext__(), max(0.1, deadline - time.perf_counter()))
                    if p is _THINK_TIMEOUT:
                        timed = True
                        break
                    if p is not _TOOL_ASKED:
                        first = p
                        break
            except StopAsyncIteration:
                pass
            except (asyncio.TimeoutError, httpx.HTTPError):
                timed = True
            if first is not None:
                gave = True
                yield first
                async for p in agen:
                    if p is not _TOOL_ASKED and p is not _THINK_TIMEOUT:
                        yield p
            elif agen is not None:
                await agen.aclose()
            if gave:
                return
            self.think_timeouts += int(timed)      # nothing was said: answer it the ordinary way below
        if not tl:
            async for p in self._stream_plain(messages, None):
                yield p
            return
        gave, asked = False, False
        async for p in self._stream_plain(messages, tl):
            if p is _TOOL_ASKED:      # a tool was requested on a plain turn: nothing for the voice to say
                asked = True
                continue
            gave = True
            yield p
        if asked and not gave:        # rare: answer again exactly as before (this costs one full re-read)
            self.plain_tool_calls += 1
            # 2026-11-26: the tools block is the very start of the prompt, so dropping it made the model re-read everything (15 s, seen in the log). Keep the
            # SAME tools and only add a note at the end of the last message (the tail is all that gets read again); if it still asks, the old way.
            again = [dict(m) for m in messages]
            for m in reversed(again):
                if m.get("role") == "user":
                    m["content"] = f"{m['content']}\n\n[Answer in words now; no tool is needed for this.]"
                    break
            said = False
            async for p in self._stream_plain(again, tl):
                if p is _TOOL_ASKED:
                    continue
                said = True
                yield p
            if not said:
                async for p in self._stream_plain(messages, None):
                    yield p

    async def _stream_plain(self, messages: list[Message], tools: list[dict] | None, model: str | None = None, think_s: float | None = None) -> AsyncIterator[str]:
        t0, thinking = time.perf_counter(), 0   # characters of thinking (thinking models think before the first spoken word)
        body = self._body(messages, stream=True)
        _fp("reply" + (f"[{model}]" if model else ""), messages, tools, body.get("think"), f"think_s {think_s}" if think_s else "")
        if model:   # another model for this reply: its own plain settings (models without a thinking mode refuse "think"), unloaded when idle
            body["model"], body["keep_alive"] = model, "10m"
            body.pop("think", None)
            body["options"] = {"temperature": min(self.cfg.temperature, 0.5), "top_p": 0.9}
            if think_s:
                body["options"] = {"temperature": self.cfg.temperature, **self.cfg.options}      # a thinking model gets the everyday sampling settings
        if think_s:
            body["think"] = True
        if tools:
            body["tools"] = tools
        spoke = False
        async with self.client.stream("POST", "/api/chat", json=body) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if not line:
                    continue
                piece = json.loads(line)
                thinking += len(piece.get("message", {}).get("thinking") or "")
                if think_s and not spoke and time.perf_counter() - t0 > think_s:
                    yield _THINK_TIMEOUT      # out of time: closing the request stops the model
                    return
                spoke = spoke or bool(piece.get("message", {}).get("content"))
                if piece.get("message", {}).get("tool_calls"):
                    yield _TOOL_ASKED
                if piece.get("message", {}).get("content"):
                    yield piece["message"]["content"]
                if piece.get("done"):
                    ns = 1e6
                    self.last_stats = {"prompt_tokens": piece.get("prompt_eval_count", 0),
                                       "prompt_ms": round(piece.get("prompt_eval_duration", 0) / ns),
                                       "reply_tokens": piece.get("eval_count", 0),
                                       "reply_ms": round(piece.get("eval_duration", 0) / ns),
                                       "load_ms": round(piece.get("load_duration", 0) / ns), "thinking_chars": thinking}
                    break

    async def chat_stream_tools(self, messages: list[dict], tools: list[dict] | None) -> AsyncIterator[dict]:
        """Streaming with Ollama's native tool calling (core/tools.py). Yields {"content": str} pieces and, when the model
        wants tools, {"tool_calls": [...]}. Timings land in last_stats like chat_stream."""
        body = self._body(messages, stream=True)
        _fp("reply-tools", messages, tools, body.get("think"))
        if tools:
            body["tools"] = tools
        thinking = 0
        async with self.client.stream("POST", "/api/chat", json=body) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if not line:
                    continue
                piece = json.loads(line)
                msg = piece.get("message", {})
                thinking += len(msg.get("thinking") or "")
                if msg.get("tool_calls"):
                    yield {"tool_calls": msg["tool_calls"]}
                if msg.get("content"):
                    yield {"content": msg["content"]}
                if piece.get("done"):
                    ns = 1e6
                    prev = self.last_stats if self.last_stats.get("rounds") else {}
                    self.last_stats = {"prompt_tokens": piece.get("prompt_eval_count", 0),
                                       "prompt_ms": round(piece.get("prompt_eval_duration", 0) / ns) + prev.get("prompt_ms", 0),
                                       "reply_tokens": piece.get("eval_count", 0) + prev.get("reply_tokens", 0),
                                       "reply_ms": round(piece.get("eval_duration", 0) / ns) + prev.get("reply_ms", 0),
                                       "load_ms": round(piece.get("load_duration", 0) / ns), "thinking_chars": thinking,
                                       "rounds": prev.get("rounds", 0) + 1}
                    break

    def exact_prefix(self, messages: list[Message]) -> str | None:
        """The conversation so far exactly as Ollama renders it for qwen3.5 with thinking off — every message up to,
        not including, the next user message — or None for other models/settings.

        Why (measured 2026-11-03, real model, copy of memory): qwen3.5 can only resume from a saved point, and the old
        warm-up ended with a stand-in "Hello." message, so the next real message had to re-read ~500 tokens: 2.5 s
        before the first word even with no memory notes. Warming exactly up to the point where the next message
        starts: 0.25 s (with notes 4.7 → 2.5 s). The real reply's prompt is unchanged; only the warm-up differs, so a
        wrong rendering here could only cost speed, never change what Echo says. Checked against Ollama's own
        rendering by prompt token count and by the resulting speed (tests/test_executive.py, scripts/eval_executive.py)."""
        if not str(self.cfg.model).startswith("qwen3.5") or self.cfg.think is not False:
            return None
        if any(m.get("role") not in ("system", "user", "assistant") or m.get("images") or m.get("tool_calls")
               for m in messages):
            return None
        return "".join(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages)

    async def _rendered_prefix(self, messages: list[Message], tools: list[dict]) -> str | None:
        """Ollama's own rendering of these messages WITH the tools block (it only renders, nothing is run), cut where the
        last user message (the warm-up's stand-in) starts. None if this Ollama can't render (then the caller reads it
        the ordinary way: slower, never wrong)."""
        try:
            r = await self.client.post("/api/chat", json=self._body(messages, stream=False, tools=tools,
                                                                    _debug_render_only=True))
            text = (r.json().get("_debug_info") or {}).get("rendered_template") or ""
        except (httpx.HTTPError, ValueError):
            return None
        cut = text.rfind("<|im_start|>user\n")
        return text[:cut] if cut > 0 else None

    async def warm(self, messages: list[Message]) -> None:
        """Read the prompt once (one token of output) so the first real reply can reuse it. `messages` ends with a
        stand-in user message; with qwen3.5 only what comes before it is read, exactly (see exact_prefix)."""
        tl = self.stable_tools() if self.stable_tools else None
        if tl:   # the tools block is part of the beginning every reply shares: warm exactly what Ollama will build
            plain = self.cfg.think is False and not any(
                m.get("role") not in ("system", "user", "assistant") or m.get("images") or m.get("tool_calls") for m in messages)
            prefix = await self._rendered_prefix(messages, tl) if plain else None     # any model Ollama can render (not only qwen3.5)
        else:
            prefix = self.exact_prefix(messages[:-1])
        if prefix is not None:
            _fp("warm-raw", messages, tl, False, f"prefix_head {hashlib.sha1(prefix[:400].encode()).hexdigest()[:6]} has_tools_block {'# Tools' in prefix[:3000]}")
            await self.client.post("/api/generate", json={
                "model": self.cfg.model, "raw": True, "prompt": prefix, "stream": False, "keep_alive": self.cfg.keep_alive,
                "options": {"temperature": 0, **self.cfg.options, "num_predict": 1}})
            return
        body = self._body(messages, stream=False)
        if tl:
            body["tools"] = tl
        body["options"] = {**body["options"], "num_predict": 1}
        _fp("warm-chat", messages, tl, False)
        body["think"] = False if self.cfg.think is not None else None   # reading the prompt is enough
        await self.client.post("/api/chat", json={k: v for k, v in body.items() if v is not None})

    async def health(self) -> dict:
        try:
            r = await self.client.get("/api/tags", timeout=3)
            names = [m["name"] for m in r.json().get("models", [])]
            have = set(names) | {n[:-7] for n in names if n.endswith(":latest")}   # Ollama lists "name:latest" for a model pulled without a tag; the config may say just "name"
            return {"ok": self.cfg.model in have, "backend": self.name,
                    "model": self.cfg.model, "installed": names}
        except httpx.HTTPError as e:
            return {"ok": False, "backend": self.name, "error": type(e).__name__}


def make_backend(cfg: LLMConfig) -> LLMBackend:
    if cfg.backend == "ollama":
        return OllamaBackend(cfg)
    if cfg.backend == "echo":
        return EchoBackend()
    raise ValueError(f"unknown LLM backend: {cfg.backend}")


class _Answer:
    """Just enough of an httpx.Response for the callers of chat_post."""

    def __init__(self, data: dict):
        self._data = data

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._data


def _json_part(text: str) -> str:
    """The JSON in a reply that may have code fences or words around it."""
    a, b = text.find("{"), text.rfind("}")
    return text[a:b + 1] if a != -1 and b > a else text


def _post(url: str, body: dict, timeout: float):
    """httpx.post, except inside a background job (core/sched.py): then the request runs on Echo's event loop and is
    cancelled the moment someone starts talking (Ollama stops it at once; the job retries later)."""
    from core.sched import SCHED
    if "127.0.0.1" in url or "localhost" in url:   # 2026-11-26: a job sent to another machine (the tower) leaves Echo's conversation cache alone
        SCHED.cache_used(SCHED.current_job() or "other")   # Phase 7: the conversation must be read again afterwards
    if not SCHED.current_job() or SCHED.loop is None:
        return httpx.post(url, timeout=timeout, json=body)

    async def go():
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.post(url, json=body)
            await r.aread()
            return r
    return SCHED.call(go)


def chat_post(host: str, body: dict, timeout: float):
    """POST /api/chat for background jobs. Some models (qwen3.5 on Ollama's MLX engine) can't do Ollama's structured
    output ("format"); then the same request is sent without it, asking for JSON in words, and the JSON part of the
    reply is returned in its place. Same shape as httpx.post(...): call .raise_for_status(), then .json()."""
    r = _post(f"{host}/api/chat", body, timeout)
    if getattr(r, "status_code", 200) < 400 or "format" not in body or "structured output" not in r.text:
        return r
    plain = {k: v for k, v in body.items() if k != "format"}
    msgs = [dict(m) for m in body["messages"]]
    schema = body["format"] if isinstance(body["format"], dict) else None
    msgs[-1]["content"] += ("\n\nAnswer with JSON only, nothing else." +
                            (f" It must match this JSON schema: {json.dumps(schema)}" if schema else ""))
    plain["messages"] = msgs
    r = _post(f"{host}/api/chat", plain, timeout)
    r.raise_for_status()
    data = r.json()
    data["message"]["content"] = _json_part(data["message"].get("content", ""))
    return _Answer(data)
