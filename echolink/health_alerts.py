"""When should Echo text the owner about his own health? Pure decisions: readings in, messages out. No I/O, so it is easy to test.

the owner's picks (2026-11-16): severe weather warning, Echo stops working, tower or backup trouble. Rules chosen so a normal day sends NOTHING:
  * a service must be down for 5 checks in a row (about 5 minutes) before one text; one text per outage, none when it comes back
  * the tower must be offline 6 hours in a row (it is off sometimes on purpose); one text per outage
  * weather: each Severe/Extreme warning is texted once (a new or different warning is texted again)
  * backups: a dataset copy that does not match, a failed restore drill, no memory snapshot for 3 days, or no Time Machine backup for 4 days;
    each condition is texted once and again only after 24 hours if it is still true
Readings that are None (not measured this round, or the check itself failed) are ignored, never treated as bad news.
"""
from __future__ import annotations

SERVICE_CHECKS = 5
TOWER_HOURS = 6
BACKUP_REPEAT = 24 * 3600
WEATHER_KEEP = 3 * 86400
BAD_WEATHER = ("Extreme", "Severe")


def decide(obs: dict, state: dict, now: float) -> tuple[list[tuple[str, str]], dict]:
    """Returns ([(kind, text), ...], new_state). `state` is never changed in place."""
    st = {"down": dict(state.get("down", {})), "down_texted": list(state.get("down_texted", [])),
          "tower_since": state.get("tower_since"), "tower_texted": bool(state.get("tower_texted")),
          "weather_seen": dict(state.get("weather_seen", {})), "backup_texted": dict(state.get("backup_texted", {}))}
    out: list[tuple[str, str]] = []

    # --- Echo's services
    svc = obs.get("services")
    if isinstance(svc, dict):
        fresh = []
        for name, ok in svc.items():
            if ok:
                st["down"].pop(name, None)
                if name in st["down_texted"]:
                    st["down_texted"].remove(name)
                continue
            st["down"][name] = st["down"].get(name, 0) + 1
            if st["down"][name] >= SERVICE_CHECKS and name not in st["down_texted"]:
                fresh.append(name)
        for gone in [n for n in st["down"] if n not in svc]:
            st["down"].pop(gone)
        if fresh:
            st["down_texted"].extend(fresh)
            out.append(("echo_service_down", "Echo problem: " + ", ".join(sorted(fresh)) + (" has" if len(fresh) == 1 else " have")
                        + f" not been working for about {SERVICE_CHECKS} minutes. Echo may need a restart."))

    # --- the tower
    tower = obs.get("tower_online")
    if tower is True:
        st["tower_since"], st["tower_texted"] = None, False
    elif tower is False:
        st["tower_since"] = st["tower_since"] or now
        hours = (now - st["tower_since"]) / 3600
        if hours >= TOWER_HOURS and not st["tower_texted"]:
            st["tower_texted"] = True
            out.append(("tower_offline", f"Echo's tower has been offline for about {int(hours)} hours."))

    # --- severe weather
    warns = obs.get("weather")
    if isinstance(warns, list):
        new = []
        for w in warns:
            if w.get("severity") in BAD_WEATHER:
                key = f"{w.get('event', '')}|{str(w.get('headline', ''))[:80]}"
                if key not in st["weather_seen"]:
                    new.append(str(w.get("event", "Weather warning")))
                st["weather_seen"][key] = now
        st["weather_seen"] = {k: t for k, t in st["weather_seen"].items() if now - t < WEATHER_KEEP}
        if new:
            out.append(("weather_severe", "Weather warning for Riverside: " + "; ".join(sorted(set(new))) + ". Open Echo for details."))

    # --- backups
    b = obs.get("backups")
    if isinstance(b, dict):
        conds = {}
        if b.get("mismatched") not in (None, 0):
            conds["dataset"] = "the dataset backup copy doesn't match the originals"
        if b.get("drill_ok") is False:
            conds["drill"] = "the last backup restore test failed"
        if (b.get("memory_days") or 0) > 3:
            conds["memory"] = f"no memory snapshot for {int(b['memory_days'])} days"
        if (b.get("tm_days") or 0) > 4:
            conds["tm"] = f"no Time Machine backup for {int(b['tm_days'])} days"
        for k in list(st["backup_texted"]):
            if k not in conds:
                st["backup_texted"].pop(k)
        due = [k for k in conds if now - st["backup_texted"].get(k, -1e12) >= BACKUP_REPEAT]
        if due:
            for k in due:
                st["backup_texted"][k] = now
            out.append(("backup_trouble", "Backup trouble: " + "; ".join(conds[k] for k in due) + "."))
    return out, st
