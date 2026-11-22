#!/bin/bash
# Fails when dist/TranscriptViewer.app was built from older sources than the checkout holds: the
# app the checks (and the user) launch must be the code in Sources, the package manifest and the
# caption-render package it links, not a bundle left from an earlier build.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 2
app="TranscriptViewer/dist/TranscriptViewer.app"
binary="$app/Contents/MacOS/TranscriptViewer"

if [ ! -x "$binary" ]; then
  echo "app-fresh: FAIL no built app at $binary (run TranscriptViewer/build-app.sh)"
  exit 1
fi

built=$(stat -f %m "$binary")
newest=$(find TranscriptViewer/Sources TranscriptViewer/App TranscriptViewer/Package.swift \
  native/caption-render/Sources native/caption-render/Package.swift \
  -newer "$binary" -name '*.swift' -o -newer "$binary" -name 'Package.swift' 2>/dev/null | head -n 20)

if [ -n "$newest" ]; then
  echo "app-fresh: FAIL $binary is older than these sources:"
  printf '  %s\n' "${newest//$'\n'/$'\n'  }"
  echo "app-fresh: rebuild with TranscriptViewer/build-app.sh"
  exit 1
fi

echo "app-fresh: PASS $binary built $(date -r "$built" '+%Y-%m-%d %H:%M:%S') from the current sources"
