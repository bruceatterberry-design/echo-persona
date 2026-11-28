"""Network allow-list for provider calls. Hosts come from data/evolve/protected/network.json (not from the tunable config), so tuning or learning code
can't widen it. Defaults: this Mac's Ollama and the three well-known provider hosts. Peers (e.g. Peer) are added by the owner only."""
from __future__ import annotations

import json
from urllib.parse import urlparse

from evolve import paths

DEFAULT_HOSTS = ["127.0.0.1", "localhost", "api.openai.com", "generativelanguage.googleapis.com", "api.anthropic.com"]


class NetworkDenied(Exception):
    pass


def hosts() -> list[str]:
    try:
        d = json.loads((paths.PROTECTED / "network.json").read_text())
        h = d.get("allowed_hosts")
        if isinstance(h, list):
            return [str(x).lower() for x in h]
    except (OSError, ValueError):
        pass
    return list(DEFAULT_HOSTS)


def check(url: str) -> None:
    if (paths.PROTECTED / "lockdown.json").exists():
        raise NetworkDenied("security lockdown: all outgoing provider calls are refused")
    u = urlparse(url)
    if u.scheme not in ("http", "https") or (u.hostname or "").lower() not in hosts():
        raise NetworkDenied(f"host not on the allow-list: {u.hostname}")
    if u.scheme == "http" and (u.hostname or "").lower() not in ("127.0.0.1", "localhost"):
        raise NetworkDenied("plain http is only allowed for this Mac")


def secret(provider: str) -> str | None:
    """A provider's key: macOS Keychain item (service 'echo-evolve', account = provider id), else env ECHO_EVOLVE_KEY_<ID>. Never stored in config or logs."""
    import os
    import subprocess
    v = os.environ.get("ECHO_EVOLVE_KEY_" + provider.upper().replace("-", "_"))
    if v:
        return v
    try:
        r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", "echo-evolve", "-a", provider, "-w"], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() or None if r.returncode == 0 else None
    except Exception:  # noqa: BLE001
        return None
