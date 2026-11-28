import hashlib
import json
import subprocess
import sys

import pytest

import processing.ingest as ing
from tests.test_face import FAKE
from tests.test_studio import voice_like
from voice.stt import FakeSTT


@pytest.fixture
def ds(tmp_path, monkeypatch):
    fake = tmp_path / "facefind"
    fake.write_text(FAKE.format(py=sys.executable)); fake.chmod(0o755)
    monkeypatch.setattr(ing, "FACEFIND", fake)
    root = tmp_path / "ds"
    s = root / "raw/phone/20261101-090000"; s.mkdir(parents=True)
    wav = voice_like(3); (s / "take-001.wav").write_bytes(wav)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x480:rate=10:duration=2",
                    "-f", "lavfi", "-i", "sine=frequency=200:duration=2", "-shortest", str(s / "take-002.mp4")], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=1600x1200", "-frames:v", "1",
                    str(s / "take-003.jpg")], check=True)
    (s / "take-004.wav").write_bytes(wav)
    takes = [
        {"file": "take-001.wav", "take": "take-001", "task_id": "calm-01", "task_kind": "voice", "status": "kept",
         "prompt_text": "It's all right. Take a deep breath. We'll figure this out together."},
        {"file": "take-002.mp4", "take": "take-002", "task_id": "about_me-03", "task_kind": "answer", "status": "kept",
         "prompt_text": "How do you show respect?", "expression_label": None},
        {"file": "take-003.jpg", "take": "take-003", "task_id": "photo-straight", "task_kind": "photo", "status": "kept"},
        {"file": "take-004.wav", "take": "take-004", "task_id": "calm-02", "task_kind": "voice", "status": "rejected"},
    ]
    for t in takes:
        t["sha256"] = hashlib.sha256((s / t["file"]).read_bytes()).hexdigest()
    (s / "manifest.json").write_text(json.dumps({"takes": takes}))
    (s / "receipt.json").write_text("{}")
    return root


def test_ingest_routes_each_kind_once(ds):
    stt = FakeSTT("It's all right. Take a deep breath. We'll figure this out together.")
    assert ing.pending(ds) == ["20261101-090000"]
    rep = ing.process_all(ds, stt)[0]
    assert (rep["voice"], rep["videos"], rep["photos"], rep["answers"]) == (1, 1, 1, 1) and not rep["errors"]
    qc = json.loads((ds / "derived/voice/qc-v1/phone-20261101-090000/take-001.json").read_text())
    assert qc["read_match"] == 1.0 and qc["status"] == "kept" and qc["source"].startswith("raw/phone/")
    assert not (ds / "derived/voice/qc-v1/phone-20261101-090000/take-004.json").exists()   # rejected takes skipped
    frames = json.loads((ds / "derived/face/phone-frames-v1/20261101-090000/take-002/frames.json").read_text())
    assert frames["frames"] >= 3 and frames["kept"]
    ex = [json.loads(l) for l in (ds / "derived/personality/examples-v1.jsonl").read_text().splitlines()]
    assert ex[0]["question"] == "How do you show respect?" and ex[0]["reviewed"] is False
    assert (ds / "staging/face/photos-current/phone/20261101-090000-take-003.jpg").exists()
    assert ing.pending(ds) == [] and ing.process_all(ds, stt) == []        # done once


def test_studio_stats_count_phone_voice(ds):
    from voice.studio import Studio
    ing.process_all(ds, FakeSTT("x"))
    st = Studio(ds).stats()
    assert st["takes"] == 1 and "calm-01" in st["kept_prompt_ids"]


def test_failed_takes_are_retried_and_finished_ones_are_not_repeated(ds):
    """11-17 review (item 12): done.json used to be written even when takes failed, so a failed recording was skipped forever."""
    sid = "20261101-090000"
    calls = {"n": 0}
    class Flaky(FakeSTT):
        def transcribe_sync(self, audio, *a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("the speech model hiccuped")
            return super().transcribe_sync(audio, *a, **k)
    r1 = ing.process_session(ds, sid, Flaky())
    assert r1["errors"] and r1.get("retry") and sid in ing.pending(ds)                         # not "done": it will be offered again
    done = ds / "derived" / "phone" / ing.VERSION / sid
    first_ok = sorted(p.name for p in (done / "takes").glob("*.ok"))
    r2 = ing.process_session(ds, sid, FakeSTT())
    assert not r2["errors"] and (done / "done.json").exists() and sid not in ing.pending(ds)
    assert len(list((done / "takes").glob("*.ok"))) == 3                                       # every kept take finished
    assert r2["voice"] + r2["videos"] + r2["photos"] == 3 - len(first_ok)                      # finished takes were skipped on the retry
    ex = ds / "derived" / "personality" / "examples-v1.jsonl"
    if ex.exists():
        srcs = [json.loads(x)["source"] for x in ex.read_text().splitlines()]
        assert len(srcs) == len(set(srcs))                                                     # no example appended twice


def test_a_session_that_keeps_failing_is_given_up_not_retried_forever(ds):
    sid = "20261101-090000"
    class Broken(FakeSTT):
        def transcribe_sync(self, *a, **k):
            raise RuntimeError("always")
    for _ in range(ing.MAX_TRIES):
        r = ing.process_session(ds, sid, Broken())
    assert r.get("gave_up") and sid not in ing.pending(ds)
