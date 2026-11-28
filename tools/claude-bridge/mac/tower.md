---
name: tower
description: Send a request from this Mac's Claude session to the owner's tower PC Claude session (echo-tower) for the Echo / Dream Engine project, and wait for its reply. Use when the owner types /tower <request> or asks to have something done on the tower PC.
---

# /tower — ask the tower PC's Claude to do something

1. Find the tower session: `ListAgents`, the row named `echo-tower` (labelled Remote Control). If it isn't listed or
   is `offline`, tell the owner: on the tower run `/rename echo-tower` and `/remote-control`, and here `/remote-control`.
   Stop there.
2. Send ONE message with `SendMessage` to `echo-tower`:
   - first line: `[echo-mac → tower request]` + a short title
   - the owner's request in his own words, then only the context the tower needs (file names, protocol rev, commit ids,
     error text). Never secrets, pairing keys, the loved one's words or memory contents.
   - end with: "Reply to echo-mac with what you did, the result, and anything the Mac side must change."
3. Tell the owner it's sent. When the reply arrives, summarise it; if it asks for Mac-side changes, do them here as usual
   (Mac rules: work on branch `daydream` in ~/Echo-daydream, never touch `main` or live Echo without the owner's OK).
