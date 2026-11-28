"""Where Echo Evolve keeps things. Config is split: TUNABLE (config/evolve.json, bounded optimisation may change it later) and
PROTECTED (data/evolve/protected/, written only by the owner's scripts: PIN hash, security policy, kill switch)."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(os.environ.get("EVOLVE_ROOT") or Path(__file__).resolve().parents[1])
CONFIG = ROOT / "config" / "evolve.json"
DATA = ROOT / "data" / "evolve"
PROTECTED = DATA / "protected"
DB = DATA / "evolve.sqlite"
AUDIT = DATA / "audit.jsonl"
LOCK = PROTECTED / "SUSPENDED.json"        # present = module suspended (kill switch / security trip). Removing it needs the PIN (recovery).
PIN_FILE = PROTECTED / "pin.json"


def ensure() -> None:
    """Create the folders (mode 700) if they are missing. An existing folder's mode is NOT touched: loosened permissions are something the supervisor must see, not something to quietly repair."""
    for d in (DATA, PROTECTED):
        if not d.exists():
            d.mkdir(parents=True, exist_ok=True)
            os.chmod(d, 0o700)
