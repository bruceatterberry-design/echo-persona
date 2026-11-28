#!/usr/bin/env python3
"""The password behind the "the loved one's AI Documents" Desktop icon (scripts/make_loved_one_docs_app.sh).

Simple on purpose: no API key, no Google setup. the loved one chooses a password the first time; only a salted PBKDF2 hash is kept
(data/loved_one-docs-lock.json, owner-only). Five wrong tries in a row lock the icon for 60 seconds.
Commands: status | check | set | url | login_url        (the password comes in the environment: LOVED_ONE_PW, LOVED_ONE_NEW; never on the command line)
`url` prints the web address of her "AI Documents" folder in Google Drive (her Drive home until Echo has made the folder).
Google itself asks for her Google sign-in if Chrome isn't already signed in to her account.
This is a lock on the icon, not on Google Drive: Google's own sign-in is what protects the documents.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = Path(os.environ.get("LOVED_ONE_DOCS_LOCK") or ROOT / "data" / "loved_one-docs-lock.json")
ITER = 200_000
MAX_FAILS, LOCK_S = 5, 60


def load() -> dict:
    try:
        return json.loads(LOCK.read_text())
    except (OSError, ValueError):
        return {}


def save(d: dict) -> None:
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    LOCK.write_text(json.dumps(d))
    LOCK.chmod(0o600)


def derive(pw: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, ITER).hex()


def verify(pw: str) -> bool:
    d = load()
    return bool(d.get("hash")) and hmac.compare_digest(derive(pw, bytes.fromhex(d["salt"])), d["hash"])


def account() -> str:
    try:
        return str(json.loads((ROOT / "config" / "teacher.json").read_text()).get("docs_account") or "").lower()
    except (OSError, ValueError):
        return ""


def url() -> str:
    acct = account()
    try:
        fid = json.loads((ROOT / "data" / "teacher" / "google" / f"{acct}.json").read_text()).get("folder_id")
    except (OSError, ValueError):
        fid = None
    if fid and re.fullmatch(r"[\w-]+", fid):
        return f"https://drive.google.com/drive/folders/{fid}?authuser={acct}"
    return f"https://drive.google.com/drive/my-drive?authuser={acct}"


def login_url() -> str:
    """Google's account chooser with HER address filled in, which continues to her folder. Signed in already: straight through."""
    from urllib.parse import quote
    return f"https://accounts.google.com/AccountChooser?Email={quote(account())}&continue={quote(url(), safe='')}"


def main(cmd: str) -> int:
    d = load()
    if cmd == "status":
        print("set" if d.get("hash") else "unset")
        return 0
    if cmd == "url":
        print(url())
        return 0
    if cmd == "login_url":
        print(login_url())
        return 0
    pw = os.environ.get("LOVED_ONE_PW", "")
    if cmd in ("check", "set") and d.get("hash"):
        if time.time() < d.get("locked_until", 0):
            print(f"locked {int(d['locked_until'] - time.time()) + 1}")
            return 2
        if not verify(pw):
            d["fails"] = d.get("fails", 0) + 1
            if d["fails"] >= MAX_FAILS:
                d["fails"], d["locked_until"] = 0, time.time() + LOCK_S
            save(d)
            print("wrong")
            return 1
        d["fails"] = 0
        save(d)
    if cmd == "check":
        print("ok")
        return 0
    if cmd == "set":
        new = os.environ.get("LOVED_ONE_NEW", "")
        if len(new) < 6:
            print("short")
            return 3
        salt = secrets.token_bytes(16)
        save({"salt": salt.hex(), "hash": derive(new, salt), "set": time.strftime("%Y-%m-%d %H:%M")})
        print("ok")
        return 0
    return 4


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
