"""Dependency intake (brief section 3 module 7): "download only from approved sources, with version pinning, integrity verification, dependency and licence review, and
isolated testing; never install an unverified executable or library into production". This module NEVER installs into Echo's environment. Steps:
  1. request  - exact version (==), expected SHA-256 and a wheel URL on an approved host, all supplied up front (nothing 'latest')
  2. fetch    - only from approved hosts, only a wheel (no sdist: no build scripts), into quarantine
  3. verify   - SHA-256 must equal the pinned one
  4. review   - licence from the wheel's own metadata against an allow-list; declared dependencies and console scripts listed for the owner
  5. trial    - installed with --no-deps into a THROW-AWAY virtualenv, imported there under the experiment sandbox (no network, no access to Echo's data)
  6. report   - stored for the owner; adding it to production is a separate, approved, human step."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
import zipfile
from urllib.parse import urlparse

from . import audit, experiment, paths, store

DEFAULT_HOSTS = ["files.pythonhosted.org"]
OK_LICENSES = ["MIT", "BSD", "Apache", "ISC", "PSF", "MPL", "Unlicense", "Python Software Foundation"]
PIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
VER_RE = re.compile(r"^\d+(\.\d+){0,3}([a-z0-9.+-]*)$")


def hosts() -> list[str]:
    try:
        return [str(h).lower() for h in json.loads((paths.PROTECTED / "deps.json").read_text()).get("hosts", DEFAULT_HOSTS)]
    except (OSError, ValueError, AttributeError):
        return list(DEFAULT_HOSTS)


def check_request(name: str, version: str, sha256: str, url: str) -> str | None:
    if not PIN_RE.match(name or ""):
        return "bad package name"
    if not VER_RE.match(version or "") or version in ("latest",):
        return "the version must be exact (e.g. 1.2.3)"
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        return "an expected SHA-256 (64 hex characters) is required"
    u = urlparse(url or "")
    if u.scheme != "https" or (u.hostname or "").lower() not in hosts():
        return f"host not approved: {u.hostname}"
    if not (u.path or "").endswith(".whl"):
        return "only wheel files (.whl) are accepted"
    return None


def fetch(url: str, dest, getter=None) -> None:
    if getter:
        dest.write_bytes(getter(url))
        return
    import httpx
    r = httpx.get(url, timeout=60, follow_redirects=False)
    r.raise_for_status()
    if len(r.content) > 50_000_000:
        raise ValueError("file too big")
    dest.write_bytes(r.content)


def review(wheel) -> dict:
    out = {"license": None, "license_ok": False, "requires": [], "console_scripts": [], "has_native_code": False}
    with zipfile.ZipFile(wheel) as z:
        names = z.namelist()
        meta = next((n for n in names if n.endswith(".dist-info/METADATA")), None)
        text = z.read(meta).decode("utf-8", "replace") if meta else ""
        lic = re.findall(r"^(?:License(?:-Expression)?): (.+)$", text, re.M) + re.findall(r"^Classifier: License :: (.+)$", text, re.M)
        out["license"] = "; ".join(lic)[:200] or None
        low = (out["license"] or "").lower()
        out["license_ok"] = bool(low) and any(k.lower() in low for k in OK_LICENSES) and not re.search(r"gpl|proprietary|commercial", low)      # LGPL counts as GPL here: the owner decides those by hand
        out["requires"] = re.findall(r"^Requires-Dist: (.+)$", text, re.M)[:30]
        ep = next((n for n in names if n.endswith(".dist-info/entry_points.txt")), None)
        if ep:
            txt = z.read(ep).decode("utf-8", "replace")
            sect = txt.split("[console_scripts]", 1)[1].split("[", 1)[0] if "[console_scripts]" in txt else ""
            out["console_scripts"] = re.findall(r"^\s*(\S+)\s*=", sect, re.M)[:20]
        out["has_native_code"] = any(n.endswith((".so", ".dylib", ".pyd", ".dll")) for n in names)
    return out


def intake(name: str, version: str, sha256: str, url: str, getter=None, trial: bool = True) -> dict:
    why = check_request(name, version, sha256, url)
    if why:
        audit.log("deps.refused", name=str(name)[:40], why=why[:80])
        return {"ok": False, "why": why}
    q = paths.DATA / "quarantine"
    q.mkdir(parents=True, exist_ok=True)
    wheel = q / url.rsplit("/", 1)[-1]
    try:
        fetch(url, wheel, getter)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "why": f"download failed ({type(e).__name__})"}
    got = hashlib.sha256(wheel.read_bytes()).hexdigest()
    if got != sha256:
        wheel.unlink(missing_ok=True)
        audit.log("deps.hash_mismatch", name=name[:40])
        return {"ok": False, "why": "SHA-256 does not match the pinned value; file deleted"}
    try:
        rev = review(wheel)
    except (zipfile.BadZipFile, KeyError):
        wheel.unlink(missing_ok=True)
        return {"ok": False, "why": "not a valid wheel"}
    rep = {"ok": True, "name": name, "version": version, "sha256": sha256, "review": rev, "trial": None}
    if trial:
        rep["trial"] = trial_import(wheel, name)
    rep["recommendation"] = ("acceptable for the owner to consider" if rev["license_ok"] and (rep["trial"] or {}).get("ok", True) else
                             "do not add: " + ("licence not on the allow-list" if not rev["license_ok"] else "trial import failed"))
    with store.conn() as c:
        c.execute("INSERT INTO dependencies (created, name, version, sha256, report) VALUES (?,?,?,?,?)", (time.time(), name, version, sha256, json.dumps(rep)))
    audit.log("deps.reviewed", name=name[:40], version=version[:20], license_ok=rev["license_ok"])
    return rep


def trial_import(wheel, name: str) -> dict:
    """Install --no-deps into a throw-away venv and import it under the experiment sandbox (no network, no Echo data)."""
    box = paths.DATA / "sandbox" / f"deps-{int(time.time())}"
    box.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run([sys.executable, "-m", "venv", str(box / "venv")], check=True, capture_output=True, timeout=120)
        py = str(box / "venv" / "bin" / "python")
        subprocess.run([py, "-m", "pip", "install", "--no-deps", "--no-index", "--disable-pip-version-check", str(wheel)], check=True, capture_output=True, timeout=120, cwd=str(box))
        mod = re.sub(r"[-.]", "_", name)
        p = subprocess.run(["/usr/bin/sandbox-exec", "-p", experiment.profile(box, False), py, "-I", "-c", f"import {mod}; print('imported')"], capture_output=True, text=True, timeout=60, cwd=str(box),
                           env={"PATH": "/usr/bin:/bin", "HOME": str(box)})
        return {"ok": "imported" in p.stdout, "note": (p.stderr.strip().splitlines() or [""])[-1][:150]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "note": type(e).__name__}
    finally:
        import shutil
        shutil.rmtree(box, ignore_errors=True)
