import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "loved_one_docs_lock.py"


def run(tmp_path, cmd, pw="", new=""):
    env = {**os.environ, "LOVED_ONE_DOCS_LOCK": str(tmp_path / "lock.json"), "LOVED_ONE_PW": pw, "LOVED_ONE_NEW": new}
    r = subprocess.run([sys.executable, str(SCRIPT), cmd], env=env, capture_output=True, text=True)
    return r.stdout.strip(), r.returncode


def test_first_password_then_check(tmp_path):
    assert run(tmp_path, "status")[0] == "unset"
    assert run(tmp_path, "set", new="abc")[0] == "short"                      # too short
    assert run(tmp_path, "set", new="sunshine1")[0] == "ok"
    assert run(tmp_path, "status")[0] == "set"
    assert run(tmp_path, "check", pw="sunshine1")[0] == "ok"
    assert run(tmp_path, "check", pw="wrong")[0] == "wrong"
    stored = (tmp_path / "lock.json").read_text()
    assert "sunshine1" not in stored and oct((tmp_path / "lock.json").stat().st_mode)[-3:] == "600"   # only a salted hash, owner-only


def test_change_needs_the_old_password(tmp_path):
    run(tmp_path, "set", new="sunshine1")
    assert run(tmp_path, "set", pw="nope", new="newpass99")[0] == "wrong"
    assert run(tmp_path, "set", pw="sunshine1", new="newpass99")[0] == "ok"
    assert run(tmp_path, "check", pw="newpass99")[0] == "ok" and run(tmp_path, "check", pw="sunshine1")[0] == "wrong"


def test_five_wrong_tries_lock_it(tmp_path):
    run(tmp_path, "set", new="sunshine1")
    for _ in range(5):
        run(tmp_path, "check", pw="bad")
    out, code = run(tmp_path, "check", pw="sunshine1")                         # even the right one waits
    assert out.startswith("locked") and code == 2


def test_url_points_to_loved_one_drive(tmp_path):
    out, _ = run(tmp_path, "url")
    assert out.startswith("https://drive.google.com/drive/") and "authuser=" in out


def test_login_url_prefills_loris_account(tmp_path):
    out, _ = run(tmp_path, "login_url")
    assert out.startswith("https://accounts.google.com/AccountChooser?Email=") and "lorid%40gmail.com" in out and "continue=https%3A%2F%2Fdrive.google.com" in out
