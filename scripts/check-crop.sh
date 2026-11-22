#!/bin/bash
# The 9:16 crop (user, 2026-11-21): the bundle writes a landscape movie as its window, the written
# picture is that window's pixels, and the written file plays as a piece of a join with another
# movie's group. Exit 0 only when every measured line passes.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 2
movie=/Volumes/m.2-ssd/movie/x-posts/x-Tesla-2110913438293647789/2026-10-16_10-59-17_JST_x-Tesla-2110913438293647789.mp4
app=TranscriptViewer/dist/TranscriptViewer.app/Contents/MacOS/TranscriptViewer
folder=edits/work/verify-tasks/crop

if [ ! -f "$movie" ]; then
  echo "no landscape movie at $movie"
  exit 2
fi
if [ ! -x "$app" ]; then
  echo "no built app at $app"
  exit 2
fi

output=$("$app" --self-check-crop "$movie" "$PWD/$folder" 2>&1)
status=$?
echo "$output"
[ "$status" -eq 0 ] || exit 1
grep -q '^self-check-crop shape .* PASS' <<<"$output" || exit 1
grep -q '^self-check-crop pixels PASS' <<<"$output" || exit 1
grep -q '^self-check-crop join PASS' <<<"$output" || exit 1
