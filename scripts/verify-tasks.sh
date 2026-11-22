#!/bin/bash
# Checks every request this session made about TranscriptViewer, one line each, and exits 0 only
# when all of them pass. The bundle itself is driven for the playback, export and layout checks
# (`--self-check-join`, `--self-check-export`, `--self-check-layout`), so a fix that only exists in
# the sources is reported instead of assumed.
# usage: scripts/verify-tasks.sh [MOVIE.mp4] [--full]
#   MOVIE defaults to the delivery the requests name; --full also runs make swift-check.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 2
movie="/Volumes/m.2-ssd/movie/edited-deliveries/youtube-t__ULrIUydE/revisions/multi-cb69e051d8d5/delivery/2026-10-19_18-30-18_JST_youtube-t__ULrIUydE-review.mp4"
# A landscape post: the 9:16 crop is offered for it and not for a portrait delivery.
landscape="/Volumes/m.2-ssd/movie/x-posts/x-Tesla-2110913438293647789/2026-10-16_10-59-17_JST_x-Tesla-2110913438293647789.mp4"
full=0
for argument in "$@"; do
  case "$argument" in
    --full) full=1 ;;
    *) movie="$argument" ;;
  esac
done
if [ ! -f "$movie" ]; then
  echo "verify-tasks: no movie at $movie" >&2
  exit 2
fi

work="edits/work/verify-tasks"
work_abs="$PWD/$work"
mkdir -p "$work" || exit 2
results="$work/results.txt"
: >"$results"

# `check NAME COMMAND...`: the command's own output is kept in the work folder, the summary line
# names the request it answers.
check() {
  local name=$1
  shift
  local log
  log="$work/$(printf '%s' "$name" | tr ' /' '__').log"
  if "$@" >"$log" 2>&1; then
    printf 'PASS  %s\n' "$name" | tee -a "$results"
  else
    printf 'FAIL  %s  (log: %s)\n' "$name" "$log" | tee -a "$results"
  fi
}

# The app the checks (and the user) launch must be built from the sources in this checkout.
check "build: dist app is newer than the sources" bash scripts/check-app-fresh.sh

# The export bar stays inside the window at every height (user, 2026-11-21).
check "layout: export bar inside the window at any height" \
  bash -c "TranscriptViewer/dist/TranscriptViewer.app/Contents/MacOS/TranscriptViewer \
    --self-check-layout '$movie'"

# Right-click 再生: every piece and range plays, the sidebar selection and the clip group panel
# stay on the delivery, and its BGM carries on without changing or moving back.
check "playback: join order, selection, clip group and BGM" \
  bash -c "TranscriptViewer/dist/TranscriptViewer.app/Contents/MacOS/TranscriptViewer \
    --self-check-join '$movie'"

# Another movie's clip area carries the delivery's BGM on instead of moving it (user, 2026-11-21).
check "playback: another movie's clip area keeps the BGM on its own clock" \
  bash -c "cd TranscriptViewer && swift test --filter 'JoinBGMTests'"

# 書き出し: the written audio holds one music bed, not the library track over the footage's own.
check "export: one BGM bed in the written movie" bash scripts/check-app-export.sh "$movie"

# The other movies' groups keep their own caption style and range settings in the export.
check "export: another group's caption style and range settings" \
  bash -c "cd TranscriptViewer && swift test --filter \
    'ExportCaptionLookTests|GoalRequirementsTests|ExportTests'"

# The video list's right-click menu carries Delete (user, 2026-11-21).
check "list: Delete in the video list's menu" \
  bash -c "grep -q 'Button(\"Delete\", systemImage: \"trash\", role: .destructive)' \
    TranscriptViewer/Sources/TranscriptViewer/TranscriptRootView.swift"

# The three X posts are in the viewer's list, each with the transcript beside its movie.
check "list: X posts listed with a transcript" bash scripts/check-x-posts.sh

# クロップ: a landscape movie is written as its window, its frames are that window's pixels,
# and the written file joins with another movie's group (user, 2026-11-21).
check "crop: a landscape movie written as its 9:16 window" bash scripts/check-crop.sh

# The window's shape, bounds and sidecar.
check "crop: window geometry and its sidecar" \
  bash -c "cd TranscriptViewer && swift test --filter 'CropWindowTests'"

# Playback shows the window alone, enlarged and centred, and the drag overlay takes the mouse
# inside it only (user, 2026-11-21).
check "crop: playback shows the window alone" \
  bash -c "TranscriptViewer/dist/TranscriptViewer.app/Contents/MacOS/TranscriptViewer \
    --self-check-crop-playback 2>&1 | tee $work/crop-playback.log | grep -q 'self-check-crop-playback PASS'"

# The geometry behind it, and the views it drives.
check "crop: the zoom, the overlay and the drag" \
  bash -c "cd TranscriptViewer && swift test --filter 'CropZoomTests'"

# The crop controls are on the 書き出し tab for a landscape movie, named クロップ, and the editor
# bar opens over the player (user, 2026-11-21).
check "crop: the クロップ controls and the editor bar" \
  bash -c "cd TranscriptViewer && TV_UI_PROBE='$landscape' \
    swift test --filter 'UIPresenceDriverTests' 2>&1 \
    | tee $work_abs/crop-ui.log \
    | grep -q 'クロップ: true' && grep -q 'クロップ範囲…: true' $work_abs/crop-ui.log \
    && grep -q 'editor クロップ幅: true' $work_abs/crop-ui.log \
    && grep -q 'editor 完了: true' $work_abs/crop-ui.log"

