#!/bin/bash
# Writes a delivery's saved clip groups in the export panel's 順に再生 order inside the built
# TranscriptViewer.app itself, then measures the written audio: two music beds at once (the
# library BGM over footage whose own bed survived) fail the check. The bundle must be newer than
# the sources it was built from, or the check says nothing about this checkout.
# usage: scripts/check-app-export.sh MOVIE.mp4
set -uo pipefail

cd "$(dirname "$0")/.." || exit 2
movie=${1:-}
if [ -z "$movie" ] || [ ! -f "$movie" ]; then
  echo "app-export: usage: scripts/check-app-export.sh MOVIE.mp4" >&2
  exit 2
fi

bash scripts/check-app-fresh.sh || exit 1

app="TranscriptViewer/dist/TranscriptViewer.app"
# Repo-local scratch: this checkout allows no OS temporary directories.
work="edits/work/app-export"
mkdir -p "$work" || exit 2
stem=$(basename "${movie%.mp4}")
log="$work/$stem.log"
"$app/Contents/MacOS/TranscriptViewer" --self-check-export \
  "$(cd "$(dirname "$movie")" && pwd)/$(basename "$movie")" "$PWD/$work" >"$log" 2>&1
status=$?
cat "$log"
if [ "$status" -ne 0 ]; then
  echo "app-export: log kept at $log"
  exit "$status"
fi

# The piece's footage is a range of the movie it came from, and the library track is the one the
# app recorded beside the export; both are read back from the files, never assumed.
uv run --locked --no-dev python -m replay.export_bgm_check \
  "$work/$stem-join.mp4" "$(cd "$(dirname "$movie")" && pwd)/$(basename "$movie")" \
  --scratch "$work/audio"
check=$?
echo "app-export: log kept at $log"
exit "$check"
