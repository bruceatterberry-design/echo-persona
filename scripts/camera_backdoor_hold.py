#!/usr/bin/env python3
"""Point the carport camera at the back door for a while (the owner 11-24: the loved one leaves for work about 5:30-6:30 on weekdays, so her face is seen and greeted).
Run by launchd (com.echopersona.backdoor-hold) at 05:27 (60 min) and 06:26 (5 min). Uses the same command the Home screen's buttons use
(core/watchcontrol.py), so the camera service's own rules apply: an SOS or the white light wins, and the camera returns to its schedule afterwards.
usage: camera_backdoor_hold.py [minutes]"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import watchcontrol  # noqa: E402

minutes = int(sys.argv[1]) if len(sys.argv) > 1 else 60
r = watchcontrol.apply({"do": "goto", "name": "back door", "minutes": minutes})
print(r)
sys.exit(0 if r.get("ok") else 1)
