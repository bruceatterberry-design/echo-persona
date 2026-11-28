"""Echo Evolve's HTTP routes (mounted by core/server.py). Same rule as plugins: changing anything needs the x-echo-admin header."""
from __future__ import annotations

import asyncio
import json
import time

from fastapi import FastAPI, Header, HTTPException, Request

from . import audit, config, gate, proposals, status, store


def register(app: FastAPI, memory_adder=None, lesson_adder=None) -> None:
    def admin(h: str) -> None:
        if h != "1":
            raise HTTPException(403, "Not allowed.")

    @app.get("/api/evolve/status")
    async def get_status():
        return await asyncio.to_thread(status.build)

    @app.post("/api/evolve/enabled")
    async def enabled(request: Request, x_echo_admin: str = Header("")):
        admin(x_echo_admin)
        on = bool((await request.json()).get("on"))
        if on and gate.suspended():
            raise HTTPException(409, "Echo Evolve is suspended; resume it with the PIN first.")
        config.set_enabled(on)
        audit.log("enabled" if on else "disabled", actor="owner")
        return {"enabled": on}

    @app.post("/api/evolve/suspend")
    async def suspend(request: Request, x_echo_admin: str = Header("")):
        admin(x_echo_admin)
        gate.suspend(str((await request.json()).get("reason", "manual"))[:200], by="owner")
        return {"suspended": True}

    @app.post("/api/evolve/resume")
    async def resume(request: Request, x_echo_admin: str = Header("")):
        admin(x_echo_admin)
        if not await asyncio.to_thread(gate.resume, str((await request.json()).get("pin", ""))):
            raise HTTPException(403, "Refused.")
        return {"resumed": True}

    @app.get("/api/evolve/proposals")
    async def list_proposals(status_: str = "pending"):
        return {"proposals": await asyncio.to_thread(store.proposals, None if status_ == "all" else status_, 50)}

    @app.post("/api/evolve/proposals/{pid}/decide")
    async def decide(pid: int, request: Request, x_echo_admin: str = Header("")):
        """the owner only: needs the admin header AND the PIN. Marks approved/rejected; applying a change never happens here."""
        admin(x_echo_admin)
        b = await request.json()
        r = await asyncio.to_thread(proposals.decide, pid, bool(b.get("approve")), str(b.get("pin", "")))
        if not r["ok"]:
            raise HTTPException(403 if "pin" in r["why"] else 409, r["why"])
        return r

    @app.get("/api/evolve/discussions")
    async def discussions(limit: int = 10):
        def rows():
            with store.conn() as c:
                return [{"id": r["id"], "created": r["created"], "question": r["question"], "mode": r["mode"], "by": r["by"], "status": r["status"]}
                        for r in c.execute("SELECT * FROM discussions ORDER BY id DESC LIMIT ?", (min(limit, 50),))]
        return {"discussions": await asyncio.to_thread(rows)}

    @app.post("/api/evolve/discuss")
    async def discuss(request: Request, x_echo_admin: str = Header("")):
        """the owner starts a discussion with the enabled outside AIs. Needs the admin header. Nothing reaches memory; the result is a candidate awaiting the owner."""
        admin(x_echo_admin)
        b = await request.json()
        from .social import workflow
        r = await asyncio.to_thread(workflow.run, str(b.get("question", "")), "owner", str(b.get("mode", "research")), str(b.get("context", "")))
        if not r.get("ok"):
            raise HTTPException(409, r.get("why", "refused"))
        return {"id": r["id"], "conclusion": r["conclusion"], "conflicts": len(r["conflicts"]), "candidate": r["candidate"]}

    @app.get("/api/evolve/queue")
    async def get_queue():
        from . import curiosity
        return await asyncio.to_thread(curiosity.summary)

    @app.post("/api/evolve/queue")
    async def add_queue(request: Request, x_echo_admin: str = Header("")):
        admin(x_echo_admin)
        from . import curiosity
        b = await request.json()
        r = await asyncio.to_thread(curiosity.enqueue, str(b.get("question", "")), "owner", int(b.get("priority", 5) or 5))
        if not r["ok"]:
            raise HTTPException(409, r["why"])
        return r

    @app.post("/api/evolve/dream/sync")
    async def dream_sync(x_echo_admin: str = Header("")):
        admin(x_echo_admin)
        from . import dream
        return await asyncio.to_thread(dream.sync)

    @app.post("/api/evolve/dream/trust")
    async def dream_trust(x_echo_admin: str = Header("")):
        """the owner records the Tower that is answering right now as the expected service."""
        admin(x_echo_admin)
        from . import dream
        r = await asyncio.to_thread(dream.trust_current)
        if not r["ok"]:
            raise HTTPException(409, r["why"])
        return r

    @app.get("/api/evolve/candidates")
    async def candidates(status_: str = "awaiting_owner"):
        def rows():
            with store.conn() as c:
                return [{"id": r["id"], "created": r["created"], "text": r["text"], "trust": r["trust"], "provenance": json.loads(r["provenance"]), "status": r["status"]}
                        for r in c.execute("SELECT * FROM candidates WHERE status=? ORDER BY id DESC LIMIT 50", (status_,))]
        return {"candidates": await asyncio.to_thread(rows)}

    @app.post("/api/evolve/candidates/{cid}/decide")
    async def decide_candidate(cid: int, request: Request, x_echo_admin: str = Header("")):
        """the owner only (admin header + PIN). Accepting writes ONE memory through Echo's own store: status 'inferred' (never 'confirmed'), source evolve:unverified, text
        labelled as unverified research. Rejecting just closes it. Nothing here can create a trusted fact."""
        admin(x_echo_admin)
        b = await request.json()
        from . import pin
        if not await asyncio.to_thread(pin.verify, str(b.get("pin", ""))):
            raise HTTPException(403, "Refused.")
        def work():
            with store.conn() as c:
                r = c.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
                if not r or r["status"] != "awaiting_owner":
                    return 409, "no such candidate, or already decided"
                if not b.get("accept"):
                    c.execute("UPDATE candidates SET status='rejected', decided=? WHERE id=?", (time.time(), cid))
                    audit.log("candidate.rejected", actor="owner", candidate=cid)
                    return 200, {"status": "rejected"}
                if memory_adder is None:
                    return 409, "memory is not reachable from here"
                prov = json.loads(r["provenance"])
                mid = memory_adder("(Unverified research, not told by the owner) " + r["text"], min(0.6, float(prov.get("confidence", 0.5))), "evolve:unverified:" + ",".join(prov.get("providers") or [prov.get("tower", "tower")])[:120])
                c.execute("UPDATE candidates SET status='accepted', decided=? WHERE id=?", (time.time(), cid))
            audit.log("candidate.accepted", actor="owner", candidate=cid, memory=mid)
            store.add_history("memory", f"accepted unverified research into memory #{mid}", source="owner")
            return 200, {"status": "accepted", "memory_id": mid, "note": "stored as inferred, not confirmed"}
        code, out = await asyncio.to_thread(work)
        if code != 200:
            raise HTTPException(code, out)
        return out

    @app.post("/api/evolve/lessons/{pid}/apply")
    async def apply_lesson(pid: int, request: Request, x_echo_admin: str = Header("")):
        """the owner only (admin header + PIN), only for a lesson proposal he already approved."""
        admin(x_echo_admin)
        if lesson_adder is None:
            raise HTTPException(409, "Echo's lessons are not reachable from here")
        from . import lessons
        r = await asyncio.to_thread(lessons.apply, pid, str((await request.json()).get("pin", "")), lesson_adder)
        if not r["ok"]:
            raise HTTPException(403 if "pin" in r["why"] else 409, r["why"])
        return r

    @app.get("/api/evolve/lessons/{pid}/followup")
    async def lesson_followup(pid: int):
        from . import lessons
        return await asyncio.to_thread(lessons.followup, pid)
