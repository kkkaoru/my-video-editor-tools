#!/bin/bash
# The X posts' videos are listed by the viewer's own catalog with a transcript beside each: the
# files exist under the JST publication stamp, the folder is a configured library, and
# transcript-check reports no issue.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 2
root=/Volumes/m.2-ssd/movie/x-posts
# "<folder>:<stamp>_JST_<folder>" — the post's own time in JST, as the catalog reads it back.
posts=(
  "x-SawyerMerritt-2121715055901155519:2026-11-15_06-21-03_JST_x-SawyerMerritt-2121715055901155519"
  "x-Tesla-2110913438293647789:2026-10-16_10-59-17_JST_x-Tesla-2110913438293647789"
)

for post in "${posts[@]}"; do
  folder=${post%%:*}
  stem=${post#*:}
  for suffix in mp4 srt; do
    path="$root/$folder/$stem.$suffix"
    if [ ! -f "$path" ]; then
      echo "missing $path"
      exit 1
    fi
  done
done

if ! grep -q "\"$root\"" edits/viewer-default-libraries.json; then
  echo "$root is not in edits/viewer-default-libraries.json"
  exit 1
fi

output=$(cd TranscriptViewer && swift run -c debug transcript-check "$root" 2>&1)
for post in "${posts[@]}"; do
  folder=${post%%:*}
  stem=${post#*:}
  if ! grep -q "^OK $folder/$stem.mp4 cues=" <<<"$output"; then
    echo "not listed: $folder/$stem.mp4"
    echo "$output"
    exit 1
  fi
done
if ! grep -q "^LOADED ${#posts[@]} ISSUES 0" <<<"$output"; then
  echo "catalog issues"
  echo "$output"
  exit 1
fi
grep "^OK \|^LOADED " <<<"$output"
