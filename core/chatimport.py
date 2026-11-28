"""Import a person's AI-chat history so Echo knows what they already asked (the owner 2026-11-15).

"import ChatGPT" (the loved one or the owner) / "import Muse" (the owner: Meta's Muse, the Facebook/Orion assistant).
There is no way for Echo to log in to someone's account, and he never handles passwords: the person downloads their own
data export from the service and Echo reads that file, on this Mac only.
- ChatGPT: Settings -> Data controls -> Export data; the email brings a .zip with conversations.json.
- Muse (Meta): Facebook -> Settings -> Accounts Center -> Your information and permissions -> Download your information
  (JSON format, include the Meta AI / messages). Meta's file layout isn't documented, so the reader is deliberately
  tolerant (any thread with a Meta AI / Muse sender; or any list of role-tagged messages) and reports what it found.
Each question + answer pair goes into the answer book (core/answers.py) tagged with its source and owner, and is only used
for that owner. the loved one's text is scrubbed with the teacher roster first (student names → codes, identifying numbers removed).
The export file is only read (never changed, never uploaded); nothing is sent anywhere.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import zipfile
from pathlib import Path

MAX_JSON = 300 * 1024 * 1024
RECENT_DAYS = 90
SOURCES = {"chatgpt": "ChatGPT", "muse": "Muse"}
_WANT = re.compile(r"^\W*(?:(?:hey|hi|ok(?:ay)?|please)[, ]+)*(?:echo[, ]+)?(?:please[, ]+)?(?:can you |could you )?"
                   r"(?:import|sync|load|bring in)\s+(?:my\s+)?(?:(chat\s*-?\s*g\s*[a-z]{1,2}\s*[a-z]?|open\s*ai|chat\s*gee\s*pee\s*tee)|"
                   r"(muse|meta\s*ai|orion))\b", re.I)
_AI = re.compile(r"\b(?:meta ai|muse|orion|llama|ai assistant)\b", re.I)
HOW = {
    "chatgpt": ("In ChatGPT, open Settings, Data controls, then Export data. When the email arrives, download the zip and save it in "
                "the Downloads folder. Then say import ChatGPT again."),
    "muse": ("On Facebook, open Settings, Accounts Center, Your information and permissions, Download your information. Choose "
             "JSON, include the Meta AI chats, and save the zip in Downloads. Then say import Muse again."),
}


def wants_import(text: str) -> str | None:
    m = _WANT.match(text or "")
    if not m:
        return None
    return "chatgpt" if m.group(1) else "muse"


def _fix(s: str) -> str:
    """Facebook exports write UTF-8 as if it were Latin-1 ("â€™"); put it right when that is what happened."""
    try:
        return s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


# ---------- finding the file ----------
def candidates(source: str, root: Path) -> list[Path]:
    dirs = [Path.home() / "Downloads", Path.home() / "Desktop", root / "data" / "imports" / source, root / "data" / "imports"]
    cutoff = time.time() - RECENT_DAYS * 86400
    out = []
    for d in dirs:
        try:
            files = [p for p in d.iterdir() if p.is_file() and p.suffix.lower() in (".zip", ".json") and p.stat().st_mtime >= cutoff]
        except OSError:
            continue
        for p in files:
            if _looks_like(source, p):
                out.append(p)
    return sorted(set(out), key=lambda p: p.stat().st_mtime, reverse=True)


def _looks_like(source: str, p: Path) -> bool:
    name = p.name.lower()
    if source == "chatgpt":
        if p.suffix.lower() == ".json":
            return name.startswith("conversations")
        try:
            with zipfile.ZipFile(p) as z:
                return any(re.search(r"(?:^|/)conversations[^/]*\.json$", n) for n in z.namelist())
        except (zipfile.BadZipFile, OSError):
            return False
    if p.parent.name == "muse":
        return True
    return bool(re.search(r"facebook|meta|muse|orion|dyi", name))


def _json_files(p: Path, pick) -> list[tuple[str, object]]:
    out = []
    if p.suffix.lower() == ".json":
        if p.stat().st_size <= MAX_JSON:
            out.append((p.name, json.loads(p.read_text(encoding="utf-8", errors="replace"))))
        return out
    with zipfile.ZipFile(p) as z:
        for info in z.infolist():
            if info.filename.lower().endswith(".json") and pick(info.filename) and info.file_size <= MAX_JSON:
                try:
                    out.append((info.filename, json.loads(z.read(info).decode("utf-8", errors="replace"))))
                except ValueError:
                    continue
    return out


# ---------- ChatGPT ----------
def _chatgpt_path(conv: dict) -> list[dict]:
    """The messages of the conversation as it was last shown (follow current_node back to the start)."""
    mapping = conv.get("mapping") or {}
    node, seen, chain = conv.get("current_node"), set(), []
    if node not in mapping:   # no current_node: take the node with no children
        leaves = [k for k, v in mapping.items() if not v.get("children")]
        node = leaves[0] if leaves else None
    while node and node in mapping and node not in seen:
        seen.add(node)
        msg = mapping[node].get("message")
        if msg:
            chain.append(msg)
        node = mapping[node].get("parent")
    return list(reversed(chain))


def _text(msg: dict) -> str:
    parts = (msg.get("content") or {}).get("parts") or []
    return "\n".join(x for x in parts if isinstance(x, str)).strip()


def parse_chatgpt(data) -> list[tuple[str, str, str]]:
    pairs = []
    for conv in data if isinstance(data, list) else []:
        if not isinstance(conv, dict):
            continue
        cid = str(conv.get("conversation_id") or conv.get("id") or conv.get("title") or "")
        q = None
        for i, msg in enumerate(_chatgpt_path(conv)):
            role = (msg.get("author") or {}).get("role")
            t = _text(msg)
            if not t or (msg.get("metadata") or {}).get("is_user_system_message"):
                continue
            if role == "user":
                q = t
            elif role == "assistant" and q:
                pairs.append((f"{cid}:{i}", q, t))
                q = None
    return pairs


# ---------- Muse / Meta ----------
def _ts(m: dict) -> float:
    return float(m.get("timestamp_ms") or m.get("timestamp") or m.get("created_at") or m.get("create_time") or 0)


def _walk(o):
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)


def parse_meta(data) -> list[tuple[str, str, str]]:
    pairs = []
    for d in _walk(data):
        msgs = d.get("messages")
        if not isinstance(msgs, list) or not msgs or not all(isinstance(m, dict) for m in msgs[:5]):
            continue
        names = " ".join(str(x.get("name", x)) if isinstance(x, dict) else str(x) for x in (d.get("participants") or []))
        thread_ai = bool(_AI.search(names + " " + str(d.get("title") or d.get("thread_name") or "")))
        q_parts: list[str] = []
        for m in sorted(msgs, key=_ts):
            body = m.get("content") or m.get("text") or m.get("message") or ""
            if isinstance(body, dict):
                body = body.get("text", "")
            body = _fix(str(body)).strip()
            who = str(m.get("sender_name") or m.get("author") or m.get("role") or "")
            if not body or not who:
                continue
            is_ai = bool(_AI.search(_fix(who))) or who.lower() in ("assistant", "ai")
            if not is_ai and not (thread_ai or who.lower() in ("user", "human")):
                continue   # an ordinary chat between people: not the AI's business
            if is_ai:
                if q_parts:
                    q = " ".join(q_parts)
                    pairs.append((hashlib.sha1(f"{q}|{body}|{_ts(m)}".encode()).hexdigest()[:20], q, body))
                    q_parts = []
            else:
                q_parts.append(body)
    return pairs


# ---------- the whole import ----------
def run(source: str, owner: str | None, book, root: Path, roster_path: Path | None = None) -> str:
    """What Echo says. Reads the newest matching export, scrubs it (the loved one), keeps the pairs in the answer book."""
    label = SOURCES[source]
    if not owner or owner == "unknown":
        return f"Who's asking, the loved one or the owner? Say \"this is the loved one\" or \"this is the owner\", then ask me to import {label} again."
    if source == "muse" and owner != "owner":
        return "Muse is the owner's account, so only the owner can ask me to import it."
    found = candidates(source, root)
    if not found:
        return f"I couldn't find your {label} download yet. {HOW[source]}"
    p = found[0]
    try:
        if source == "chatgpt":
            files = _json_files(p, lambda n: re.search(r"(?:^|/)conversations[^/]*\.json$", n))
            pairs = [x for _, d in files for x in parse_chatgpt(d)]
        else:
            files = _json_files(p, lambda n: True)
            pairs = [x for _, d in files for x in parse_meta(d)]
    except (OSError, zipfile.BadZipFile, ValueError):
        return f"I found {p.name} but couldn't read it. Please download a fresh {label} export and try again."
    if not pairs:
        return (f"I opened {p.name} but found no {label} questions and answers in it. "
                + ("Make sure the Meta AI chats were included in the download." if source == "muse" else ""))
    roster = []
    if owner == "loved_one" and roster_path:
        try:
            roster = json.loads(Path(roster_path).read_text())
        except (OSError, ValueError):
            roster = []
    from teacher import deid
    clean_pairs = [(i, deid.scrub(q, roster) if owner == "loved_one" else q, deid.scrub(a, roster) if owner == "loved_one" else a) for i, q, a in pairs]
    added, skipped = book.import_pairs(source, owner, clean_pairs)
    learned = 0
    if source == "chatgpt" and owner == "loved_one":    # how ChatGPT made the sheets and documents she asked for (core/docstyle.py)
        try:
            from core import docstyle
            learned = docstyle.learn(clean_pairs)
        except Exception:  # noqa: BLE001
            learned = 0
    when = time.strftime("%B %-d", time.localtime(p.stat().st_mtime))
    return (f"Done. I read {len(pairs)} questions and answers from your {label} download ({when}) and kept {added} new ones"
            f"{f', {skipped} were already there or not worth keeping' if skipped else ''}. "
            f"When you ask me something you've already asked {label}, I'll know the answer. "
            + (f"I also found {learned} documents you asked ChatGPT to make, and I learned how you like them laid out. " if learned else "")
            + "You can delete the zip file whenever you like.")