# The audio verifier the export check uses, and its own tests and types.
check "verifier: export_bgm_check tests, lint and types" \
  bash -c "uv run --locked --no-dev pytest -q tests/test_export_bgm_check.py \
    && uv run --locked --no-dev ruff check src/replay/export_bgm_check.py tests/test_export_bgm_check.py \
    && uv run --locked --no-dev mypy --strict src/replay/export_bgm_check.py"

# --- The YouTube intake and its pipeline (requests of 2026-11-21) ------------------------------

# 配信URL・話者数・元動画の画角・画面の表示: the flags become the recording's video-config.json,
# an automatic aspect reads the measured frame, and a wide source needs the display choice.
check "intake: URL, speakers, aspect and display reach the config" \
  bash -c "uv run --locked --no-dev pytest -q tests/test_youtube_intake.py tests/test_video_config.py"

# 字幕除去・無音カット・発話音声補正 are mandatory choices, and 字幕除去無し passes the delivery
# gate only while the configuration still says so.
check "intake: the three mandatory edits and the caption-removal gate" \
  bash -c "uv run --locked --no-dev pytest -q tests/test_caption_absence.py \
    tests/test_edit_completion.py"

# BGM分離 is scheduled for every recording, before the ASR that transcribes its voice.
check "pipeline: BGM separation always, and ASR after it" \
  bash -c "uv run --locked --no-dev pytest -q tests/test_recording_pipeline.py \
    tests/test_recording_steps.py"

# cancel, pause, resume and retry on every queued job, and a stalled job resumes by itself.
check "jobs: cancel, pause, resume, retry and resume after a stall" \
  bash -c "uv run --locked --no-dev pytest -q tests/test_recording_queue.py \
    tests/test_recording_watch.py"

# 分離BGMの再生チェックボックスと、書き出しに含めるオンオフ.
check "playback/export: the separated BGM, played and written at the user's choice" \
  bash -c "cd TranscriptViewer && swift test --filter 'BGMMixTests|BGMLibraryTests' \
    && grep -q 'Toggle(\"BGMをループで入れる\", isOn: \$model.includesBGM)' \
      Sources/TranscriptViewer/ExportPanel.swift \
    && grep -q '分離BGM' Sources/TranscriptViewer/VideoBGMControls.swift \
    && grep -q 'setting.selection == .libraryDefault' \
      Sources/TranscriptViewer/VideoBGMModel.swift"

# 他のBGMが選べない: a delivery with a bed beside it still takes a chosen library track, and
# turning the checkbox on returns to the bed (user, 2026-11-21).
check "playback/export: a chosen library BGM wins over the separated bed" \
  bash -c "cd TranscriptViewer && swift test --filter 'VideoBGMTests' \
    && grep -q 'guard setting.separatedBed, setting.selection == .libraryDefault' \
      Sources/TranscriptViewer/VideoBGMModel.swift \
    && grep -q 'if on { model.select(.libraryDefault) }' \
      Sources/TranscriptViewer/VideoBGMControls.swift"

# The intake window's own choices, and the flags they build.
check "intake: the window's choices and the script flags" \
  bash -c "cd TranscriptViewer && swift test --filter 'VideoIntakeTests'"

# 読み込み: a live URL, the speaker count (default 1), the source's frame and the three edits reach
# the recording's video-config.json; a portrait source refuses the display choice (user, 2026-11-21).
check "intake: URL, speakers, frame, display and the three edits" \
  bash -c "uv run --locked --no-dev pytest -q tests/test_youtube_intake.py tests/test_video_config.py"

# The window asks for the three edits and will not start on an assumption; the display menu is off
# for a portrait source (user, 2026-11-21).
check "intake: the window's mandatory choices" \
  bash -c "cd TranscriptViewer && swift test --filter 'VideoIntakeTests|GoalRequirementsTests'"

# 字幕除去無し: the recording composes its source captions unchanged, and the gate accepts that
# choice only while the configuration still makes it (user, 2026-11-21).
check "pipeline: a recording told to keep its captions" \
  bash -c "uv run --locked --no-dev pytest -q tests/test_caption_absence.py tests/test_edit_completion.py"

# BGM分離: the voice stem and the music bed beside it, whatever the other edits do.
check "pipeline: the separated music bed is written beside the voice" \
  bash -c "uv run --locked --no-dev pytest -q tests/test_recording_steps.py -k 'separation or speaker'"

# 分離BGM: the bed cut to the delivery is written beside it, and the Viewer plays and exports it
# from one checkbox.
check "bgm: the separated bed beside the delivery, played and exported" \
  bash -c "uv run --locked --no-dev pytest -q tests/test_recording_caption_steps.py -k 'bed or caption_plan_step' && cd TranscriptViewer && swift test --filter 'BGMMixTests'"

# 複数話者の色分け: speakers.count 2 or more diarizes the separated voice on the source clock and
# takes a version-2 plan with per-speaker colours; 1 keeps the single-speaker plan (2026-11-21).
check "pipeline: several speakers recolour the caption plan" \
  bash -c "uv run --locked --no-dev pytest -q tests/test_speaker_caption_plan.py \
    tests/test_recording_caption_steps.py -k 'speaker or recolour or diariz' \
    && grep -q 'def speaker_plan' src/replay/recording_caption_steps.py \
    && grep -q 'speaker_plan(pipeline, run, plan)' src/replay/recording_caption_steps.py"

# cancel, pause, resume, retry and a stopped job's own recovery.
check "jobs: pause, resume, retry and a stalled queue" \
  bash -c "uv run --locked --no-dev pytest -q tests/test_recording_queue.py"

if [ "$full" = 1 ]; then
  check "gate: make swift-check" make swift-check
fi

echo
cat "$results"
failures=$(grep -c '^FAIL' "$results")
echo "verify-tasks: $(( $(wc -l <"$results") - failures )) passed, $failures failed"
[ "$failures" -eq 0 ]
