#!/bin/sh
# Install the Mac's Claude bridge commands (/tower, /execute-daydream-test, /share-details) into ~/.claude/skills.
# See tools/claude-bridge/README.md. Safe to run again (overwrites only these three).
set -e
SRC="$(cd "$(dirname "$0")/.." && pwd)/tools/claude-bridge/mac"
for f in "$SRC"/*.md; do
  n=$(basename "$f" .md)
  mkdir -p "$HOME/.claude/skills/$n"
  cp "$f" "$HOME/.claude/skills/$n/SKILL.md"
  echo "installed /$n"
done
