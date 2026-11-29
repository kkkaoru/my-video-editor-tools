#!/usr/bin/env bash
# Put back what a restart takes away: the queue runner, the disk-relief watcher and the Colab
# hosts it sizes. Run by the LaunchAgent `scripts/tiktok-requests.sh install-agent` installs, at
# login and every 10 minutes; every step is idempotent, so a tick while everything runs changes
# nothing.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd -P)"
# launchd starts with a minimal PATH: tmux and uv live in Homebrew's bin, and without it every
# tick failed with "tmux: command not found" instead of restarting the runner (2026-11-26).
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
# The movie volume mounts after login. Launching now would fail steps on the boot disk and, after
# three identical failures, hold the recording until the code changes.
for _ in $(seq 1 60); do
  [[ -d "$repo/downloads" ]] && break
  sleep 10
done
exec bash "$repo/scripts/tiktok-requests.sh" ensure-runner
