"""Keep Echo's prompt warm (the owner 2026-11-25: "can you make this a default behavior").

Any change to Echo's standing instructions (a plugin loaded or removed, a restart) means the model has to re-read about 8,000 tokens: 35-80 seconds
for whoever speaks next. Echo re-reads it in the background so nobody waits. But that background read is stopped the moment someone starts talking, and it
used to give up there, leaving the cache cold for the NEXT message. keep_warm tries again once things have been quiet for a while.
Rules only: no model call of its own (the caller passes the function that does the read).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

log = logging.getLogger("echo")


async def keep_warm(reread: Callable[[str], Awaitable[None]], last_turn_at: Callable[[], float], why: str, preempted: type[BaseException],
                    tries: int = 8, quiet_s: float = 20.0, poll_s: float = 5.0, now: Callable[[], float] = time.time,
                    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> bool:
    """Read the prompt into the model's cache. If a conversation stops it, wait until it has been quiet for `quiet_s`, then try again (up to `tries`).
    Returns True once warm. Never raises: a failed warm-up must not hurt anything."""
    for attempt in range(1, tries + 1):
        try:
            await reread(why)
            if attempt > 1:
                log.info("llm warm-up finished on attempt %d (%s)", attempt, why)
            return True
        except preempted:
            log.info("llm warm-up stopped: someone started talking (%s); will retry when it is quiet", why)
            waited = 0.0
            while now() - last_turn_at() < quiet_s and waited < 1800:
                await sleep(poll_s)
                waited += poll_s
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("llm warm-up failed (%s): %s", why, type(e).__name__)
            return False
    log.info("llm warm-up gave up after %d tries (%s)", tries, why)
    return False


async def warm_after_turn(read: Callable[[], Awaitable[None]], spoken_until: Callable[[], float], preempted: type[BaseException], gap_s: float = 1.0,
                          poll_s: float = 0.5, max_wait_s: float = 90.0, now: Callable[[], float] = time.time,
                          sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> str:
    """After a reply: wait until it has been SPOKEN (the voice and the model share the machine), then read the conversation up to where the next message will begin
    (Echo's exact warm-up, core/llm.py), so that message only reads what is new instead of the notes of the last one. A conversation that starts first stops it.
    Returns "warmed", "stopped" (someone started talking) or "failed". Cancelling the task while it waits is the normal way a new turn ends it."""
    waited = 0.0
    while now() < spoken_until() + gap_s and waited < max_wait_s:
        await sleep(poll_s)
        waited += poll_s
    try:
        await read()
        return "warmed"
    except preempted:
        return "stopped"
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        log.warning("turn warm-up failed: %s", type(e).__name__)
        return "failed"
