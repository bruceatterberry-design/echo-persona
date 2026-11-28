---
name: execute-daydream-test
description: Run the Echo Daydream / Dream Bridge tests on this Mac AND have the tower PC's Claude session run its side at the same time, then write one joint report. Use when the owner types /execute-daydream-test or says "execute daydream test".
---

# /execute-daydream-test — Mac side (leads the joint run)

Never during a conversation with the loved one: first check `sqlite3 -readonly ~/Echo/data/memory.sqlite "select max(ts) from turns"`;
if the last turn is under 10 minutes old, ask the owner before running anything that uses Echo's model.

1. **Tell the tower to start** (so both run together): `ListAgents` → `echo-tower`; `SendMessage`:
   `[echo-mac → tower] EXECUTE DAYDREAM TEST <run id = yyyymmdd-hhmm>` — "Run your /execute-daydream-test tower side
   now and reply to echo-mac with the result block." If the tower isn't reachable, say so and run the Mac side alone.
2. **Mac tests** (in ~/Echo-daydream):
   - `~/Echo/.venv/bin/python -m pytest tests -q -p no:warnings` (whole Echo suite; note pass/fail counts)
   - `cd dream_bridge && ~/Echo-dream/dream_bridge/.venv/bin/python -m pytest -q -p no:warnings`
   - live link: `curl -s 127.0.0.1:47803/status` → paired, link.ok, tower_state, last_error
   - if `scripts/daydream_set.py` exists: run it as its docstring says (it writes its own score card)
3. **Wait for the tower's reply** (it arrives as a message from echo-tower). If none in ~15 minutes, report without it.
4. **Joint report**: write `docs/bench/daydream/joint-<run id>.md` with a table (Mac | Tower): suite pass/fail, bridge
   tests, link check from each side, protocol rev each side reports, model + timings, failures (exact text). Then a
   short "mismatches" list (anything one side expects that the other doesn't do). Show the owner the table; commit the
   report on branch `daydream` only if the owner says so.

Result block format (both sides use it):
```
SIDE: mac|tower   RUN: <id>   COMMIT: <sha>   PROTOCOL: rev <x>
SUITE: <passed>/<total>  failures: <names or none>
BRIDGE: tests <p>/<t>   link ok=<bool> state=<state> last_error=<text|none>
DAYDREAM SET: <score card one-liner | not built>
NOTES: <one line>
```
