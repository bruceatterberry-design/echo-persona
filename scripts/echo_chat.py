"""Send one typed message to Echo and print his reply (relay for the owner / Claude via Remote Control).

Usage:  .venv/bin/python scripts/echo_chat.py [--as claude|owner|loved_one] "Hi Echo, ..."
--as puts "(This is <who> speaking.)" in front, so Echo never has to guess who is talking (typed messages carry no voice check).
Connecting makes Echo's own window stand down, so it is reopened afterwards (add --no-reopen to skip).
"""
import asyncio, json, subprocess, sys, pathlib
import websockets

URL = "ws://127.0.0.1:8765/ws"
ROOT = pathlib.Path(__file__).resolve().parent.parent

async def ask(text: str) -> str:
    async with websockets.connect(URL, max_size=None) as ws:
        try:  # skip the greeting messages (history, hints)
            while True:
                await asyncio.wait_for(ws.recv(), timeout=1.5)
        except asyncio.TimeoutError:
            pass
        await ws.send(json.dumps({"text": text}))
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=120))
            if m.get("type") == "reply":
                return m.get("text", "")

if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--no-reopen"]
    who = None
    if "--as" in args:
        i = args.index("--as")
        who = args[i + 1].lower() if i + 1 < len(args) else None
        del args[i:i + 2]
    if not args:
        sys.exit(__doc__)
    prefix = {"claude": "(This is Claude, your big brother, speaking, not the owner.) ", "owner": "(This is the owner, the owner, speaking.) ",
              "loved_one": "(This is the loved one speaking.) "}.get(who or "", "")
    try:
        print(asyncio.run(ask(prefix + " ".join(args))))
    finally:
        if "--no-reopen" not in sys.argv:
            subprocess.run([str(ROOT / "scripts/open_echo.sh")], capture_output=True)
