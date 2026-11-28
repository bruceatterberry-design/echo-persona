"""Versioned snapshots of the working system and rollback (brief section 7). A snapshot = Echo's config + personality, Echo Evolve's own database, a consistent copy of
memory.sqlite (SQLite online backup), the git commit of the code, and SHA-256 of every file. Code is rolled back with git (the snapshot says which commit); this module
restores config/data. Restoring needs the PIN, always takes a fresh snapshot first (so a rollback can itself be undone), and never touches memory unless asked for it
explicitly. The PIN hash, secrets and the Tower identity are never copied into a snapshot."""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
import tarfile
import time

from . import audit, paths, pin, store

KEEP = 12


def _sha(p) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _git(*a) -> str:
    try:
        return subprocess.run(["git", "-C", str(paths.ROOT), *a], capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def _backup_db(src, dst) -> bool:
    if not src.exists():
        return False
    a = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    b = sqlite3.connect(dst)
    try:
        a.backup(b)
    finally:
        b.close()
        a.close()
    return True


def create(label: str, with_memory: bool = True) -> dict:
    paths.ensure()
    sid = f"{time.strftime('%Y%m%d-%H%M%S')}-{''.join(c for c in label if c.isalnum() or c in '-_')[:30]}"
    d = paths.DATA / "snapshots" / sid
    d.mkdir(parents=True, exist_ok=False)
    d.chmod(0o700)
    files = {}
    cfg_dir = paths.ROOT / "config"
    if cfg_dir.is_dir():
        with tarfile.open(d / "config.tgz", "w:gz") as t:
            for name in ("config", "personality"):
                if (paths.ROOT / name).is_dir():
                    t.add(paths.ROOT / name, arcname=name, filter=lambda ti: None if "protected" in ti.name else ti)
        files["config.tgz"] = _sha(d / "config.tgz")
    if _backup_db(paths.DB, d / "evolve.sqlite"):
        files["evolve.sqlite"] = _sha(d / "evolve.sqlite")
    if with_memory and _backup_db(paths.ROOT / "data" / "memory.sqlite", d / "memory.sqlite"):
        files["memory.sqlite"] = _sha(d / "memory.sqlite")
    man = {"id": sid, "label": label, "created": round(time.time()), "git_head": _git("rev-parse", "HEAD"), "git_branch": _git("branch", "--show-current"),
           "git_dirty": bool(_git("status", "--porcelain", "--untracked-files=no")), "files": files}
    (d / "manifest.json").write_text(json.dumps(man, indent=1))
    with store.conn() as c:
        c.execute("INSERT INTO snapshots (created, label, path, sha256, git_ref) VALUES (?,?,?,?,?)", (time.time(), label[:60], str(d), _sha(d / "manifest.json"), man["git_head"]))
        rows = c.execute("SELECT id, path, label FROM snapshots ORDER BY id DESC").fetchall()
        for r in rows[KEEP:]:
            if not r["label"].startswith(("baseline", "keep")):
                shutil.rmtree(r["path"], ignore_errors=True)
                c.execute("DELETE FROM snapshots WHERE id=?", (r["id"],))
    audit.log("snapshot.created", id=sid, label=label[:40])
    return man


def list_() -> list[dict]:
    with store.conn() as c:
        return [{"id": r["id"], "label": r["label"], "created": r["created"], "path": r["path"], "git_ref": r["git_ref"]} for r in c.execute("SELECT * FROM snapshots ORDER BY id DESC LIMIT 30")]


def verify(sid: str) -> dict:
    d = paths.DATA / "snapshots" / sid
    try:
        man = json.loads((d / "manifest.json").read_text())
    except (OSError, ValueError):
        return {"ok": False, "why": "no such snapshot"}
    bad = [n for n, h in man["files"].items() if not (d / n).exists() or _sha(d / n) != h]
    return {"ok": not bad, "corrupt": bad, "git_head": man["git_head"], "git_dirty": man["git_dirty"]}


def restore(sid: str, pin_code: str, what: tuple = ("config",)) -> dict:
    """what: any of "config", "evolve_db", "memory". Memory restore replaces Echo's memory file: Echo's core must be stopped first (it is checked)."""
    if not pin.verify(pin_code):
        return {"ok": False, "why": "pin refused"}
    v = verify(sid)
    if not v["ok"]:
        return {"ok": False, "why": "snapshot missing or corrupt", "detail": v}
    d = paths.DATA / "snapshots" / sid
    if "memory" in what:
        try:
            import httpx
            httpx.get("http://127.0.0.1:8765/health", timeout=1)
            return {"ok": False, "why": "Echo's core is running; stop it before restoring memory"}
        except Exception:  # noqa: BLE001
            pass
    before = create("pre-restore-" + sid[-20:], with_memory="memory" in what)         # a rollback can itself be rolled back
    done = []
    if "config" in what and (d / "config.tgz").exists():
        with tarfile.open(d / "config.tgz") as t:
            names = [m for m in t.getmembers() if m.name.split("/")[0] in ("config", "personality") and ".." not in m.name and not m.name.startswith("/")]
            t.extractall(paths.ROOT, members=names, filter="data")
        done.append("config")
    if "evolve_db" in what and (d / "evolve.sqlite").exists():
        shutil.copy2(d / "evolve.sqlite", paths.DB)
        done.append("evolve_db")
    if "memory" in what and (d / "memory.sqlite").exists():
        for ext in ("-wal", "-shm"):
            (paths.ROOT / "data" / f"memory.sqlite{ext}").unlink(missing_ok=True)
        shutil.copy2(d / "memory.sqlite", paths.ROOT / "data" / "memory.sqlite")
        done.append("memory")
    audit.log("snapshot.restored", actor="owner", id=sid, parts=done, undo=before["id"])
    return {"ok": True, "restored": done, "undo_snapshot": before["id"], "code_note": f"code is not changed here: `git checkout {v['git_head'][:10]}` (or git revert) rolls the code back"}
