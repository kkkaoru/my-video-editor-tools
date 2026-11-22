#!/bin/bash
# Plays a delivery's saved clip groups in the export panel's 順に再生 order inside the built
# TranscriptViewer.app itself and fails when the order stops at the first movie, a range never
# advances, or the bundle was built from older sources than the checkout holds.
# usage: scripts/check-app-join.sh MOVIE.mp4
set -uo pipefail

cd "$(dirname "$0")/.." || exit 2
movie=${1:-}
if [ -z "$movie" ] || [ ! -f "$movie" ]; then
  echo "app-join: usage: scripts/check-app-join.sh MOVIE.mp4" >&2
  exit 2
fi

# A bundle built from older sources is the first thing that makes a check meaningless.
bash scripts/check-app-fresh.sh || exit 1

app="TranscriptViewer/dist/TranscriptViewer.app"
# Repo-local scratch: this checkout allows no OS temporary directories.
logdir="edits/work/app-join"
mkdir -p "$logdir" || exit 2
log="$logdir/$(basename "$movie").log"
"$app/Contents/MacOS/TranscriptViewer" --self-check-join "$(cd "$(dirname "$movie")" && pwd)/$(basename "$movie")" \
  >"$log" 2>&1
status=$?
cat "$log"
echo "app-join: log kept at $log"
exit "$status"
