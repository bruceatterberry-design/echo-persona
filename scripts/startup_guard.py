#!/usr/bin/env python3
"""Startup rule: at login, only what Echo uses may start by itself. See config/startup_allow.json.
  startup_guard.py            apply (what the LaunchAgent runs at every login)
  startup_guard.py --dry-run  show what would be switched off
  startup_guard.py --restore  put back everything this guard switched off
Reversible: login items are re-created, launch-agent files are moved to ~/Library/LaunchAgents.off-by-echo/ and moved back. Never touches /Library, Apple items or apps you open yourself."""
import json, os, shutil, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENTS = Path.home() / "Library" / "LaunchAgents"
OFF = Path.home() / "Library" / "LaunchAgents.off-by-echo"
STATE = ROOT / "data" / "startup_guard.json"
LOG = ROOT / "logs" / "startup_guard.log"


def decide(login_items: list[dict], agents: list[dict], allow: dict) -> dict:
    """login_items: [{"name","path"}]; agents: [{"label","file"}] -> {"login_off": [...], "agents_off": [...], "kept": [...]}. Pure."""
    prefixes = tuple(allow.get("launch_agent_prefixes", []))
    labels, items = set(allow.get("launch_agent_labels", {})), set(allow.get("login_items", {}))
    out = {"login_off": [], "agents_off": [], "kept": []}
    for it in login_items:
        (out["kept"] if it["name"] in items else out["login_off"]).append(it if it["name"] not in items else it["name"])
    for a in agents:
        ok = a["label"].startswith(prefixes) or a["label"] in labels or a["label"].startswith("com.apple.")
        (out["kept"] if ok else out["agents_off"]).append(a["label"] if ok else a)
    return out


def _osa(script: str, timeout: int = 30) -> str:
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout).stdout.strip()


def login_items() -> list[dict]:
    """Needs macOS's Automation permission for System Events. From a background job without it the call hangs, so it is given 10 s, then skipped (the launch-agent half still runs)."""
    try:
        names = _osa('tell application "System Events" to get the name of every login item', 10)
        paths = _osa('tell application "System Events" to get the path of every login item', 10)
    except subprocess.TimeoutExpired:
        log("login items could not be read (System Events did not answer; Automation permission needed): skipped")
        return []
    n, p = [x.strip() for x in names.split(",") if x.strip()], [x.strip() for x in paths.split(",") if x.strip()]
    return [{"name": a, "path": b} for a, b in zip(n, p)]


def launch_agents() -> list[dict]:
    out = []
    for f in sorted(AGENTS.glob("*.plist")):
        try:
            label = subprocess.run(["plutil", "-extract", "Label", "raw", "-o", "-", str(f)], capture_output=True, text=True, timeout=10).stdout.strip() or f.stem
        except Exception:
            label = f.stem
        out.append({"label": label, "file": str(f)})
    return out


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    print(msg)


def apply(dry: bool = False) -> dict:
    allow = json.loads((ROOT / "config" / "startup_allow.json").read_text())
    plan = decide(login_items(), launch_agents(), allow)
    state = json.loads(STATE.read_text()) if STATE.exists() else {"login": [], "agents": []}
    for it in plan["login_off"]:
        log(f"{'would remove' if dry else 'removing'} login item {it['name']} ({it['path']})")
        if not dry:
            _osa(f'tell application "System Events" to delete login item "{it["name"]}"')
            state["login"].append(it)
    for a in plan["agents_off"]:
        log(f"{'would switch off' if dry else 'switching off'} launch agent {a['label']}")
        if not dry:
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{a['label']}"], capture_output=True, timeout=20)
            OFF.mkdir(exist_ok=True)
            dest = OFF / Path(a["file"]).name
            shutil.move(a["file"], dest)
            state["agents"].append({"label": a["label"], "file": str(dest), "was": a["file"]})
    if not dry:
        subprocess.run(["defaults", "write", "com.apple.loginwindow", "TALLogoutSavesState", "-bool", "false"], capture_output=True)   # no "reopen windows"
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state, indent=1))
    if not plan["login_off"] and not plan["agents_off"]:
        log("nothing to switch off")
    return plan


def restore() -> None:
    state = json.loads(STATE.read_text()) if STATE.exists() else {"login": [], "agents": []}
    for it in state["login"]:
        _osa(f'tell application "System Events" to make login item at end with properties {{path:"{it["path"]}", hidden:false}}'); log(f"restored login item {it['name']}")
    for a in state["agents"]:
        if Path(a["file"]).exists():
            shutil.move(a["file"], a["was"]); subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", a["was"]], capture_output=True); log(f"restored launch agent {a['label']}")
    STATE.write_text(json.dumps({"login": [], "agents": []}))


if __name__ == "__main__":
    if "--restore" in sys.argv:
        restore()
    else:
        apply(dry="--dry-run" in sys.argv)
