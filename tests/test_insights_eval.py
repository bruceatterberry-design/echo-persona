"""The Phase 6 regression check (scripts/eval_insights.py) must pass against the saved baseline on the frozen synthetic set."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_frozen_set_no_regression_against_baseline():
    spec = importlib.util.spec_from_file_location("eval_insights", ROOT / "scripts" / "eval_insights.py")
    ev = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ev)
    base = json.loads(ev.BASELINE.read_text())
    assert ev.compare(ev.run(), base) == []
