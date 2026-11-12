#!/bin/bash
# Run apply.py; stop it (all its processes) if free memory drops under FLOOR percent.
# An 11-12 run with 6 workers exhausted RAM and reset the login session.
FLOOR=30
here="$(cd "$(dirname "$0")" && pwd)"
env PYTHONPATH="src:$here" .venv/bin/python "$here/apply.py" "$@" &
job=$!
while kill -0 $job 2>/dev/null; do
  free=$(memory_pressure | awk -F': ' '/free percentage/ {print $2+0}')
  if [ "${free:-100}" -lt $FLOOR ]; then
    echo "memory guard: free ${free}% < ${FLOOR}%, stopping" >&2
    pkill -TERM -P $job; kill -TERM $job; sleep 5; pkill -KILL -P $job; kill -KILL $job 2>/dev/null
    exit 3
  fi
  sleep 5
done
wait $job
