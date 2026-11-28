from pathlib import Path

from core import workers as W

NODES = {"nodes": [
    {"id": "n1", "name": "tower", "node_type": "compute", "online": True, "last_seen_s": 2.0, "load": {"cpu_pct": 1.0, "governor": {"taking_work": True}},
     "inventory": {"machine_id": "m-tower", "ram_bytes": 34e9, "ollama": {"models": ["gemma4:12b-it-q4_K_M", "qwen3.5:9b"]}}},
    {"id": "n2", "name": "Bedroom-PC", "node_type": "compute", "online": True, "last_seen_s": 3.0, "load": {},
     "inventory": {"machine_id": "m-tower", "ollama": {"models": ["qwen3.5:9b"]}}},
    {"id": "n3", "name": "laptop", "node_type": "compute", "online": True, "last_seen_s": 4.0, "load": {"governor": {"taking_work": True}},
     "inventory": {"machine_id": "m-lap", "gpus": [{"name": "RTX 3050", "vram": "4096 MiB"}], "ollama": {"models": ["qwen3.5:4b"]}}},
    {"id": "n4", "name": "KernelOS-PC", "node_type": "compute", "online": True, "last_seen_s": 5.0, "load": {},
     "inventory": {"machine_id": "m-liv", "ollama": {"models": ["bonsai"]}}}], "jobs": {"done": 5}}


def fetch(url, token, timeout=2.0):
    if url.endswith("/status"):
        return NODES
    return [{"id": "j1", "project": "echo-offload", "status": "done", "node": "n3", "created": 10.0, "finished": 13.5, "attempts": 1}]


def test_status_counts_the_tower_once_and_marks_the_living_room_off_limits(tmp_path):
    s = W.status(Path(__file__).resolve().parents[1], fetch)
    by = {w["name"]: w for w in s["workers"]}
    assert s["reachable"] and by["Bedroom-PC"]["same_machine_as"] and not by["tower"]["same_machine_as"]
    assert by["KernelOS-PC"]["off_limits"] and by["laptop"]["gpus"] == ["RTX 3050 4096 MiB"]


def test_pick_follows_routes_and_never_the_living_room():
    root = Path(__file__).resolve().parents[1]
    assert W.pick("reasoning", root, fetch)["name"] == "tower"
    assert W.pick("light", root, fetch)["name"] == "laptop"
    assert W.pick("reasoning", root, fetch, need_model="no-such") is None
    assert W.pick("vision", root, lambda *a, **k: (_ for _ in ()).throw(OSError("down"))) is None


def test_history_names_the_worker_and_times_the_job():
    h = W.history(Path(__file__).resolve().parents[1], fetch)
    assert h[0]["worker"] == "laptop" and h[0]["seconds"] == 3.5


def test_unreachable_mesh_is_reported_not_raised():
    s = W.status(Path(__file__).resolve().parents[1], lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    assert s == {"reachable": False, "why": "OSError", "workers": [], "jobs": {}}


def test_revoked_nodes_are_not_workers():
    from copy import deepcopy
    nodes = deepcopy(NODES); nodes["nodes"][1]["status"] = "revoked"
    s = W.status(Path(__file__).resolve().parents[1], lambda url, token, timeout=2.0: nodes)
    assert [w["name"] for w in s["workers"]] == ["tower", "laptop", "KernelOS-PC"]
