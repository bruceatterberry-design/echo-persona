---
name: share-details
description: Share the current Echo / Dream Bridge / Daydream project state from this Mac session with the tower PC's Claude session (echo-tower), ask for the tower's state back, and cross-check the bridging code on both sides for mismatches and errors. Use when the owner types /share-details or says "share details".
---

# /share-details — Mac side

1. Gather (short, facts only, no secrets/keys/memory contents/the loved one's words):
   - branches + last 5 commits: `git -C ~/Echo log --oneline -5 main`, `git -C ~/Echo-daydream log --oneline -5`,
     `git -C ~/Echo-dream log --oneline -3`
   - protocol: the rev line and message types from `~/Echo-daydream/docs/dream/BRIDGE_PROTOCOL.md`
   - live bridge: `curl -s 127.0.0.1:47803/status` (paired, link, tower_state, last_error)
   - what's in progress / next (from memory: Daydream steps, outstanding MAC_TO_TOWER notes), known problems
   - Mac-side bridge files and their message types/ports (dream_bridge/bridge/*.py, core/daydream.py)
2. `ListAgents` → `echo-tower`; `SendMessage` ONE message (under ~12k characters):
   `[echo-mac → tower] SHARE DETAILS` + the facts above + "Reply to echo-mac with the same for the tower: commits,
   protocol rev + message types you send/accept, ports, what you're building, known problems."
3. When the tower's reply arrives, **cross-check**: protocol rev, message types/fields one side sends that the other
   doesn't accept, ports, timing (wake/dream window, conversation pause), schema versions. List each mismatch with
   which side must change. Fix Mac-side ones on branch `daydream` (tests first); send tower-side ones back with `/tower`.
4. Show the owner: "In sync" or the mismatch list and what was fixed where.
