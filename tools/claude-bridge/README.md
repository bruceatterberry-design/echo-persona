> **SUPERSEDED 2026-11-04.** the owner chose the tower's `claude-bridge` tool (port 47805, encrypted, key by USB) with `/tower`, `/bridge-test`, `/share-details`. Code: `~/claude-bridge` (copied from the tower); settings: `~/.claude-bridge/config.json`. These Remote Control skills are kept for the record only and are no longer installed.

# Claude bridge: the owner's Mac session ⇄ tower session

Built on Claude Code's own **Remote Control + cross-session messaging** (no custom server, no open ports): each
session connects out to Anthropic; messages between the owner's own sessions travel as plain text through his account.
A message can't approve permissions or change settings; each machine's own permission rules still apply.

## One-time setup (the owner types these himself, in each Claude Code terminal)
| Mac session | Tower session |
|---|---|
| `/rename echo-mac` | `/rename echo-tower` |
| `/remote-control` → Enable | `/remote-control` → Enable |
Both signed in to the **same** claude.ai account (Pro). Tower needs Claude Code ≥ 2.1.234 (native Windows):
`claude --version`, update with `claude update`. Check the link from either side with `/list-agents`.
To connect automatically every time: `/config` → "Enable Remote Control for all sessions" = true.

## Commands (skills, in each machine's ~/.claude/skills)
| Command | Mac | Tower | What it does |
|---|---|---|---|
| `/tower <request>` | ✓ | | send a request to the tower session; it does it there and replies |
| `/mac <request>` | | ✓ | send a request to the Mac session; code for the Mac is written and run on the Mac |
| `/execute-daydream-test` | ✓ | ✓ | both machines run their tests together, swap results, one joint report |
| `/share-details` | ✓ | ✓ | each side sends its project state; both check the bridge code against each other |
Saying the words ("execute daydream test", "share details") works too.

Install: Mac `scripts/install_claude_bridge.sh`; tower: copy `tower/*` into `%USERPROFILE%\.claude\skills\`.
