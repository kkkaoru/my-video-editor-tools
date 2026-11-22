#!/usr/bin/env bash
# Ask this checkout's running TranscriptViewer to write an accessibility report of every visible
# window (JSON: elements, smallTargets, unlabeled) and a PNG of each on-screen one under
# edits/work/viewer-debug/<stamp>/, shoot any window it gave no PNG for (screencapture -l through
# a helper app holding Screen Recording) and print the folder. Nothing is clicked or
# focused. The app keeps the latest 10 captures.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd -P)/edits/work/viewer-debug"
app="$(cd "$(dirname "$0")/.." && pwd -P)/TranscriptViewer/dist/TranscriptViewer.app"
if ! pgrep -f "$app/Contents/MacOS/TranscriptViewer" >/dev/null; then
  echo "TranscriptViewer from $app is not running" >&2
  exit 1
fi
newest() {
  local path
  # only the timestamped capture folders: the helper app and its request files sit beside them
  path="$(find "$root" -mindepth 1 -maxdepth 1 -type d -name '20*' 2>/dev/null | sort | tail -n 1 || true)"
  echo "${path##*/}"
}
before="$(newest)"
osascript -l JavaScript >/dev/null <<'JS'
ObjC.import("Foundation");
$.NSDistributedNotificationCenter.defaultCenter.postNotificationNameObjectUserInfoDeliverImmediately(
  "works.kkkaoru.TranscriptViewer.debugCapture", $(), $(), true)
JS
for _ in $(seq 1 100); do
  latest="$(newest)"
  if [ -n "$latest" ] && [ "$latest" != "$before" ] && [ -f "$root/$latest/done.json" ]; then
    # The app writes each on-screen window's PNG itself; only a window it could not take is shot.
    missing="$(while IFS=$'\t' read -r number name; do
      [ -f "$root/$latest/$name.png" ] || printf '%s\t%s\n' "$number" "$root/$latest/$name.png"
    done <"$root/$latest/windows.tsv")"
    if [ -z "$missing" ]; then
      echo "$root/$latest"
      exit 0
    fi
    # The shot is taken by a small helper app, not by this shell: Screen Recording then belongs to
    # the helper (granted once in System Settings) instead of the terminal, which would have to be
    # restarted to pick the permission up.
    helper="$root/WindowCapture.app"
    if [ ! -d "$helper" ]; then
      # shellcheck disable=SC2016  # AppleScript literal: $number and $out belong to the shell script inside it
      osacompile -o "$helper" -e 'on run
  set here to POSIX path of ((path to me as text) & "::")
  do shell script "while IFS=$(printf \"\\t\") read -r number out; do /usr/sbin/screencapture -x -o -l \"$number\" \"$out\" || echo \"$number\" >> " & quoted form of (here & "capture-failed.txt") & "; done < " & quoted form of (here & "capture-request.tsv")
end run'
    fi
    rm -f "$root/capture-failed.txt"
    printf '%s\n' "$missing" >"$root/capture-request.tsv"
    open -W -g "$helper"
    while IFS=$'\t' read -r number _; do
      echo "screenshot of window $number failed (Screen Recording for WindowCapture.app?)" >&2
    done < <(cat "$root/capture-failed.txt" 2>/dev/null || true)
    echo "$root/$latest"
    exit 0
  fi
  sleep 0.1
done
echo "no capture within 10 s (is the app built with DebugCapture?)" >&2
exit 1
