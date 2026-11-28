"""Keeping Echo's prompt warm: a re-read stopped by a conversation is retried once it is quiet; a failure never raises."""
import asyncio

import pytest

from core.warmkeep import keep_warm


class Stopped(Exception):
    pass


def run(coro):
    return asyncio.run(coro)


def test_warm_on_the_first_try():
    calls = []
    async def reread(why): calls.append(why)
    assert run(keep_warm(reread, lambda: 0.0, "plugin change", Stopped, now=lambda: 1000.0)) is True and calls == ["plugin change"]


def test_a_conversation_stops_it_then_it_waits_for_quiet_and_tries_again():
    clock = {"t": 100.0}
    slept = []
    attempts = []

    async def reread(why):
        attempts.append(clock["t"])
        if len(attempts) == 1:
            raise Stopped()                                     # someone started talking
    async def sleep(s):
        slept.append(s); clock["t"] += s                        # time passes while we wait
    # the last turn was at t=95: quiet only after 20 s
    ok = run(keep_warm(reread, lambda: 95.0, "plugin change", Stopped, quiet_s=20.0, poll_s=5.0, now=lambda: clock["t"], sleep=sleep))
    assert ok is True and len(attempts) == 2 and sum(slept) >= 15 and attempts[1] - 95.0 >= 20.0      # it did not retry while the conversation was still going


def test_it_keeps_waiting_while_the_conversation_goes_on_and_gives_up_after_the_tries():
    clock = {"t": 0.0}
    async def reread(why): raise Stopped()
    async def sleep(s): clock["t"] += s
    ok = run(keep_warm(reread, lambda: 0.0, "startup", Stopped, tries=3, quiet_s=10, poll_s=5, now=lambda: clock["t"], sleep=sleep))
    assert ok is False


def test_any_other_failure_is_swallowed_and_cancellation_is_not():
    async def boom(why): raise RuntimeError("model down")
    assert run(keep_warm(boom, lambda: 0.0, "x", Stopped, now=lambda: 1000.0)) is False
    async def cancelled(why): raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        run(keep_warm(cancelled, lambda: 0.0, "x", Stopped, now=lambda: 1000.0))


# ---- after every reply (the owner 2026-11-25: replies must start in 2-3 s) ----------------------------------------------------------------
from core.warmkeep import warm_after_turn


def test_warm_after_turn_waits_until_the_reply_has_been_spoken_then_reads_once():
    clock = {"t": 100.0}
    reads = []

    async def read(): reads.append(clock["t"])
    async def sleep(s): clock["t"] += s
    res = run(warm_after_turn(read, lambda: 104.0, Stopped, gap_s=1.0, poll_s=0.5, now=lambda: clock["t"], sleep=sleep))
    assert res == "warmed" and len(reads) == 1 and reads[0] >= 105.0                     # not while Echo is still talking


def test_warm_after_turn_is_stopped_quietly_failures_are_swallowed_and_cancel_propagates():
    async def stopped(): raise Stopped()
    async def boom(): raise RuntimeError("model down")
    async def noop(s): pass
    assert run(warm_after_turn(stopped, lambda: 0.0, Stopped, now=lambda: 10.0, sleep=noop)) == "stopped"
    assert run(warm_after_turn(boom, lambda: 0.0, Stopped, now=lambda: 10.0, sleep=noop)) == "failed"

    async def go():
        t = asyncio.get_event_loop().create_task(warm_after_turn(lambda: asyncio.sleep(0), lambda: 10 ** 12, Stopped, max_wait_s=999))   # speech "ends" far in the future
        await asyncio.sleep(0.05)
        t.cancel()                                                                               # a new message arrives while it is still waiting
        with pytest.raises(asyncio.CancelledError):
            await t
    run(go())


def _client(tmp_path, backend):
    from fastapi.testclient import TestClient
    from core.config import PersonaConfig
    from core.server import create_app
    from memory.store import MemoryStore
    return TestClient(create_app(PersonaConfig(), backend, MemoryStore(tmp_path / "m.sqlite")))


def _talk(ws, text):
    ws.send_json({"text": text})
    while True:
        m = ws.receive_json()
        if m.get("type") == "state" and m.get("state") == "idle":
            return


class Recording:
    """An offline model that also records every warm-up read."""
    def __new__(cls):
        from core.llm import EchoBackend

        class B(EchoBackend):
            def __init__(self): self.warms = []
            async def warm(self, messages): self.warms.append(messages)
        return B()


def test_after_a_reply_the_conversation_is_read_in_the_background_ready_for_the_next_message(tmp_path, monkeypatch):
    import time
    monkeypatch.delenv("ECHO_TURN_WARM", raising=False)
    b = Recording()
    with _client(tmp_path, b).websocket_connect("/ws") as ws:
        ws.receive_json()
        _talk(ws, "Tell me something nice about autumn")
        for _ in range(80):                                      # the reply is spoken (a second or two), then the read happens
            if b.warms:
                break
            time.sleep(0.1)
    assert len(b.warms) >= 1
    last = b.warms[-1]
    assert last[0]["role"] == "system" and last[-1] == {"role": "user", "content": "Hello."}                 # exactly the shape of a next message's beginning
    assert any("autumn" in m["content"] for m in last[1:-1])                                                    # and it includes the conversation up to now


def test_the_after_reply_read_can_be_switched_off(tmp_path, monkeypatch):
    import time
    monkeypatch.setenv("ECHO_TURN_WARM", "0")
    b = Recording()
    with _client(tmp_path, b).websocket_connect("/ws") as ws:
        ws.receive_json()
        _talk(ws, "Tell me something nice about autumn")
        time.sleep(3.5)
    assert b.warms == []
