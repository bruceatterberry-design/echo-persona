---
name: execute-daydream-test
description: Run the tower PC's side of the joint Echo Daydream / Dream Engine test together with the owner's Mac session (echo-mac), and exchange results. Use when the owner types /execute-daydream-test, says "execute daydream test", or echo-mac sends "EXECUTE DAYDREAM TEST".
---

# /execute-daydream-test — tower side

1. If the owner started it here (not a message from echo-mac): `ListAgents` → `echo-mac`, `SendMessage`
   `[echo-tower → mac] EXECUTE DAYDREAM TEST <run id = yyyymmdd-hhmm>` — "Run your side and reply with the result block."
   The Mac then leads the joint report.
2. Tower tests in the Dream Engine repo: the full test suite (note pass/fail), the bridge/protocol tests, a live check
   that the Mac bridge is linked (heartbeat OK, last message time), the dream model loaded + tokens/s, VRAM in use.
   Don't start dreaming or training for this.
3. Reply to `echo-mac` with ONE message in this exact block (fill every line):
```
SIDE: tower   RUN: <id>   COMMIT: <sha>   PROTOCOL: rev <x>
SUITE: <passed>/<total>  failures: <names or none>
BRIDGE: tests <p>/<t>   link ok=<bool> state=<state> last_error=<text|none>
DAYDREAM SET: <tower part result | not built>
NOTES: <model, tok/s, VRAM; one line>
```
4. Show the owner the same block here.
