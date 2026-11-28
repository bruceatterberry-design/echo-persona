---
name: mac
description: Send a request from the tower PC's Claude session to the owner's Mac Claude session (echo-mac) for the Echo project, so code that belongs on the Mac is written and run on the Mac. Use when the owner types /mac <request> or asks for something to be done on the Mac.
---

# /mac — ask the Mac's Claude to do something

1. Find the Mac session: `ListAgents`, the row named `echo-mac` (Remote Control). If it isn't listed or is `offline`,
   tell the owner: on the Mac run `/rename echo-mac` and `/remote-control`, and here `/remote-control`. Stop there.
2. Send ONE message with `SendMessage` to `echo-mac`:
   - first line: `[echo-tower → mac request]` + a short title
   - the owner's request in his own words, plus the context the Mac needs (tower file names, protocol rev, the tower's
     commit, exact error text). Never secrets or pairing keys.
   - end with: "Reply to echo-tower with what you did and anything the tower side must change."
3. Tell the owner it's sent. When the reply comes, summarise it and do any tower-side changes it asks for.
Anything that is Mac code (Echo, core/, dream_bridge/, the Mac half of the protocol) is done by the Mac, not here.
