"""Echo repeating people (2026-11-19, found in the log: asked "how are you going", then told "I'm just sitting here at work, a few more hours left", Echo answered with
the owner's own sentence as if it were Echo's, and then with its previous reply again; 3 of 17 replies since the switch to the 1-bit model did this).

A guard on the STREAM of a reply, before it is shown or spoken. It holds back only the first few words, and only while they could still turn out to be a copy:
  * the reply begins with the person's own words ("I'm just sitting here at work…") -> those words are dropped and the reply goes on from where Echo's own words start;
  * the reply begins like its previous reply (the same six words in a row) -> that attempt is stopped and Echo answers once more, told to use new words;
  * if after dropping the person's words nothing is left, that also counts as a repeat (one more try).
A normal reply is not delayed at all: its first word already shows it is not a copy, so it is passed on at once. Nothing else is touched; any trouble and the stream is passed on as it came.
"""
from __future__ import annotations

import re
from typing import AsyncIterator, Awaitable, Callable

TAG = re.compile(r"^\s*\[[a-zA-Z]+\]\s*")
HINT = "\n\n[Answer in new words. Don't repeat what he just said, and don't repeat my last reply.]"
stats = {"parrot_cut": 0, "self_repeat_retry": 0, "empty_retry": 0}


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def drop_words(text: str, n: int) -> str:
    """The text without its first n words (and the punctuation right after them), first letter upper-cased."""
    pos = 0
    for m in re.finditer(r"[A-Za-z0-9']+", text):
        if n <= 0:
            break
        pos, n = m.end(), n - 1
    rest = re.sub(r"^[\s,.;:!?\-–—…]+", "", text[pos:])
    return rest[:1].upper() + rest[1:] if rest else rest


async def guard(stream: AsyncIterator[str], user_text: str, prev_reply: str, retry: Callable[[], AsyncIterator[str]] | None = None,
                _retried: bool = False) -> AsyncIterator[str]:
    u, p = words(user_text), words(prev_reply)
    p6 = {tuple(p[i:i + 6]) for i in range(len(p) - 5)} if len(p) >= 6 else set()
    can_parrot = len(u) >= 4
    buf, head_done = "", False
    aiter = stream.__aiter__()

    def verdict(final: bool):
        """('wait',) | ('pass', text) | ('drop', k, text) | ('empty',) | ('selfrepeat',) for what has been held so far. While the stream is still going the
        last word may be only half there ("I" before "'m"), so it is compared as a beginning, not as a whole word."""
        if not final and (can_parrot or p6) and re.match(r"^\s*\[[a-zA-Z]{0,16}$", buf):      # the expression tag is only half there
            return ("wait",)
        tag = TAG.match(buf)
        body = buf[tag.end():] if tag else buf
        allw = words(body)
        partial = (not final) and bool(allw) and bool(re.search(r"[A-Za-z0-9']$", body))
        r, tail = (allw[:-1], allw[-1]) if partial else (allw, "")
        if not allw and not final and (can_parrot or p6):       # only a tag so far: no words to judge yet
            return ("wait",)
        # the person's words, possibly without their first one or two words ("Well, I'm just sitting here..." said back as "I'm just sitting here...")
        still_parrot, best = False, None
        for off, roff in ((0, 0), (1, 0), (2, 0), (0, 1), (1, 1)):         # (words of his left out, words of Echo's own in front: "Oh, I'm just sitting here...")
            ref, rr = u[off:], r[roff:]
            if not can_parrot or len(ref) < 4 or (roff and len(r) < roff):
                continue
            k = 0
            while k < len(rr) and k < len(ref) and rr[k] == ref[k]:
                k += 1
            if k == len(rr) and k < len(ref) and (not tail or ref[k].startswith(tail)):
                still_parrot = True
            if k >= 4 and (k == len(ref) or k < len(rr) or final or (tail and k < len(ref) and not ref[k].startswith(tail))):
                best = max(best or 0, roff + k)
        if best:
            rest = drop_words(body, best)
            if not words(rest):
                return ("empty",) if final else ("wait",)
            return ("drop", best, (tag.group(0) if tag else "") + rest)
        if not final and len(r) >= 6 and tuple(r[:6]) in p6:
            return ("selfrepeat",)
        self_possible = bool(p6) and len(r) < 6 and any(tuple(r) == g[:len(r)] and (not tail or g[len(r)].startswith(tail)) for g in p6)
        if (still_parrot or self_possible) and not final:
            return ("wait",)
        return ("pass", buf)

    async for piece in aiter:
        if head_done:
            yield piece
            continue
        buf += piece
        v = verdict(False)
        if v[0] == "wait":
            continue
        if v[0] == "selfrepeat" and retry is not None and not _retried:
            stats["self_repeat_retry"] += 1
            await _close(aiter)
            async for x in guard(retry(), user_text, "", None, True):
                yield x
            return
        head_done = True
        if v[0] == "drop":
            stats["parrot_cut"] += 1
            yield v[2]
        else:
            yield buf
    if not head_done and buf:                                         # the stream ended while still holding
        v = verdict(True)
        if v[0] == "empty" and retry is not None and not _retried:
            stats["empty_retry"] += 1
            async for x in guard(retry(), user_text, "", None, True):
                yield x
        elif v[0] == "drop":
            stats["parrot_cut"] += 1
            yield v[2]
        elif v[0] != "empty":
            yield buf


async def _close(it) -> None:
    aclose = getattr(it, "aclose", None)
    if aclose is not None:
        try:
            await aclose()
        except Exception:  # noqa: BLE001
            pass
