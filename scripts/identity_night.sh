#!/bin/zsh
# Face recognition on the saved camera pictures, only 01:00-05:00 (11-24): running all day made Echo's first word take 30-40 s because the worker
# and the language model share the Mac's chip. The camera's live recognition for greetings (security sweep) does not need this worker.
cd /Users/owner/Echo || exit 1
/opt/homebrew/bin/uv run --no-project --python /Users/owner/Echo/.venv-watch/bin/python python /Users/owner/Echo/scripts/identity_worker.py --loop &
P=$!
sleep 14400
kill $P 2>/dev/null
