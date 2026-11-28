"""Build the owner's voice profile from his own recordings (studio takes + phone read-aloud, 2 mics) so Echo can tell
his voice from the loved one's. Usage: PYTHONPATH=. uv run python -m voice.enroll [--replace]
the loved one (or anyone else) enrolls on the "Who's talking" page instead, with her own consent."""
import json
import sys
from collections import defaultdict
from pathlib import Path

from core.config import load_config
from voice.speaker import SpeakerID
from voice.stt import decode_audio

PER_CATEGORY = 2   # studio: 2 takes from each of the 12 categories (calm, fast, storytelling…) → varied voice
PHONE = 6          # plus phone read-aloud takes (another mic, another room)


def main(replace: bool) -> None:
    cfg = load_config()
    raw = cfg.resolve(cfg.dataset_root) / "raw"
    by_cat = defaultdict(list)
    for m in sorted(raw.glob("voice/*/*.meta.json")):
        meta = json.loads(m.read_text())
        by_cat[meta.get("category", "?")].append(m.with_name(meta["take"] + ".wav"))
    files = [f for fs in by_cat.values() for f in fs[:PER_CATEGORY]]
    files += sorted(raw.glob("phone/*/*.wav"))[:PHONE]
    clips, srcs = [], []
    for f in files:
        try:
            a = decode_audio(f.read_bytes())
        except Exception:
            continue
        if len(a) >= 3 * 16000:
            clips.append(a[: 30 * 16000]); srcs.append(str(f.relative_to(raw.parent)))
    sid = SpeakerID(cfg.resolve(cfg.speaker_model), cfg.resolve(cfg.speakers_dir))
    print(sid.enroll("owner", clips, srcs, replace=replace))


if __name__ == "__main__":
    main("--replace" in sys.argv)
