"""Runs ONE plugin call in its own process (core/plugins.py starts it: python -I plugin_runner.py <plugin dir>).
Reads {"tool": ..., "args": {...}} from stdin, calls run(tool, args) from the plugin's plugin.py, prints {"result": "..."}.
Nothing from Echo's core is importable here (no sys.path entry for it), so a plugin can't reach into his memory."""
import importlib.util
import json
import sys


def main() -> None:
    d = sys.argv[1]
    req = json.loads(sys.stdin.read() or "{}")
    spec = importlib.util.spec_from_file_location("newtricks_plugin", f"{d}/plugin.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, d)
    spec.loader.exec_module(mod)
    args = req.get("args") or {}
    if req.get("secrets"):
        args["_secrets"] = req["secrets"]           # this plugin's own credentials, only if its manifest declared them
    if req.get("store") is not None:
        args["_store"] = req["store"]               # this plugin's own saved settings, only if its manifest declared "store:read"
    if req.get("memory") is not None:
        args["_memory"] = req["memory"]             # read-only snapshot of Echo's memory, only if the manifest declared "memory:read"
    if req.get("watch") is not None:
        args["_watch"] = req["watch"]               # read-only camera snapshot, only if the manifest declared "watch:read" (core/plugins.py WATCH_READERS)
    if req.get("church") is not None:
        args["_church"] = req["church"]             # read-only church website snapshot, only if the manifest declared "church:read" (core/plugins.py CHURCH_READERS)
    if req.get("evolve") is not None:
        args["_evolve"] = req["evolve"]             # read-only engine status, only if the manifest declared "evolve:read" (core/plugins.py EVOLVE_READERS)
    if req.get("accumulator") is not None:
        args["_accumulator"] = req["accumulator"]    # read-only onboarding snapshot (subjects, progress, interview in progress), only if the manifest declared "accumulator:read" (core/plugins.py ACCUMULATOR_READERS)
    if req.get("digest") is not None:
        args["_digest"] = req["digest"]              # read-only weather + night-report snapshot, only if the manifest declared "digest:read" (core/plugins.py DIGEST_READERS)
    out = mod.run(str(req.get("tool", "")), args)
    sys.stdout.write(json.dumps({"result": str(out)}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        sys.stdout.write(json.dumps({"error": type(e).__name__ + ": " + str(e)[:300]}))
