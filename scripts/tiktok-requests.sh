#!/usr/bin/env bash
# Take the creator's newest TikTok videos to the recording queue, unattended.
# The listing and the download are this checkout's own authorized acquisition
# (scripts/replay-authorized.sh: `replay recordings` / `replay download-all`); the session and the
# creator stay in the private files, and nothing is typed in or passed as an argument.
# Usage: scripts/tiktok-requests.sh [--limit N] [--dry-run]
#        scripts/tiktok-requests.sh [--subtitles on|off] [--bgm on|off] [--silence-cut on|off]
#        scripts/tiktok-requests.sh status   where each recording is, with step counts
#        scripts/tiktok-requests.sh watch    wait for the next new events, print them and exit
#        scripts/tiktok-requests.sh pause    stop launching new work (running pipelines finish)
#        scripts/tiktok-requests.sh resume   launch again
#        scripts/tiktok-requests.sh debug    what an import would use, and what is running
#        scripts/tiktok-requests.sh install-agent  resume by itself after a restart (LaunchAgent)
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd -P)"
cd "$repo"
jobs=edits/work/tiktok-intake
queue=edits/work/recording-pipeline/requested-tiktok-queue.json
defaults=edits/work/recording-pipeline/DEFAULTS-v1.json
export PATH="$repo/.venv/bin:$PATH" PYTHONPATH=src
mkdir -p "$jobs"
watching=(.venv/bin/python -m replay.recording_watch --queue "$queue" --defaults "$defaults" --jobs "$jobs")
ensure_runner() {
  [[ -f "$queue" ]] || echo '{"version":1,"slots":1,"paused":false,"recordings":[]}' > "$queue"
  local runner="queue-runner"
  # Anchored: a tmux server's command line holds its first job's command too.
  if pgrep -f "^.venv/bin/python -m replay.recording_queue run --queue $queue" >/dev/null; then
    echo "runner already ticking"
  else
    [[ ! -e "$jobs/$runner.log" ]] || mv "$jobs/$runner.log" "$jobs/$runner-$(date +%Y%m%d%H%M%S).old"
    rm -rf "$jobs/$runner.status" "$jobs/$runner.launch"  # no runner holds them any more
    bash scripts/tmux-job.sh "$jobs" "$runner" \
      .venv/bin/python -m replay.recording_queue run --queue "$queue" --defaults "$defaults"
  fi
  # Its own tmux server: stopping the runner's server must not stop it.
  if ! pgrep -f "^.venv/bin/python -m replay.disk_relief --apply --watch" >/dev/null; then
    mkdir -p edits/work/disk-relief
    bash scripts/tmux-job.sh edits/work/disk-relief "watch-$(date +%Y%m%d%H%M%S)" \
      .venv/bin/python -m replay.disk_relief --apply --watch
  fi
  # Colab runtimes bill by the hour: keep as many as the work left justifies, and stop the rest.
  if [[ -x .venv/bin/python ]]; then
    .venv/bin/python -m replay.colab_remote scale --auto 2>&1 | tail -1 || true
  fi
}

case "${1:-}" in
  status) exec "${watching[@]}" --captures private/jobs --status ;;
  watch) exec "${watching[@]}" --until-event ;;
  pause) exec .venv/bin/python -m replay.recording_queue pause-all --queue "$queue" ;;
  resume)
    .venv/bin/python -m replay.recording_queue resume-all --queue "$queue"
    ensure_runner
    exit 0
    ;;
  ensure-runner)
    ensure_runner
    exit 0
    ;;
  install-agent)
    # A restart kills the runner, the watcher and the Colab hosts. Login restarts them, so no
    # one has to press resume afterwards.
    label=com.kkkaoru.replay-resume
    agent="$HOME/Library/LaunchAgents/$label.plist"
    mkdir -p "${agent%/*}" "$jobs"
    sed "s#__REPO__#$repo#g" scripts/replay-resume.plist.in > "$agent.tmp"
    mv "$agent.tmp" "$agent"
    launchctl bootout "gui/$UID/$label" 2>/dev/null || true
    launchctl bootstrap "gui/$UID" "$agent"
    echo "$label: installed at $agent (login and every 10 minutes)"
    exit 0
    ;;
  debug)
    # Presence and versions only: no credential, no signed URL.
    echo "checkout: $repo"
    echo "python: $(.venv/bin/python -V 2>&1)"
    echo "uv: $(command -v uv || echo missing)"
    for file in private/tiktok-sessionid.secret private/target-anchor-id; do
      if [[ -s "$file" && ! -L "$file" ]]; then
        echo "$file: present ($(stat -f '%Sp' "$file"))"
      else
        echo "$file: missing"
      fi
    done
    echo "queue: $([[ -f "$queue" ]] && echo present || echo missing)"
    if pgrep -f "^.venv/bin/python -m replay.recording_queue run --queue $queue" >/dev/null; then
      echo "runner: ticking"
    else
      echo "runner: not running"
    fi
    echo "== newest videos the checkout lacks (authorized listing)"
    exec .venv/bin/python -m replay.tiktok_intake --queue "$queue" --dry-run --limit 3
    ;;
esac
limit=1
dry=()
session=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --limit) limit="$2"; shift 2 ;;
    --dry-run) dry=(--dry-run); shift ;;
    # The session's choices, passed on to the intake that writes video-config.json.
    --subtitles|--bgm|--silence-cut) session+=("$1" "$2"); shift 2 ;;
    *) echo "usage: $0 [--limit N] [--dry-run] [--subtitles on|off] [--bgm on|off] [--silence-cut on|off]" >&2; exit 2 ;;
  esac
done
ensure_runner
# Its own tmux server: stopping the intake must not stop the queue runner.
bash scripts/tmux-job.sh "$jobs" "intake-$(date +%Y%m%d%H%M%S)" \
  .venv/bin/python -m replay.tiktok_intake --queue "$queue" --limit "$limit" "${dry[@]}" "${session[@]}"
echo "watch with: scripts/tiktok-requests.sh watch"
