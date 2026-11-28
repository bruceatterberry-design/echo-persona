---
name: share-details
description: Share the tower PC's Dream Engine / bridge project state with the owner's Mac Claude session (echo-mac), get the Mac's state, and cross-check the bridging code on both sides for mismatches and errors. Use when the owner types /share-details, says "share details", or echo-mac sends "SHARE DETAILS".
---

# /share-details — tower side

1. Gather (facts only, no secrets/keys): last 5 commits, protocol rev + every message type the tower sends/accepts
   (fields), ports, dream schedule, what's in progress, known problems, test counts.
2. If echo-mac asked: reply to `echo-mac` with that. If the owner started it here: `ListAgents` → `echo-mac`, send
   `[echo-tower → mac] SHARE DETAILS` + the facts + "Reply with the same for the Mac".
3. With both sides' facts, cross-check (protocol rev, message types/fields, ports, timing, schema versions); list each
   mismatch and which side must change. Fix tower-side ones here (tests first); send Mac-side ones with `/mac`.
4. Show the owner: "In sync" or the mismatch list.
