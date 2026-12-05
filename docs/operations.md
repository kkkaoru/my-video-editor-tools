# Operations and troubleshooting

See [README.md](../README.md) for setup and CLI examples, and [SECURITY.md](../SECURITY.md) for credential handling. Examples use placeholders, not real accounts or credentials. Resolve paths from the current checkout, not a previous temporary working directory.

## Normal workflow

1. Load a valid authorized session privately into `TIKTOK_SESSIONID` as described in the README. The CLI does not automatically read a `.env` file or a saved token file for ordinary API commands.
2. Select a creator with `--user`, `--anchor-id`, `TIKTOK_TARGET_USER`, or `TIKTOK_TARGET_ANCHOR_ID`. A display name is not a verified username. An explicit CLI selector takes precedence; two environment selectors at once are rejected.
3. Run `recordings` first. It resolves replay metadata but does not download video. Treat its output as private: it includes titles and identifiers even though it omits signed media URLs.
4. Use `download-all downloads` only when actual acquisition is intended. Keep the output directory and the store's parent consistent between runs.
5. Preserve completed media and job records together. Availability and completion are different: a local completed recording can remain valid after its remote URL expires.

`--store` is a global option and belongs before the subcommand. Its parent selects the job directory and the output of inline `--refresh-session`. Changing it unintentionally can make existing completions appear absent. A standalone `refresh-session` instead uses its `--output` option or the documented default.

For a repeat run of a previously verified creator, keep the numeric ID in `private/target-anchor-id` and the active session in `private/tiktok-sessionid.secret`; both are ignored by Git and must be private regular files (0600) beneath a private directory (0700). Provision the ID **only after independently verifying it**; an interactive shell prompt avoids placing its value in shell history and `noclobber` refuses to replace an existing selection:

```sh
read -rs -p 'Verified numeric creator ID: ' target; printf '\n'
(umask 077; set -C; printf '%s\n' "$target" > private/target-anchor-id)
unset target
```

Use `bash scripts/replay-authorized.sh recordings` before `bash scripts/replay-authorized.sh download-all --workers 6 --max-gib 12`. This script refuses alternate creator/store/host flags and never places either private value in command arguments or normal output. It does not discover or authorize a new creator, read `.env`, log in, refresh automatically, or erase failed/completed jobs. `--refresh-session` is an explicit option if a still-valid session needs reissuance; refresh is not a guarantee of longer validity. If either file is absent, supply a verified selector or safely provision the credential; do not derive an identity from a completed replay ID.

## Selecting one observed replay

`recordings` includes `start_time`, the validated API broadcast-start Unix seconds
(or `null` when unavailable), without exposing creator IDs or media URLs. Convert
that value to JST to select a broadcast date; do not use notice times or ID order.
Then `bash scripts/replay-authorized.sh download-all --replay-id REPLAY_ID` limits
acquisition to that observed replay. The full notice pagination must still finish,
and an ID absent from the authorized creator's notices is rejected before media
resolution or output creation. Stable-ID locks, completion checks, filename rules,
media host scope and byte limits are unchanged. Omitting the option retains the
normal all-observed-recordings behavior.

`download-all` retries the catalog and each recording by itself, up to `DOWNLOAD_RETRIES` (3) more
times and `RETRY_WAIT_SECONDS` (30) apart, after a network failure or a media host's refusal. Each
retry starts that recording over from a freshly resolved URL; partial segments are not kept. Its
log names only the failure's class. Anything the API answered, a rejected session above all, stops
at once.

## Filename convention

Normal `download-all` acquisitions use `YYYY-MM-DD_HH-mm-ss_JST_replay-ID.mp4`, for example `2024-01-01_09-00-00_JST_replay-123.mp4`. The prefix uses the replay API's `start_time` Unix seconds, converted to fixed Japan Standard Time (UTC+09:00), independent of the machine timezone. It is not the notification arrival time, filesystem date, or the API's separate `create_time` field. The stable replay ID avoids collisions for broadcasts starting within the same second.

An unknown or invalid start time blocks a new automatic download; no filename is guessed from a room ID. Already-completed or busy IDs are checked before API resolution, so historical filenames remain deduplicated even if remote metadata later disappears. The low-level `download` command continues to respect its explicit output argument, since an observed media URL alone does not establish a broadcast start time.

## Rename completed recordings

There is no automatic rename-on-startup or rename CLI command. Renaming is an explicitly authorized maintenance operation, not a reason to download again.

1. Match each stable ID to verified API start-time metadata and its existing completed job. Use `replay.recordings.recording_filename` to produce exactly the same name as future acquisitions.
2. Prepare the whole rename plan before changing files. Check that all originals are regular, complete files and all target names are absent, including dangling symlinks. Keep a private old/new path mapping and verification evidence.
3. Use `replay.jobs.rename_completed` under its per-ID lock, keeping each file in its original directory. It creates a non-overwriting hard link to the same inode, atomically updates the completed job, then removes the old name. This is a same-file rename, not a copy, download, or re-encode.
4. Check file identity, size, modification time and content, then verify `already_complete` and the deduplication path. Do not rename unrelated diagnostic clips as though they were full recordings.

A failed/interrupted operation may leave two names pointing to the same data; the job still points to an existing file. Inspect the private plan and current job before removing an alias or retrying. Never remove a record or overwrite a different destination to suppress the conflict. A successful repeat for the already-recorded name is a no-op.

## Completed recordings outside the download directory

If a completion record points outside `downloads/` (for example an encrypted scratch
volume), do not redownload it: the record is complete, so `download-all` skips it by
design. Mount the volume, then copy it into the download store and update its job:

```sh
uv run replay relocate-completed REPLAY_ID downloads
```

The copy is SHA-256 verified, published without overwriting an existing name, and
keeps the previous file. A 20 GiB reserve must remain on the destination.

## Required edit stages

Every edited replay has a per-recording `edits/replay-<id>/edit-config.json` written
from its completed job (`python -m replay.edit_completion init edits/replay-<id>
--engine ENGINE_DIR --executor-scope SCOPE_DIR`). It names the source, edit engine and
Executor scope and always enables all five stages: music removal, non-speech cuts,
masking of the source's burned-in captions, transcription, and burned dynamic captions.
Disabling a stage or adding footage-specific settings is rejected.

`python -m replay.edit_completion check edits/replay-<id>` exits 0 only when one dated
delivery passes every stage. It reads the verified music-removal report, the render's
cut plan, mask plan and frame audit, the caption plan and full-decode record. A render
with zero masks passes only when coarse OCR found no repeatable caption band; an OCR
failure is a stop, never "no captions". Native AVFoundation tools also reject media
whose resolved path lacks a `.mp4`/`.mov`/`.m4v` suffix, so offloaded proxies must keep
their extension.

An older delivery that misses a stage is recorded under `evidence/superseded/` by
`python -m replay.edit_completion supersede` (identity-bound, nothing deleted), which
allows the complete revision to take the dated delivery name.

## Offload generated videos to explicitly configured storage

For a recording with an existing edit config, `python -m replay.edit_completion
bind-storage EDIT_ROOT EXTERNAL_RECORDING_DIRECTORY` declares one existing, real,
absolute directory named after that recording. The previous config bytes remain
as a hash-named backup. This command does not move files or certify any delivery.

After an explicitly authorized, hash-verified copy, a local video symlink may point
to the **same relative path** below that declared storage root. Keep its suffix,
local sidecars, evidence and completion records. Dated-delivery discovery prefers
the local identity and counts the external mirror only once; unrelated links,
linked external targets and external paths with linked parents are not accepted.
All content hashes and required-stage checks still apply. A missing SSD does not
make an absent video complete or authorize replacement downloads.

Before migration, acquire the relevant recording lock, exclude active readers and
writers, check the mounted destination and free-space reserve, refuse existing
targets, preserve the source until independent copy/hash and post-link validation
succeed, and retain a recovery manifest. Do not offload working directories or
all evidence via directory symlinks. Cross-volume hardlinks are not supported.
This compatibility support is not an automatic relocation or background cleanup.

## R2-only deliveries of idle recordings

`python -m replay.delivery_offload RECORDING --role delivery --path MOVIE --key
media/NAME [--link final/candidate.mp4] [--evidence pipeline-evidence.json]
[--dry-run]` reads the R2 object back in full through a temporary authenticated
Worker, compares its size and SHA-256 with the local file, appends the result to
`edits/<recording>/offload.json` atomically, and only then deletes the file and the
hardlinks it names (a file with an unnamed hardlink is refused). The web-viewer sync checks every
part's MD5 against the ETag R2 returns and records each upload's streamed SHA-256,
size and multipart ETag in `sync-state.json` `uploads`; once the upload Worker
reports ETags on `/head`, an offload whose size, ETag and SHA-256 match that record
skips the read-back (files uploaded earlier are still read back in full). `python -m
replay.r2_fetch RECORDING --role delivery` checks the disk floor, downloads into a
hidden partial file in the target folder, verifies the SHA-256, restores mode and
mtime, links it into place without overwriting and restores the recorded links.

An original offloaded this way stays complete for acquisition: `recordings` lists it as completed
and `download-all` skips it, only while its entry names the job's path and size. Any other missing
completed file still stops them with `Completed replay file is missing or changed`.

`edit_completion check` reports such a delivery as `offloaded (R2, sha256 verified
at …)` with state `offloaded` and a `fetch required` stage: it is never a pass, and
stages that need the bytes fetch first. The pipeline's `finish`, `excitement` and
completion-gate steps fetch an offloaded movie back; `upload` compares the sync state with the
recorded size and mtime instead (intermediate retirement keeps waiting while the
movie is absent). The web-viewer catalog rebuilds an
offloaded delivery's data (transcript, summary, excitement) and lists its movie
without a local path, so the sync publishes data changes but never drops or
re-uploads the movie.

## Keeping disk and SSD use bounded

Free space is a shared resource. The floor is the larger of 30 GiB and 5% of the volume,
checked on the startup volume and on any offload volume.

- **Measure physical use, not file length.** `python -m replay.disk_budget report ROOT`
  lists allocated bytes by directory and extension. Each inode counts once, symlinks are
  not followed, `private/`, `downloads/` and `.git` are skipped, and sparse test files cost
  nothing, so a logical total can be many times the real one.
- **New large work is refused below the floor.** `scripts/tmux-job.sh` runs
  `python -m replay.disk_budget preflight --path WORK` before it reserves a launch and exits
  with code 4 when the floor is not met. `replay.delivery_pipeline` repeats the check at
  every step boundary. Pass `--need-gib N` to `preflight` when a job's peak extra
  allocation is known.
- **Retire only what an owner approved.** Nothing is deleted by filename pattern. The owner
  of a recording records one row per file (`path`, `kind`, `dev`, `inode`, `nlink`, `bytes`,
  `mtimeNs`, `ctimeNs`, `classification`, and `linkTarget` for symlinks) in a disposition
  file. Run
  `python -m replay.leaf_retirement FILE --sha256 HASH --root ROOT/ --log LOG` for a dry
  run, then again with `--apply`. Only `eligible` rows are considered; each is rechecked for
  canonical parent, identity, symlink target and open handles immediately before `unlink`,
  and any mismatch holds just that row. Directories are never removed and symlink targets
  are never followed.
- **Retire a finished delivery's render intermediates automatically.** `replay.delivery_run`
  runs `python -m replay.delivery_retention CONFIG --fcpxml TIMELINE --apply` after the render
  pipeline, timeline and summary succeed. It requires the dated delivery, transcript, a passed
  media verification (frame count, full decode, audio packets), no `assess_delivery` failure and
  the registered Viewer link. Targets come only from producer declarations (Compressor job and
  workflow `outputs`, native `render.response.json`) and cover both the startup disk (`work`) and
  the SSD (`storage`): alpha movies, native parts, `joined-video.mp4`, `av-master.mov`,
  `selected.wav` and the Compressor output. Media an FCPXML references, JSON, receipts, models, the
  delivery, its transcript and Viewer links are kept. Rows go through `leaf_retirement`; run
  `delivery_retention CONFIG` without `--apply` for a dry run. A `work/retention/retention-receipt.json`
  marks completion, and `delivery_run` and `pipeline_supervisor` then refuse to rerender, because a
  rerun would regenerate the removed media. This does not cover native-revision `part-*-master.mov`
  files, which still follow the `compressed_part_*` route below. Retirement also writes
  `work/retention/restore-recipe.json` and moves (never deletes) the checkpoint directories and
  JSON outputs of every producer plan that touched a retired file into `work/retention/archive/`.
  `delivery_retention CONFIG --restore` sets the retention receipt aside; `delivery_pipeline` then
  rebuilds the media from the original. Rebuilt movies are accepted by media verification, not by digest.
- **Applied retention offloads to R2 first.** Before anything is unlinked, `--apply` deploys the
  temporary token-gated Worker (`web-viewer/src/upload-worker.js`, through `replay.r2_worker`,
  deleted afterwards) and uploads every eligible row to the private `replay-intermediates`
  bucket as `intermediates/<recording>/<sha256>`, with the SHA-256 as object metadata and each
  multipart part checked against its MD5 ETag. The recording's manifest
  `edits/<recording>/evidence/intermediate-offload.json` records `root`, `relative`, size,
  mode, mtime, key and state (`pending`, `uploaded`, `retired`, `restored`); it never names an
  absolute media path. A failed upload stops retention before any unlink, and reruns reuse
  matching objects. The bucket's lifecycle rule deletes `intermediates/` objects 90 days after
  upload (`expiresAt`) and aborts unfinished multipart uploads after one day.
  `python -m replay.intermediate_offload status edits/<recording>` counts entries;
  `python -m replay.intermediate_offload restore edits/<recording> [--relative PATH]` downloads
  next to the target, verifies SHA-256, restores mode and mtime and links the file into place
  without overwriting. After expiry use `delivery_retention CONFIG --restore` to rebuild.
- **Quiet scratch under `edits/work` offloads the same way.** `python -m replay.work_offload`
  is a dry run; `--apply` uploads, then retires, every single-link regular file with at least
  1 MiB allocated (not mostly sparse) whose mtime and ctime are older than `--quiet-days`
  (default 7). Each `edits/work/<name>` is one unit with its own
  `<name>/evidence/intermediate-offload.json` under recording id `<name>`, so `status` and
  `restore edits/work/<name>` above apply. `.git`, offload manifests, locks, partial
  downloads, `r2-worker/` and the `work-offload/` log directory are never candidates. Open
  files are uploaded but held; a failing unit keeps every file and the sweep continues.
  Smaller non-empty files go through `python -m replay.work_pack sweep [--apply]`, which packs
  each unit's quiet small files into zstd (level 10) `.tar.zst` packs under
  `edits/work/work-offload/packs/<unit>/`: one group per first-level subdirectory, split at
  256 MiB uncompressed, so later edits and restores touch only their group. Packs are
  offloaded the same way, then the listed members and the local pack are retired; a rerun
  finishes an interrupted pack. The unit's `evidence/small-files-offload.json` lists each
  pack's members with SHA-256, size, mode and mtime;
  `python -m replay.work_pack restore edits/work/<unit> [--relative PATH]` links back every
  missing member (or only PATH, downloading only its pack) and never overwrites a file.
- **Prefer a verified replacement to a hold.** Large ProRes parts and whole masters are
  retired once a verified compact HEVC part set (`compressed_part_*`) and the dated delivery
  exist; keep clean sources, settings, clocks, receipts and failure evidence.
- **Report both numbers.** Logical bytes removed and the measured `df` increase can differ
  (hardlinks, APFS clones, concurrent jobs); state which is which.

## One-command recording pipeline

`python -m replay.recording_pipeline start <replay-id> --defaults edits/work/recording-pipeline/DEFAULTS-v1.json`
runs every stage of one recording detached (`scripts/tmux-job.sh`) and in parallel where the
graph allows: clocks, GPU separation, source-caption cleanup (STTN refill), ASR, YOLO tracking,
cut plan, paging, placement, Motion caption parts, Compressor alpha render, composition, finish
and `publish`. Each step writes a receipt bound to its inputs; a rerun skips finished steps and
resumes interrupted ones. A source whose first video frame is presented after zero is set up
on a `source_lead_in` copy (`<deliveryRoot>/source-lead-in/<recording>/`, same file name, with
`lead-in.json`): the video is encoded once at 10 Mbit/s with first-picture lead-in frames, every
source frame keeps its PTS and the audio is copied; the edit config is rebound to the copy and its
previous bytes kept as `edit-config.<sha>.json`. A single caption word too wide for one line is
split near its middle (a morpheme end first, then any grapheme) before it is scaled. A source whose cleanup profile finds no caption band (the bootstrap
refuses a blanket mask) gets a 240-frame profile survey under `caption-absence-v1/` instead; only
the verifier's own no-band refusal passes it, the source is composed unchanged, and the gate
re-runs that verification from the stored OCR (the source file may have left the disk by then). A
survey that does find a band sends the source to the cleanup on the survey's request, and a stage
prepared with code that has since changed is prepared again instead of refusing for good. `--force STEP` redoes a step and everything after it; `--force-all`
redoes the recording. `publish` hardlinks the movie into the recording's bound storage
(`revisions/pipeline-<sha12>/delivery/`) with its SRT and `metadata/pipeline-evidence.json`, which
`python -m replay.edit_completion check edits/replay-<id>` assesses in minutes
(`replay.pipeline_completion`). The last step, `upload`, runs the web viewer's `sync`
(`web-viewer/src/bin/sync.ts`, one at a time under `web-viewer/sync.lock`), so a published
recording reaches Cloudflare without a separate command. It passes `--only <delivery stem>`: only
this recording's movie is uploaded, while every changed data file goes too. The catalog is
published only once no listed movie is missing from the bucket, and the sync logs `catalog
deferred` otherwise. A movie changed outside a pipeline therefore holds the catalog back until a
full `bun run sync` (no `--only`; dry-run first) sends it. Keep Compressor open while it renders; it reports "job controller
is down" when the app quits after a submission. `summary` first passes the completion gate and
supersedes the recording's incomplete older revisions (one run suffices), `publish` moves an older
flow's unverified `evidence/candidate-selection.json` to `evidence/retired/`, and `retire-renders`
deletes the `alpha/` and `compose/` media once the gate passed. GPU leases serve the newest
broadcast first (`gpu_lease.newest_first` of the dated original), so a rerun keeps its place.
A waiter takes a free lease only while one stays free for every higher-ranked waiter, and
`gpu-leases/holders.jsonl` logs each acquire and release (recording, step, wait and hold
seconds). `python -m replay.lease_priority` prints the unfinished recordings by remaining GPU
work; `--apply` writes that order into `gpu-leases/settings.json`, which is live configuration
bound into no receipt. `recording_queue run --order-leases` refreshes it every tick; a settings
file with `"manual": true` keeps a hand-set priority (restart processes started before
2026-10-24 first: their lease code refuses the `manual` key). Caption-render reads
`compressor-leases/in-flight.json` (`{"inFlight": 1..4}`) at each launch in place of the
configured Compressor jobs in flight, again outside every hashed configuration. A failed step is classified from what its attempt wrote (`replay.step_retry`,
signatures from the 10-24 failure survey) and leaves `steps/logs/<step>-<ns>.failure.json`
(class, subclass, cause, retried or why not). Only transient failures (Compressor controller,
submit or empty output, upload network, compose `media_edit` calls, MPS out of memory) are rerun,
after 30/60/120 s, at most 3 times an hour per step, and after the first retry only while the
previous attempt finished more receipts; deterministic, unknown and operator-stop failures stop. Separation, ASR, YOLO tracking, onsets, compose and every cleanup chunk also hold a
machine-wide memory reservation (`replay.memory_admission`, `edits/work/memory-reservations/`)
of their peak: a job starts only while all reservations fit physical memory minus 10 GiB, free
memory is at least 20% and the kernel's memory pressure is normal (alone, a job waits only for
critical pressure). A job reserves the larger of its estimate and its largest measured physical
footprint × 1.25 (`footprints.json`: each process's lifetime-maximum `ri_phys_footprint`,
which includes Metal/MPS memory, summed over the step's process group; `ps` resident sizes miss
GPU memory and are never used). A measured footprint also caps the job's torch MPS allocations
at no less than twice that footprint and never below the reservation, through
`PYTORCH_MPS_HIGH_WATERMARK_RATIO` (it raises instead of swapping; MLX has only a soft limit).
`settings.json` there may set `budgetGiB`, `headroomGiB`, `peaksGiB` and `hardCaps`. A queue
with `"slots": "auto"` launches every ready recording, one per tick, while memory admits more.
yolo-track detects every frame once and streams each frame's caption boxes (grown along their
glyphs, keyed by the decoded clock) to `<recording>/yolo-boxes-v1/` (`replay.yolo_boxes`); its
rows stay those of the sampled frames. A cleanup chunk of a new description waits, unadmitted,
until its boxes are there and then skips its own decode and YOLO pass (`YOLO_BOXES stored` in
the chunk log, `"boxes"` in `admission.jsonl`); when yolo-track ends without them or publishes
nothing new for 300 s, chunks detect for themselves as before (`fallback`, `YOLO_BOXES detected`).
With `edits/work/gpu-orchestra/settings.json` `{"enabled": true}` the machine GPU leases are
orchestrated by `replay.gpu_orchestra`: each job holds GPU units (cleanup chunk 0.5; the other
weights in `weights`) within a budget of 1.0, cleanup chunks first, then onsets and compose, then
yolo-track, separation and asr, then benchmarks (`python -m replay.gpu_orchestra run --units U
--name N -- COMMAND`); a waiter's class improves every 600 s it waits. `python -m
replay.gpu_orchestra status` shows units, running and waiting jobs. Compressor and the compose
encode engine keep their own lease directories.
A failed workflow stage's last run and verify log lines are appended to the step log, and
`steps/logs/memory.jsonl` samples free memory, swap and the largest processes every minute.

`python -m replay.recording_queue run --queue edits/work/recording-pipeline/queue.json --defaults
edits/work/recording-pipeline/DEFAULTS-v1.json` keeps up to `slots` (1-3) queued recordings
running, newest broadcast first, each launched through `recording_pipeline` in its own tmux
server, so restarting the runner never stops a pipeline. It derives every state from the
recording's files (receipts, pipeline lock, launch status); a recording whose last two launches
failed since `src/replay` last changed is held until the code changes. Three launches in a row
ending with the same last line (numbers aside) hold it whatever the code does, until `unhold` or
`redo`, so that edits elsewhere in `src/replay` cannot keep restarting a step that cannot pass. `"paused": true` in the
queue stops new launches; `recording_queue add QUEUE ID` appends a recording.

To restart a recording from a chosen point, run `python -m replay.recording_queue redo QUEUE ID
--from STEP [--from STEP ...]` (steps of `recording_pipeline.ORDER`). The request is stored in
`<queue dir>/redo/ID.json`. A running pipeline is drained (`relaunch`) to its next step boundary,
then the runner's next tick launches `run --force STEP ...` into a free slot. This works whether
the recording is ready, held or done, and the request is cleared once the launch is dispatched. A
refusal stays in the tick row (`redo-refused` with its reason), and the request is kept.
`--from cleanup --chunks 12,145` redoes only those cleanup chunks. Their state, media and log, the
joined-source consumer and the cleanup receipt are renamed aside (`interrupted/`, logged to
`<queue dir>/deletions.md`), and only the cleanup's consumers are forced. This is refused for a
caption-free source, and for a recording whose other chunks' media was already retired after the
join; redo the whole cleanup then.

`python -m replay.pipeline_events --failures …/failures.jsonl --runner-log …/queue-runner-v8.log
--recordings edits/work/recordings [--tail RESULT.txt]` prints one line per event and nothing
otherwise: `FAIL` (a new failure record), `STATE` (a queue-state change), `STEP` (a new step
receipt), the tailed file's new lines, and edge-triggered `ALERT`/`CLEAR` for a quiet runner log,
free memory below 20% or boot-volume space below 30 GiB. Run it as one tmux job and watch its
log, instead of agents polling status; the first pass only reports alerts already active.

### Native caption rendering from the Motion parts

The finished `.moti` caption parts stay the editable master (open and edit them in Motion).
With a `nativeRender` section in a recording's `captions.json` (`binary`, `binarySha256`,
`floor`, `sample`, `workers`; new recordings receive it from the defaults' `captions`),
caption-render runs `replay.caption_render_native run`: the pinned `caption-alpha-render` reads
each `.moti` directly (`MotionCaptionDocument`) and writes the same alpha movies and job states
Compressor would, so compose and finish are unchanged. First, the `sample` busiest readable
parts are rendered both ways and must pass `replay.caption_parity` against the pinned `floor`;
a failed gate renders every part with Motion + Compressor. A part the reader cannot verify (its
skeleton differs from the pinned template: another element, flag or parameter, a non-linear
Type On key, a non-black/white outline, a sideways shadow) is rendered by Motion + Compressor
alone. `caption-render-v1/native/receipt.json` (pinned in the step receipt) records the renderer
(`native`, `mixed` or `compressor`), the gate and every fallback with its reason; investigate a
fallback rather than forcing native. Without the section, caption-render is unchanged.

Known gap (2026-10-24): files Motion itself re-saves have not been tested; the round trip was
made by editing the ozml directly (text, a Type On key time, a position, one title's gradient
colour) and verified against Compressor's render of that file. A Motion-saved file whose
serialization differs is refused and falls back to Motion + Compressor until its round trip is
checked with the native Motion tools and the skeleton is re-pinned.

### Delivered voice level

With `voiceLoudness` (`targetLufs`, `truePeakDbtp`; new recordings receive −18 LUFS and −1 dBTP
from the defaults' `captions`), compose measures the tempo voice once (FFmpeg `ebur128`,
integrated loudness and true peak) and encodes it with one static gain toward the target,
lowered so the true peak stays at the ceiling; there is no compression or limiting. The
measurement and gain are written to `final/audio/tempo.m4a.loudness.json` and pinned in the
compose receipt. The CTC alignment keeps reading the unscaled tempo PCM; the viewers' BGM
level and the excitement loudness are measured from the delivered movie, so they follow it.

### Clipped or distorted voice repair

With `"voiceRepair": true` in `captions.json`, the `voice-repair` step (after `separation`, before
`paging`) runs `replay.voice_repair` in `edits/.venv-voice-repair`, on the CPU. It finds clipped
speech on separation's own decode of the mix and distorted frames on the voice (Polars tables).
It repairs those segments by computation only: AR interpolation, then a natural compressor with
loudness make-up and a −1 dBFS safety limiter. Each segment is kept only when its gate passes
both the absolute and the recording-relative criteria. Paging, and so onsets, compose, finish and
the loudness gain, read the repaired voice; ASR and the cuts keep the separated voice.
`deliveryAudio: original-mix` delivers the mix and bypasses the voice entirely. Without the key the
step passes the separated voice through, so recordings prepared before 2026-10-28 are unchanged.
The receipt is `<work>/voice-repair-v1/receipt.json`; the copy `vocals.wav` exists only when a
segment was kept. Method, gate and evaluation: [voice repair](voice-repair.md).

### Audio-only redo of a finished delivery (`voice-remux`)

The `voice-remux` step runs after `finish`. It is a pass-through unless `voice-remux.json`
(`{"version": 1, "components": ["deesser"], "tempo": "resample"}`; `tempo` is optional, default
`atempo`, and `components` may then be empty) sits beside the recording's `pipeline.json`, or the
per-video `audio.judge` (captions `voiceJudge`) is set, which means no components and the
resampled tempo. That file is kept separate so no receipt goes stale.

When it runs, the step does five things:
- restores the delivered voice with each listed component (`replay.voice_remux`);
- re-renders the tempo audio on the paging tempo slots from the restored voice: FFmpeg `atempo`
  (`clocked_tempo_audio`, the paging backend) or band-limited resampling (`replay.voice_tempo`);
- rejects it unless the computed judge (`replay.voice_judge tempo`, report `judge.json`) passes;
- encodes it under the recording's loudness policy;
- stream-copies the finished video with the new audio into `<media>/final-remux/candidate.mp4`,
  with the same frames and never overwriting.

`publish` then takes that movie. Forcing `voice-remux` redoes only it and the publication steps
after it (publish, excitement, upload, summarize, summary, clips, retire-renders), never the
caption, cleanup or compose steps. Run the web-viewer sync dry-run before forcing it.

New recordings get `voiceJudge` from the pipeline defaults (`DEFAULTS-v1.json` captions, since 2026-10-29; an existing `captions.json` keeps its settings). No setting runs ML resynthesis: Sidon (formerly `replay.voice_restore`) was removed on 2026-10-31 after the user heard its 10/28 spans as unnaturally processed; an old `<work>/voice-restore-v1/` is left as evidence. `audio.judge` also gates the `voice-repair` step: its voice (repaired or de-essed) must pass
`replay.voice_judge same` against the separated voice (`<work>/voice-repair-v1/judge.json`).
Measures, limits and the 10/28 evaluation: [voice repair](voice-repair.md#computed-judge).

### From a YouTube URL to HLS, unattended

`scripts/youtube-requests.sh [--accept-provisional] URL [URL ...]` starts all of it; its `status`
and `watch` subcommands run the two watcher commands below. A URL may be a watch, `live/` or
`youtu.be` link: the intake downloads its watch URL and refuses any other link at once. It runs the
queue runner (once) and an intake in their own `tmux-job`s, on a queue holding only requested
recordings, so paused backlog entries are not launched. The intake writes a measured
`video-config.json` when there is none; write the file first to choose otherwise. For a
members-only video add `--cookies-from-browser BROWSER[:PROFILE]`, naming the profile that holds
the membership: yt-dlp reads that signed-in session itself, and without a profile it reads
whichever one wrote cookies last. The commands:

```bash
.venv/bin/python -m replay.recording_queue run --queue Q --defaults edits/work/recording-pipeline/DEFAULTS-v1.json
PATH="$PWD/.venv/bin:$PATH" .venv/bin/python -m replay.volume_resume --volume /Volumes/m.2-ssd -- \
  .venv/bin/python -m replay.youtube_intake --queue Q --root /Volumes/m.2-ssd/movie/youtube \
  --ffmpeg-directory "$(brew --prefix ffmpeg-full)/bin" URL [URL ...]
```

| Runs side by side | Runs in turn |
| --- | --- |
| Downloads (up to 3; a video waiting for YouTube's processed archive blocks none) | A video's bind and queueing, after its final original |
| Queue slots (`slots`, at most 3) | GPU steps (`gpu_lease`) |
| A pipeline's independent steps (`maxParallel`), such as `cleanup` beside `yolo-track`, `web-hls-encode` beside `summarize` and `youtube-master`, and `clips` beside `youtube-master` and `web-hls` | `compose`/`finish`, `youtube-encode`, `web-hls-encode` (`SERIAL_STEPS`) |
| | Web viewer sync and uploads (`withSyncLock`) |

The order after `publish` keeps the wait short (2026-11-06): `youtube-encode`, then its remux is the
master's final bytes, so `web-hls-encode` encodes the ladder at once at `nice 15`, and `web-hls` only
uploads it after `youtube-master` passed; when the encode ends, `clips` computes the clip
points while those uploads run (user, 2026-11-06), reading its data without waiting for a sync's
lock, and because the record is stored under the published movie's content key it is stored only
after the master. The answers-ahead stage that used to run beside those uploads is gone: it held
~30 GB of clip models for the whole recording (user, 2026-11-29). `voice-audio` makes the delivered voice right after
`paging`, and `voice-remux` only muxes it. `cleanup` starts without waiting for `yolo-track`: its
chunks wait for that pass's boxes one by one (`BOXES_START_SECONDS` before the first range).

The runner checks both volumes every 15 minutes. With less than one recording's peak (83 GiB)
spare above the floor it retires the intermediates of every idle recording whose gate passed
(`recording_queue.relieve_disk`, `recording_retirement`). `retirementHold` still applies.

The script also keeps `replay.disk_relief --apply --watch` running. Every 15 minutes, while the boot
disk has under 150 GiB or the SSD under 400 GiB free, it removes files oldest first: media and
`.build` trees older than 7 days from the recordings' media root, derived-source roots and
`edits/work` directories nothing names, then deliveries and originals beyond the newest 14 videos
once `delivery_offload` proves the R2 copy equal. Between the two, idle recordings' own work drops
to a 1-day window. Running and held recordings, catalogued movies
and edit configurations' sources stay in the first tier. A removed intermediate means a later
`run --force` of its producer; `edits/work/disk-relief.jsonl` lists every path.

An agent runs the following as a background command, which exits at the first new events (one JSON
line each), so it is woken only then, reports them and starts it again. A later session reads
`<Q>.events.jsonl`. `--status` instead of `--until-event` prints where each recording is now and
each running step's percentage, naming its basis: accepted chunks, the kernel's read offset of the
largest input, or a labelled estimate from earlier runs (`recording_progress`):

```bash
.venv/bin/python -m replay.recording_watch --queue Q --defaults DEFAULTS --jobs edits/work/youtube-intake --until-event
```

Normal progress is one `step-ok` per finished step (`done` is its place, such as `5/29`). Others:
`held`, `error`, `launch-refused` (with the launch's log tail), `intake-failed`,
`runner-stopped`, `disk-low`, `watch-failed` and `finished`. A failed launch is retried once
without an event. Every launch reuses finished steps' receipts, so it resumes at the failed step;
a held recording resumes the same way after a shared-code fix (with `recording_queue unhold ID`
after three identical stops) or `recording_queue unhold ID`.

### From a creator's new TikTok posts to the queue, unattended

`scripts/tiktok-requests.sh` takes the creator's posts newer than the last import and queues them;
`status`, `watch`, `pause`, `resume` and `debug` are its other subcommands. **It takes no input**:
the creator is `private/tiktok-handle` (a 0600 file outside Git, holding `@handle`), because a
TikTok archive is only reachable with the authorized session and an unauthorized caller has
nothing to aim at. `--cookies-from-browser BROWSER[:PROFILE]` lets yt-dlp read that signed-in
session itself; the cookies never pass through this process or its arguments. `--dry-run` prints
the posts a real run would take.

The listing is yt-dlp's own (`replay.tiktok_posts`, `--flat-playlist --dump-single-json`), so no
TikTok endpoint or signature is guessed. A post without a numeric ID or its upload time refuses
the listing rather than importing a guessed date, and a pinned post stays older than the watermark.
`replay.tiktok_intake` downloads each new post once through the download-job record (an already
downloaded post is queued again without a second download) and adds it to the queue that owns
every stage after it: vertical framing, backup upload, YOLO caption boxes, caption cleanup, BGM
separation, quiet cuts, voice repair, transcription and delivery. The watermark
(`edits/work/tiktok-intake/state.json`) advances only for the posts actually queued, so a post that
failed is taken again by the next run and nothing has to remember where it stopped. A recording is
paused, resumed, cancelled and retried with the queue's own commands (`recording_queue drain`,
`pause`, `undrain`, `resume`, `remove`, `unhold`, `redo --from STEP`), which the Viewer's 動画
window drives; `debug` prints what an import would use (checkout, python, yt-dlp, handle presence,
queue and watermark, whether the runner ticks) without a credential or a signed URL.

### Ordered compute backends: Mac, My-Win and Google Colab

Caption-removal chunks and vertical upscales run on the backends listed in
`edits/work/remote-orchestra/settings.json`, highest priority first:

```bash
python -m replay.remote_orchestra order colab-replay colab-replay2 my-win mac
python -m replay.remote_orchestra status
```

`mac` is always last and always ready; every other name is an ssh host prepared as a face-columns
host (Windows ROCm) or as a Linux CUDA host. `REPLAY_REMOTE_SSH` overrides the file with a
comma-separated list, and `google-colab`/`colab`/`my-win` are accepted as aliases. A backend whose
chunk fails is dropped for the rest of that run and the others finish it.

Google Colab runtimes are prepared from the installed `colab` CLI and its own OAuth state
(`~/.config/colab-cli/`); no token is read or printed. **Several L4 runtimes can run at once** —
the account's own limit is what stops a further `runtimes.create`, and the CLI reports it as a
precondition failure:

```bash
python -m replay.colab_remote prepare --session replay-gpu  --gpu L4 --alias colab-replay
python -m replay.colab_remote prepare --session replay-gpu2 --gpu L4 --alias colab-replay2
python -m replay.colab_remote status
python -m replay.colab_remote stop --session replay-gpu2
```

`prepare` creates or reuses the session, writes a `Host <alias>` block into `~/.ssh/config`
(`ProxyCommand colab ssh --proxy-mode -s SESSION`, multiplexed with `ControlMaster`), stages the
checkout's `face_columns_sr`/`sttn_remote` and the pinned STTN checkpoint, and marks the host
`.linux-cuda` so it is driven with `python3`/`ffmpeg` instead of a Windows `cmd` line. Each Colab
L4 is billed per hour while it exists: stop the sessions you are not using. `scale` sizes the pool
from the work left **and** from the account's compute-unit balance (`colab usage`): one runtime per
remaining unit, none once the balance is spent, so a 0 CU account never keeps an idle host alive.

```bash
python -m replay.colab_remote scale --auto   # prints: colab hosts: N (chunks left X, balance B CU)
```

Each backend's lease capacity is kept to what it can take without OOM. `my-win` and the Colab
hosts are re-probed at most once per 30 s (`FreePhysicalMemory` + `LoadPercentage` on Windows;
`MemAvailable` + `nvidia-smi` + load average on Linux) and their live `capacity` is rewritten from
70% of free VRAM and RAM at 3.5 GiB VRAM / 2.0 GiB RAM per worker, capped at 3 and dropped to 0
while a host is below one worker's worth of memory. The Mac's own `edits/work/gpu-leases/settings.json`
stays at one slot so the machine is not saturated while the remotes work.

### Two speakers over a fixed still (`multi-speaker-config.json`)

A stream whose picture is a fixed image of its speakers (8VsPf99vRlk: two characters beside the
chat column) is not queued: the single-speaker pipeline would run on it. It is edited apart, by
`replay.multi_speaker_still` from `edits/youtube-<id>/multi-speaker-config.json`
(`replay.multi_speaker_config`: the still's second and crop, each speaker's face box and enrolled
seconds, caption sizes). Large files go under `/Volumes/m.2-ssd/movie/replay-work/youtube-<id>/`.

1. `replay.separation_gpu` (Mel-RoFormer env) separates the voice from a 44.1 kHz 16-bit mix.
2. `replay.asr_context_streams mono` and `run` recognize the voice (pinned whisper-large-v3).
3. `replay.speaker_turns MONO.wav DIARIZATION.json` takes the speaker turns from Nemotron 3.5
   Transcribe's speaker branch as the transcribe app does (its patched `nemo-speech serve`, the
   201 MB encoder in `edits/models/nemotron-3.5-speaker/` and the app's zero-weight decoder
   stand-in; 2 h 15 m in 26 s at about 3 GB). It replaced Nemotron-3-Diarization (removed 2026-11-14):
   on rFIx2h_yonE it keeps one number a voice over 2 h, where the older model gave one voice a
   third number from the second hour.
   `replay.multi_speaker_assign` reads it with `replay.diarized_words.read_diarization` and names
   each word's speaker by the enrolled seconds. The diarizer's turns are steadied first (a turn
   takes whoever speaks most in the 4 s around it unless another voice talks over it for 1 s,
   ported from the transcribe app). A word under two voices stays unassigned unless it sits in
   one speaker's run and that speaker also has the larger overlap. WavLM did not tell
   these two voices apart (see the module).
   With `"overlaps": true` the config gives words spoken at once to both speakers instead
   (`replay.multi_speaker_overlap`): `clips` cuts the raw overlaps (at least 0.2 s) with 1 s of
   context into clips of at most 8 s, the transcribe app's `separate-coreml` (MossFormer2, Core
   ML: `edits/models/mossformer2-ss-16k/coreml-s3-s8.mlpackage`, one function per whole second
   from 3 to 8 s so a clip is padded only to the next second: median 21.2 dB from the upstream
   model at the clip's own length against 9.5 dB padded to 8 s, none worse over 55 clips, 2.1 GB
   peak and ~25 s to load, 2026-11-14; rebuild with `edits/work/separation-speed/convert_multi.py
   --shapes 1x3 1x4 1x5 1x6 1x7 1x8`) splits each into two tracks,
   `tracks` names them by their level where only one speaker talks and joins each speaker's,
   `replay.asr_context_streams run WORK/<id>.wav MODEL WORK/asr-<id> --no-context --streams 2`
   recognizes them (two workers: labels byte-identical to one, 0.71x the time, 7.1 GB peak,
   2026-11-14), and `assign CONFIG DIARIZATION LABELS WORK OUTPUT` puts those words in the overlaps,
   only where that speaker's raw turn covers them, an echo on both tracks kept once. This
   overrides decision 5 of [Multiple speakers](caption-plan.md#multiple-speakers) for this
   flow; a clip the levels cannot name stays on the rule above.
4. `multi_speaker_still still` draws the picture: characters at the bottom, a round icon per
   speaker at the top of its column (with `captions.rows`, no icons in the picture: `still`
   writes `<still stem>.speaker-<id>.png` beside it, the face ringed in the speaker's `color`,
   and the plan places each at the left of its row through `iconBox`; the names are drawn live
   from the caption edits' `label`, so the viewers draw icons, names and captions); `edit` keeps the mix (room sound) but replaces tonal music
   by the voice, cuts stretches with neither speech nor sound unless the live chat reacted
   (`excitement.fetch_chat` cache), and writes the captions, each speaker's turns grouped on
   their own so two voices at once never cut each other's captions; with `captions.rows`
   (`["left", "right"]`: top first) each speaker's captions start one two-line caption and `gap`
   below the previous speaker's, alone or at once, so the order never changes; `render` writes the movie, `.srt`
   (`[left] text`), the version-2 caption plan (columns at the top, `speaker_caption_plan.Geometry`)
   and `.srt.speakers.json` into
   `edited-deliveries/youtube-<id>/revisions/multi-<edit.json sha256 12>/delivery/`, the picture
   exactly as long as the delivered sound. `edit` also writes `filter.txt`, the kept ranges as an
   ffmpeg `select`. With `--source SOURCE.mp4`, `render` also writes `<stem>.source.json`,
   `{"version": 1, "movie": "<absolute source path>", "kept": [[start, end], ...]}`: the source
   seconds the delivery plays back to back, so the viewers can open the original at any delivery
   time (`read_source` validates it). `multi_speaker_still source WORK SOURCE.mp4 MOVIE
   [--within START END]` writes it alone for an earlier delivery, or for a probe cut from delivery
   seconds START to END.
5. `multi_speaker_still check MOVIE` stands for the completion gate: the picture ends within a
   frame of the sound, the whole movie decodes, the plan validates and `.srt.speakers.json`
   matches it. `edit_completion` does not apply (it gates a replay edit's stages).
6. `replay.excitement build --transcript SRT --duration SECONDS --movie MOVIE --chat CHAT
   --cut-filter WORK/filter.txt` puts the source-clock chat onto the delivery's clock.
7. Upload with `bun src/bin/sync.ts --only <stem>` under `web-viewer/sync.lock`, then
   `bun src/bin/hls.ts --encode MOVIE NAME` and `bun src/bin/hls.ts <stem>`.

`captions.banner` (`{"text", "fontSize", "colorTop", "colorBottom"}`) is a text logo the
viewers draw with the captions' renderer, never the movie or the still: `render` writes it into
`<stem>.caption-edits.json` (with the names' `label`) in the captions' style at its size, with
its face grown by 3% of its size (bolder), one white outline 6% of its size wide and no black
outline or shadow (the Viewer's look panel changes its colours, 太さ, the inner and outer
outlines' widths and colours and the shadow live and saves them in the edits).
`captions.logo` (`{"image": "logo.png", "width": 640}`, one of `banner` and `logo`) is a
picture logo instead: an image beside the config, transparent around it, that `render` scales to
`width`, writes beside the delivery as `<stem>.logo-<sha12>.png` and puts in the edits' `logo`,
centred with its top at `iconTop`. `multi_speaker_still logo IMAGE OUT.png` makes that image from
a logo on a plain page: the page reached from the edges (within 24 of its corner colour) turns
transparent and the rest is cropped (t__ULrIUydE, user 2026-11-14). Put `iconTop` at the
Viewer's top guide (5.4 % of the height, 104 px at 1920) so the logo and rows clear it.
Speakers who talk at once keep both captions for their own spoken intervals, on their own
rows. A caption is not cut short, and a speaker is not moved, so that the timeline has only
one caption at a time. A name wider than
its icon moves the icon in from the left margin (`icon_inset`), so the centred name never
crosses it.
The rows' first place is measured on the still: `scene_top` is its first row that differs from
the plain backdrop (the characters' top). With a text logo the block sits halfway between the
logo's bottom and `scene_top` (right below the logo when that leaves under `gap` on a side);
without one, halfway between the frame's top edge and `scene_top`, never above `iconTop`. The
viewers' `offsetY` moves them from there. Check its
WCAG contrast on a burned frame's real pixels (the fill against the background and the white
band; 7:1 for AAA), and darken the fill colours when it falls short. `captions.safeLeftPercent`/`safeRightPercent` (0 to 40, else the
frame's own margins) put each icon at the left margin and wrap the text between the icon's
column and the right margin. The rows' font size is derived, not set: `fitted` takes the largest
size (never below `captions.fontSize`) at which every row's three-line box fits between the top
edge and `scene_top` and a longest cue (`2 * wrap` graphemes) fits the row width in three lines
(98 px for 8VsPf99vRlk, user 2026-11-12). Each row's captions are paged at natural breaks by
`caption_revision.natural_pages` (rev 3 least cost, three lines at most, at that width; a page
wraps twice only when two lines cannot hold it), and a word piece split across two speakers goes to the other piece's
speaker, so no word is left half on each row.
`"assignAll": true` in the config gives every word a speaker (its diarization lead, else the
nearest assigned word's). When only the captions change, `render --reuse EARLIER.mp4` links the
earlier movie of the same sound instead of encoding it again. A clip of several joined ranges is rendered
the same way from its own `edit.json` (its cues on the clip's clock) and `delivered.wav`;
the optional `joins` (seconds where the ranges meet) keep any page from spanning two ranges. Text, speaker, block position,
row spacing and icon edits are made in TranscriptViewer (字幕を編集) and kept beside the plan
([Caption edits](caption-plan.md#caption-edits-stemcaption-editsjson-transcriptviewers-字幕を編集)),
so caption-burn and the web viewer show them.

No YouTube master or `edit_completion` gate runs on this path; `check` stands for the gate.
The plan, its speaker table and `.srt.speakers.json` are the shared ones of
[Multiple speakers](caption-plan.md#multiple-speakers); only the lane geometry differs. Without rows, the
plan's own speaker icons would sit at the bottom edge, over the characters, so the picture
carries them; with rows, the plan's `iconBox` puts each icon beside its row and the readers
(`caption_layout_file`, CaptionRender for caption-burn and TranscriptViewer, the web viewer)
draw it.

**Moving characters** (`replay.multi_speaker_follow`, rFIx2h_yonE): the same config and steps,
but the bottom panel is the source video instead of the still. `faces SOURCE NATIVE OUT
--duration S` records Vision's face boxes every second, and `window CONFIG FACES WIDTH --left X`
reports how many speaker faces the window holds. The window is `still.crop`'s size at rest and
stays there while it holds every face and otherwise slides only as far as keeps them all inside
with a margin. A face counts from 1/16 of the
source width (120 px at 1920, 80 px at 1280); pass `--source-width` (and `window`'s `WIDTH`) for
a source that is not 1920 wide. Samples in cut stretches never move it.
`"still": {"backdrop": "backdrop.png"}` replaces the blurred rows above the characters with a
canvas-size image beside the config, such as the stream's own background rebuilt as one still
(t__ULrIUydE: lace, grid, ribbon, hearts and the halo the stream logo hid, upscaled with
realesr-animevideov3; user 2026-11-14). It must line up with `still.crop` at the canvas scale,
and the caption rows then end at the characters' panel instead of the measured `scene_top`. `picture CONFIG SOURCE FACES WORK
STILL MOVIE` then cuts the kept frames by frame index, so the picture never drifts from
`delivered.wav`, crops them, overlays them on the still under its feathered edge and adds the
sound. `render CONFIG WORK STILL MOVIE --reuse THAT_MOVIE` adds the captions as before. Two
further options: `still --icons THUMB.png` cuts the speakers' `face` boxes from another image
(the video's thumbnail), and `"voiceOnly": true` delivers the separated voice throughout, for a
stream whose music plays under all of the talk. A speaker may list several `enroll` spans: each
names its own diarization number, which handles a voice the diarizer renumbers partway through.
`"panels": {"sourceWidth": 460, "canvasWidth": 580}` shows the speakers larger: each gets its own
window of `sourceWidth` source pixels (of `still.crop`'s height), split from the other by the
faces' median centres and following only its own speaker's faces. The windows are scaled to
`canvasWidth` side by side and the later one fades in over their overlap. Above them is the
same footage, blurred and darkened. `window` then reports each panel. It includes
`canvasFaceTop`, the highest any of that panel's faces reaches on the canvas. Pass it, less
`gap`, as `render --floor`, so the caption rows may run over the picture but never over a face.

Rows captions (all multi-speaker deliveries):
- The top of a caption's outline lines up with its icon's top.
- The side margins and the icon-to-caption `gap` are measured to the caption's outline.
- A speaker may set `keyline` (a share of the font size, at most 0.2, off by default) in the
  multi-speaker config to draw a thin black keyline in that speaker's titles, for a pale colour
  that disappears against style 20's white band. `render` prints each speaker's ratios.
- Each row's page starts where its voice starts (`caption_revision.voice_aligned`, row by row);
  a page never moves back over the other row's graphemes, whose voice that is.

### Per-video config (`video-config.json`)

Each new video is configured by one optional file, `edits/<recording>/video-config.json`
(`replay.video_config`, strictly validated; `python -m replay.video_config edits/<recording>`
checks and prints it). Every key is optional and falls back to the pipeline defaults, so a
recording without the file behaves exactly as before. It replaces the per-feature side files
(`reframe.json`, `cleanup.json`, `caption-colors.json`, `caption-layout.json`,
`delivery-audio.json`, still read when the file does not set that item; setting one item in both
is refused). Example (a YouTube recording):

```json
{
  "version": 1,
  "orientation": "source",
  "speakers": {"count": 1, "name": "streamer", "icon": "/abs/avatar.png", "iconSha256": "…"},
  "captions": {
    "palette": {"gradientTop": "#97D8F7", "gradientBottom": "#2FB0EE"},
    "layout": {"canvas": [1920, 1080], "align": "left", "originX": 780, "regionTop": 560,
               "regionBottom": 1056, "regionRight": 1880,
               "nameplate": {"font": "/abs/NotoSansJP.ttf", "fontSha256": "…", "iconX": 600,
                             "iconY": 860, "iconSize": 150, "nameSize": 36}}
  },
  "audio": {"delivery": "original-mix", "intent": "music retained by user request",
            "loudness": {"targetLufs": -18, "truePeakDbtp": -1}},
  "cut": {"nonSpeech": true},
  "cleanup": {"sourceCaptions": true, "commentBoxes": false},
  "clips": false,
  "channelLabel": "かしすみるく",
  "asrGlossary": ["/abs/glossary.json"]
}
```

- `orientation`: `"source"` keeps the frame; `{"aspect": [9, 16], "follow": "character"}` crops
  around the character (`source-vertical`). A source wider than a portrait delivery canvas is never
  fitted into it (user, 2026-11-11): without an `orientation` it follows the character, and
  `"source"` is refused (`recording_pipeline.portrait_crop`). A recording whose source changes after
  it was set up (an orientation added later) has its earlier pipeline.json, captions.json, receipts,
  work and renders set aside as `superseded-<ns>` on the next prepare and runs again from the start
  (`recording_pipeline.supersede_changed_source`); the launch logs stay for the queue. A `stack` recomposes the source for the 1080x1920
  canvas (`source_stack`): each panel, top to bottom, is a `crop` (x, y, width, height in even source
  pixels) scaled to the canvas's width and its own `height`, the heights adding up to 1920. A smaller
  `width` centres the panel, and its sides continue its two outermost columns, blurred, so nothing
  of the character shows in them. Frame a character as a bust-up, never a face close-up (user,
  2026-11-08). `leftOut` names the boxes the panels must not show, the source's burned-in
  captions. No caption
  survey runs then: what it could find is text the picture keeps, such as a game's dialogue. The gate
  checks the boxes again (`caption_absence.left_out`). To change the panels later, edit the file and
  run `recording_queue redo QUEUE ID --from cleanup-bootstrap`: only the picture is made again, and
  audio, recognition, cuts and captions are kept (`source_stack.relaid`).
- `orientation.follow: "bust"` carries her as a cut-out over the game screen (`source_bust`):
  `inset` is the window the intake measured on her face, and `foreground-matte` cuts her out of it
  at 5 frames a second. The default keeps the largest 9:16 crop of the measured picture;
  `"picture": "screen"` keeps the whole measured rectangle instead — the game screen itself, not a
  centre crop — scaled to the canvas's width and centred, and fills the room above and below with
  the picture enlarged and blurred, never a flat bar (user, 2026-12-05). Her panel is framed by the
  canvas rather than the picture's scale, so she keeps the crop layout's size, and hangs past the
  bottom edge. The rows the decorated page reaches into the measurement's bottom edge are measured
  and taken off (`picture_bottom`); a copy whose receipt was made before the fill was blurred is
  made again (`fill`). A cut-out read on another host (`scripts/matte_remote_worker.py`, driven
  over ssh to `my-win` or `colab-replay`) is denser — 15 a second — and `masks.json` carries the
  rate, so the copy is cut at the rate its masks were read at; a sequence whose rate differs is
  thrown away rather than replayed (`masks_for`). That worker must be given the window the copy
  itself measures (`headroom`, e.g. 1406,446,490,612 — taller than the intake `inset`) and the
  whole frame as `--context`: asked about the bust window alone, the model returns her pale
  backdrop as foreground (74 % of the window against her 37 %), and `--black 0.35 --white 0.65`
  then makes the edge crisp. `--display bust|screen` on `youtube_intake` writes the intent, and
  `--caption-preset` puts the Viewer's chosen subtitle combination beside the recording for its
  caption plan.
- `speakers`: one speaker (several use the multi-speaker flow); `name` and `icon` feed the nameplate.
- `captions.fill`: the caption face in that one colour (`#RRGGBB`) instead of style 20's gradient,
  keeping its white and black edges and its shadow. Only the caption plan reads it, so the viewers
  and `caption-burn` draw it; `redo --from caption-plan` applies a new colour until the run's
  intermediates are retired.
- `captions.palette`: the gradient colours (`caption_palette`). `captions.layout`: the delivery
  frame, every line starting at `originX` (`align: left`) or centred, each caption run anchored as
  low as it fits in `[regionTop, regionBottom]` without crossing `regionRight`, person track
  ignored; `nameplate` draws the round icon and name as a persistent full-frame alpha layer of
  every compose group (`<media>/badge/`, retired with the renders). Left-aligned parts render with
  Motion + Compressor until the pinned native renderer reads paragraph alignment.
- `audio.delivery`: `vocals` (default) or `original-mix` with its `intent`: compose decodes the
  source as separation did and runs `clocked_tempo_audio` on the voice's tempo selection rebound
  to it (`delivery-audio-v1/`); cuts and onsets still come from the voice. `audio.loudness`
  replaces `voiceLoudness`, whose gain is measured on the voice. The gate's `bgm_removal` passes a
  kept mix only when compose and finish record the intent, named in `declaredIntents`.
- `cut.speakerOnly`: for a recording with other voices, such as a game's vocal songs, the separated
  voice keeps only the recording's own speaker before anything reads it
  (`voice_speaker_gate`: Silero VAD, then WavLM x-vectors against the dominant voice; zeros in place of
  stretches of another voice lasting 5 s and of faint unvoiced sound). The quiet cuts then remove
  those stretches and recognition has nothing to transcribe there. Its receipt lists every gated
  span: check them, since the speaker's own comments over a song go too.
- `cut.nonSpeech` and `cleanup.sourceCaptions` accept only `true` (the pipeline always does both);
  `cleanup.commentBoxes` removes chat comment boxes (`source_comment_clean`).
- `cleanup.overlays`: boxes `[x, y, width, height]` (even source pixels) around overlays fixed on
  the stream, such as a goal banner, that the delivery must not show. `source_overlay_clean` learns
  each overlay's own pixels from frames sampled over the source (they stay put while the scene under
  them changes; a box whose scene never changes is refused), fills them with the pinned STTN into
  `source-overlay-clean/<recording>/` between the decodable and lead-in copies. An overlay shown
  elsewhere for a while (moved, resized or retyped live) is found by its own colours where it is
  not in place, if the scene never shows them, and filled in its shape in the final pass. The
  record lists the frame runs without the overlay in place (`absent`), the colours (`palette`) and
  the runs filled by them (`moved`): look at the first, middle and last frame of each. It stores
  the filled band segment by segment, so after an interruption (the external SSD drops for a
  moment under load) a rerun resumes at the first unrecorded segment; the final pass then copies
  the filled pixels in.
- `clips: false` makes the clips step record a skip instead of computing clip points.
- `channelLabel` sets the viewers' label of the original's YouTube channel at upload.
- `asrGlossary` replaces the defaults' glossary for this recording. Its words also stay whole across caption page and line breaks ([caption revisions](caption-plan.md#caption-revisions)). A glossary's `spellings` (`{"from": "カシスミルク", "to": "かしすみるく"}`) rewrite a name's exact surface at the ASR step, which no reading match can do, and are exempt from `protected`: a name is protected from homophone corrections, not from its owner's kana.
- `speechEdit` runs the `speech-edit` step after the delivery is final (see below).

#### Cutting acknowledgments from a delivery (`speechEdit`)

`speechEdit` lists, for one recording, what its finished delivery loses (user, 2026-11-08):
`cut` words whose acknowledgments are cut from picture and sound (an acknowledgment takes the
ありがとう said with the word, a ナイス before it, the viewer's katakana name before it or a name
with さん after it; a bare word its sentence goes on from, such as 「ハートミーの柄」, or one quoted
with と/って is kept), `omit` words kept out of the captions only, `replace` respellings of caption
words, and `mute` spans (seconds of the original recording, mapped through the cut plan) silenced in
place for an acknowledgment the captions missed. List the recogniser's variants of a word as words of
their own (ハートミン, ノイスミー, 何フォロー). Cuts start and end in the voice's pauses or the gaps
between quick words; onsets packed tighter than speech allows look past the next word's onset. Check
what would change before the step runs:

```bash
.venv/bin/python -m replay.speech_edit plan edits/replay-<id> DELIVERY.mp4 \
  edits/work/recordings/replay-<id>/replay-<id>/cut-plan-v1/supported-cuts.json
```

The step (last in the graph, after `web-hls` and `clips`, GPU lease) edits the master that
`youtube-master` verified, publishes it as revision `speech-<sha12>` with its caption plan, SRT and
face track moved onto the new clock and `metadata/speech-edit-evidence.json` (the completion gate's
backend for it), supersedes and deletes the master, then makes the excitement, summary, upload, HLS
ladder and clip points again. A recording published before `web-hls` runs it alone:
`.venv/bin/python -m replay.recording_caption_steps speech-edit edits/work/recordings/replay-<id>/pipeline.json`.
Without the setting the step records a skip. Only a delivery whose sound is the voice alone is
edited. Changing `speechEdit` afterwards fails the gate on purpose: the edit came from a master that
is gone, so a new edit needs the master redone.

Copy into `captions.json`/`pipeline.json` happens at prepare (write-once): change the file before
the first launch, or move the written settings aside before their steps run.

### Cleanup learning within a recording

`replay.cleanup_learning` keeps `<cleanup work>/learned/residuals.jsonl`. A chunk job appends
the residual boxes of its failed attempts only when a later attempt of that chunk passed: these
are confirmed caption residuals that the repair removed. A band (one 10-row class, columns
united) that at least two chunks confirmed is added as extra repair line boxes to later chunks'
plans, on frames whose caption region reaches it. The colour key still removes only
caption-coloured pixels, and the audit gate (OCR and colour) never reads the store, so this
widens repair only. Receipts record `learnedBands`.

`source_clean_run` compares the mean attempts of a recording's last 20 chunks with a limit taken
from the four latest other recordings' chunk receipts: their mean plus two standard errors,
which was 2.14 on 10-28 for 10/22. When the limit is exceeded it appends a `cleanup-attempts` row to
`failures.jsonl`. A chunk that fails with learned bands applied is not retried automatically;
it gets a `cleanup-learned` row with its receipt path. Replacements apply at chunk boundaries, never inside a chunk. Each chunk job reads the store,
its code and the pinned region model when it starts, and its receipt records them under
`learning` (`store`, `code`, `model`, `version`). Chunks that already passed are kept. The
limit comes from the four latest other cleanups of the same kind (`clean-replay-*` or
`clean-youtube-*`). Replacements are expected to settle. When the last three version segments'
mean attempts never fall and all stay above that limit, cleanup writes a `learning-diverged`
row and the brake `edits/work/learning-brake.json`. While the brake exists no chunk is seeded and
no promotion may run; an agent removes it once the cause is fixed.

YOLO learning (`replay.yolo_learning`, loop job `edits/work/yolo-learning-v1/loop-v1`, run every
30 min) is incremental. A cycle starts once 200 confirmed moments that no cycle trained on exist,
and the brake is absent. Each cycle writes `decision.json` with per-phase wall seconds
(labels, build, train, eval).
1. It first screens the new moments with the current model on full-resolution frames. Moments
   already detected (a detection covering half the residual box) are only marked as seen, and
   near-identical misses (64-bit difference hash within 4 bits) count once. Labelling and
   training wait while any cleanup chunk waits for memory.
   It then labels each remaining moment with a one-second Vision face window. Windows are cached per moment
   and never recomputed, and new ones stop when the 20-minute labelling budget is spent.
2. It builds only those frames, plus a replay buffer from the v2 training list: as many frames
   as are new, at most 20% of the base. Validation is the regression frames plus 40 frozen frames
   per test recording.
3. It updates the promoted (else pinned) weights with the backbone frozen (`--freeze 10`), for
   5 epochs with patience 2, at 640 px (the deployed size), batch 16 with `cache=ram`, at nice 15,
   under a `yolo-train` memory reservation and a GPU lease. The bar is pinned v2's 640-px eval.
4. It evaluates in two stages. The first stage is the regression recordings `reg1023` (chunk
   68's label) and `reg1024` (chunk 84's sticker and chunk 172's real caption) and the frozen
   sample; a failure rejects at once. Only a passing candidate gets the full oct07/oct12 eval.
5. It promotes only when every gate passes and glyph coverage and face detection are at least
   the pinned v2 numbers. The weights go to `edits/models/yolo/learned-<sha12>/` and
   `promoted.json` names them.
Disk use is capped at 3 GiB, covering the learning work, cached face labels and learned
weights. The face-label cache keeps the newest 2000 windows; regression windows are never
evicted. A decided cycle keeps only `decision.json`, its eval metrics and the manifest, and
stopped builds are removed before the next attempt. Only the promoted learned model and one
earlier one are kept; pinned v2 lives elsewhere. Every removal is logged in
`edits/work/rerender-20261023/deletions.md`. A cycle still over the cap after eviction stops
with an error, which raises an alert.
A chunk job that starts afterwards uses them, and with the brake present it uses the pinned
weights. Its stored yolo-track boxes no longer match, so it detects with the promoted weights
itself and no chunk mixes models. Its receipt pins the weights it used.

## Resumable processing and measured phases

Keep configuration, logs and state in a private, purpose-named directory under
`edits/work/`. Before executing a generated multi-stage graph, run
`python -m replay.workflow WORKFLOW.json --check`. This checks dependencies;
it does not verify rendered media or certify a delivery.

For an existing `delivery_pipeline` configuration, the shared supervisor resumes
from completed step evidence rather than restarting the whole render:

```sh
bash scripts/tmux-job.sh edits/work/WORK pipeline \
  .venv/bin/python -B -m replay.pipeline_supervisor CONFIG.json
```

Inspect the retained launch reservation, log and status before retrying. Reusing
the same job name is deliberately refused. An unknown application submission
must be reconciled against its real job/output; a supervisor cannot turn an
uncertain submit into permission to submit again.

Measure a new command with the shared timer instead of inferring execution time
from file timestamps:

```sh
bash scripts/tmux-job.sh edits/work/WORK measured-stage \
  .venv/bin/python -B -m replay.phase_timer \
  edits/work/WORK/phases.jsonl verification -- COMMAND ARGUMENTS
```

The existing log parent must be a real private repository directory. Each JSON
line records the phase, wall-clock start/end, monotonic elapsed seconds and child
exit status. Declare the timer among workflow inputs when source pins apply.
Concurrent appenders use a bounded lease; replaced/missing existing logs and
partial final records are rejected. A logging failure after a child exits is not
evidence that the child did nothing: inspect outputs before any new attempt.

Registered native MCP providers can use `scripts/native-mcp-stdio.sh` with their
fixed binary so stderr and child scratch stay in the checkout. Retain stdin and
stdout for MCP transport, and inspect the actual provider's file descriptors;
setting scratch environment variables alone does not establish confinement.
These routines do not replace source hashes, native completion, frame/audio
verification or the final edit-completion checks.

### Resuming after the SSD detached

`python -m replay.volume_resume --volume /Volumes/m.2-ssd [--volume ...] [--max-wait SEC]
[--max-restarts N] [--settle SEC] [--restart-compressor] [--no-interrupt] -- COMMAND ARGS...`
runs a resumable
command in its own process group and reruns it when a watched volume detached under it. While the
command runs it checks every 10 s that each volume is still mounted (`os.path.ismount`) with the
same `st_dev`; a missing or remounted volume interrupts the group (SIGINT, then SIGTERM and
SIGKILL 60 s apart, so yt-dlp keeps its `.part` fragments). A failed command whose volumes vanish
or remount within 15 s counts as detached too. It then waits (default 24 h) until the same volumes
(same UUIDs; another disk at the path stops it) are back, restarts Compressor if asked and it is
running (it keeps a handle to the old mount), waits 30 s and reruns, at most 5 times. Each event is
a `VOLUME_RESUME {json}` line on stderr. A failure while the volumes stayed mounted and unchanged
is returned as is, never retried. `--no-interrupt` never signals the running command and acts
only once it exits. Launch new recording pipelines under it with that flag, so the pipeline's own
recovery is not cut short:

```sh
bash scripts/tmux-job.sh edits/work/recordings/replay-<id> pipeline-vN \
  .venv/bin/python -m replay.volume_resume --volume /Volumes/m.2-ssd --restart-compressor \
  --no-interrupt -- \
  .venv/bin/python -B -m replay.recording_pipeline run <id> \
  --defaults edits/work/recording-pipeline/DEFAULTS-v1.json
```

`recording_pipeline run` reuses finished steps and its own `step_retry` already reruns one step
once after a short detach (`volume_events`, 600 s); the supervisor covers the pipeline exiting.
`replay.youtube_original` refuses a root under an unmounted `/Volumes/<name>`, keeps its staging
when the volume goes away (a vanished staging never counts as a refused audio format), accepts
its own verified staging on a rerun and finishes or rolls back a replacement cut between its two
renames. States a rerun cannot resume stop the supervisor with a named hint and are never removed
by it:

- `Uncertain worker attempt` (an `attempt.json` without its result): read the worker log, then
  `python -m replay.recording_queue redo QUEUE ID --from STEP`; never delete the attempt.
- `interrupted attempt cannot resume`: redo the stage the same way.
- `code closure` changed: restore the pinned file, or `run --force STEP`.
- `Compressor submission input changed`: device numbers are already ignored
  (`compressor_batch._portable`), so the file itself moved or changed; reconcile the job, then
  redo the caption render step.

Not covered: receipts written just before the detach are re-hashed only by the pipeline's own
step retry, pipelines launched by `recording_queue` are not wrapped, and a real unplug was not
exercised in tests (mocked mounts and processes only).

### Running independent stages in parallel lanes

A workflow runs its stages one after another, so a manifest of many independent
windows (for example face tracking) uses one core of an otherwise idle machine.
Measured on one 2,656-frame, 90-second tracking window: 34 s alone, and four
windows at once took 37 s in total. A sequential 60-window head-tracking run took
3,300 s. Lengthening the redetection interval to 4 s instead saved only 24 % and
lost the face on 825 more frames, so it is not used.

```sh
.venv/bin/python -B -m replay.workflow_lanes WORKFLOW.json edits/work/WORK/lanes \
  --lanes 6 --launch tracking
```

`replay.workflow_lanes` splits the manifest into independent groups (stages joined
by a file dependency stay together, in order), balances them over up to 16 lanes
and writes one ordinary `lane-NN.json` with a private `state-NN` per lane.
`--launch PREFIX` starts every lane through `scripts/tmux-job.sh` as `PREFIX-laneNN`.
Each lane keeps the usual fingerprint, completion and verification rules, and a
lane output directory must be new or empty. Use it for work that has not started:
completed stages recorded in another state directory are not reused by fresh lane
states. Choose the lane count from free memory and cores, and inspect every lane's
retained log and status before claiming the whole workflow finished.

## Common failures

| Symptom | Safe next step |
| --- | --- |
| Missing or invalid session environment variable | Configure the authorized session privately. Do not paste the token into a prompt or issue. |
| Session expired/rejected | Reload a newly issued credential if available. Use explicit reauthentication only when authorized; do not loop indefinitely or assume cookie expiry guarantees API access. |
| Refresh did not rotate the token or extend expiry | This can be a valid reissuance. Read the result fields; do not alter cookie lifetime locally or claim renewal. |
| Handle lookup unavailable/challenged | Check the web extra and Chrome installation, or use an independently verified numeric ID. Do not bypass the challenge or guess identity from display names. |
| Empty catalog | Check the chosen creator and account permissions. Only actual accessible notification history is enumerated. Do not invent missing room IDs. |
| API omitted its replay list / malformed pagination | Treat it as an API/schema failure, not an empty catalog. Add synthetic regression fixtures for investigated changes. |
| Media URL denied or expired | Resolve a fresh URL through the authorized API. Do not edit signatures, expiry parameters, or TLS settings. |
| Completed file missing/changed or output already exists | Stop and verify the file and job metadata. Do not delete records, overwrite outputs, or redownload automatically. |
| Busy recording | Another process may own its stable-ID lock. Inspect the process before retrying; do not unlink a lock to bypass it. |
| Download exceeded byte limit | Review available storage and the per-recording limit before authorizing a larger transfer. A partial file is not a completed recording. |
| Unsupported/encrypted/open-ended HLS | Stop. This tool does not support bypasses for those formats. |
| FFmpeg unavailable or remux failure | Check FFmpeg/ffprobe and local disk capacity. Preserve existing outputs; investigate with synthetic media first. |
| Viewer freezes for ~20 s on opening a long movie | The sampled stack is AVKit's own synchronous timecode inspection (`AVPlayerView availableTimeDisplayStylesInternal` → `AVPlayerController hasReadableTimecodes` → `AVTimecodeController readTimecodes` → `AVAssetReaderTrackOutput copyNextSampleBuffer`) reading the whole video track on the main thread, so the freeze lasts as long as that read takes. Measured on the 86-minute 8 GB delivery: 1.8 s passthrough and no stall in a visible `AVPlayerView` (`edits/work/player-stall.swift`), so a longer freeze means the library volume was slow or contended, not an app defect; do not "fix" it by changing coordinates or trimming the movie. |

Reload the secret file into the parent shell after a standalone session refresh. Child processes cannot change the parent's exported environment. Fresh visible Web login and expired-session recovery must not be assumed to work merely because their mocked tests pass.

## Move local data to a new checkout

There is **no automatic migration CLI command**. Bootstrap provisions software; Git clone/pull does not copy authentication, recordings, or job records.

1. Verify the new checkout and locked environment first. Do not copy `.git`, `.venv`, caches, or regenerated build artifacts from another checkout.
2. Stop related writers or acquire the existing session/job locks. Inventory data and check free space. Never overwrite pre-existing destination data without reconciling it.
3. Securely copy the active token together with its fingerprint-bound metadata, observed candidates, job records, and recordings. Keep directories private (0700) and credentials/metadata 0600. Do not put them in Git, public artifacts, or an untrusted synchronization location.
4. Compare source and destination sizes and cryptographic hashes. Verify copies are independent of source paths, including symlinks. APFS copy-on-write clones can avoid allocating the full data size again on a supported volume; they are not source symlinks or hardlinks and are not off-device backups. Do not assume this facility exists on every filesystem.
5. Completed jobs contain absolute output paths. After independently verifying the copied files, re-register each corresponding output using the existing `replay.jobs.register_completed` API and validate with `already_complete`. Do not register running/failed jobs as complete or create an empty job directory to hide an inconsistency.
6. Validate that token metadata still matches the copied token. Do not reset account-continuity metadata or manufacture a new expiry to make authentication pass.
7. From the destination checkout, use only destination authentication and store paths for an authorized live listing. If requested, perform a bounded transfer check as described in [development.md](development.md), then delete its temporary media.
8. Confirm all completed outputs point into the destination, private data is ignored/untracked, and normal runtime no longer depends on the old directory. Delete the original only with explicit authorization and after verification.

Historical investigation material can be retained separately under `private/legacy-investigation/`. Old scripts, device configurations, and logs may retain historical absolute paths; archiving them does not make those auxiliary environments immediately runnable. Never substitute old experimental credentials for the active credential.

Local migration runbooks and account-specific settings, if present, belong under `private/`; do not copy their contents into public documentation or an agent handoff.

## Workflow failure records

`python -m replay.workflow_diagnostics PLAN --state DIR` runs a workflow exactly like
`python -m replay.workflow` but leaves `DIR/last-failure.json` on failure: the exception chain with
source locations, the redacted message of repository-authored errors and the OS errno. Plan
contents, command arguments and locals are never recorded. Prefer it for new long jobs so a failed
stage points at its private `run.log` instead of leaving only the exception class.

## Record mirror and shared-volume headroom

- `python -m replay.record_mirror DESTINATION` copies the small, unrecoverable per-recording
  records (`edit-config`, completion JSON, transcripts; never `evidence/` or `proxy/`) to a
  different volume, verified by size and never deleting. Current mirror:
  `/Volumes/m.2-ssd/movie/replay-records-backup` (rerun to refresh).
- `disk_budget.require_shared_headroom({path: peak_need})` sums the needs of paths on one
  device so scratch and output on the same SSD share a single free-space check.
- `native_delivery_completion.observe_identity` no longer compares `st_dev` (remounts renumber
  it); size, inode, mtime and ctime still bind the file, and `--verify-content` remains the
  cryptographic check after a copy to another volume.

### Large completed work lives in the external work root, not on extra volumes

Per-folder `replay-cold-*` APFS volumes mounted over `edits/work/<NAME>` were retired on
2026-10-17: macOS remounts them at `/Volumes/<name>` on every SSD reconnect, leaving the
`edits/work` paths empty, and each mount renumbers `st_dev`. Large completed or offloaded work
now lives as a plain directory in the approved external root
`/Volumes/m.2-ssd/movie/replay-work/<NAME>` (the root `scripts/tmux-job.sh` accepts), and
`edits/work/RELOCATED-TO-SSD.tsv` lists each moved folder's old path, new path, file count,
bytes and time. Receipts that still name `edits/work/<NAME>` must be read through that index;
moving between volumes gives files a new inode and ctime, so stat-bound pins recorded before
the move need re-pinning, while content sha256 still verifies.

- `python -m replay.work_roots resolve OLD_PATH...` prints where a recorded path lives now, and
  `python -m replay.work_roots check` fails if a relocated folder is missing or its old path
  reappeared. New code that validates a work directory should call
  `replay.work_roots.within_work` (either root) instead of hard-coding `edits/work`; hash-pinned
  modules keep their `edits/work` checks until their owners re-pin them.
- Do not create new per-folder volumes, bind-like mounts or symlinks; start large jobs in the
  external root directly.
- `native_invocation.identity()` no longer records `device` (decision 2026-10-16, user), so
  pins made after that survive remounts; pins recorded earlier still hold `device`.
- Re-pin (2026-10-17): `python -m replay.receipt_repin LIST --report OUT` re-verifies every
  pinned input of a finished receipt by sha256 and size at its current location (through
  `work_roots.resolve`) and writes `<receipt>.repin.json` with the current stat identity; the
  receipt is never edited, and the only accepted digest changes are the edits approved for
  this work (`native_invocation.py` option A, `native_delivery_completion.py`,
  `disk_budget.py`). Of the 7,541 receipts pinning the old digest, 6,730 were re-pinned. 811
  stay unresolved because an input really differs: 689 are pytest scratch receipts whose test
  media was deleted or mutated by the tests themselves, and 122 pin code that changed later
  (`separation_window_*.py`, `disjoint_wave_queue.py`, `Package.swift`, AudioClockProbe
  sources); on the user's instruction (2026-10-17) both groups were deleted, so no receipt is left
  unresolved. Reports:
  `edits/work/cold-consolidation/repin-report.json` and `repin-report-2.json`. Plans that will run again are re-bound with
  `replay.separation_plan_refresh` or `replay.metal_asr_config`.

## Clip points

The Mac computes clip points (切り抜き) per video by default and the Worker stores them in R2 under
`clips/<movie key>.json` (same key as the excitement cache). Each clip lasts 5-10, 15-30, 35-60 or 90-120 s in
total (algorithm 10; records before it keep 10-30 or 30-90 s) and joins ranges of one stream in one of two stories: climax-first (the peak, then the
lead-up to it) or hook-to-climax (a question or curious opening rising to the peak last). Its first
3 s must be a strong hook (judged by `@cf/cloudflare/clef` for each possible opening; weak ones are
dropped). A clip tells one topic only: the sync adds per-cue content nouns and clean-start hints
(`python -m replay.clip_terms`, the pinned Vibrato dictionary) to `data/<id>.json`, noun cohesion
proposes topic changes that clef confirms, and clef reads every assembled clip alone and rejects
mixed topics (version 5: it also asks whether nothing unrelated is mixed in, whether the clip
stands alone and ends on a punchline, and which utterances stray; strays are cut and the clip is
read again, up to twice; version 6: a clip whose last sentence hangs on a particle (the sync's `closes` hint) is dropped,
version 8: clef reads the 16 best remaining candidates again with the evaluation judge's own rubric,
a logistic model fitted on 191 judged clips turns the answers into the chance the judge calls the clip
good, and only clips at 0.7 or above ship; `@cf/zai-org/glm-5.3-flash` only titles them, one request
per video and none when nothing new ships; version 9: `@cf/cloudflare/clairic` reads the same rubric as
1-5 distributions plus a punchline span, and its means and no-punchline chance join the same logistic
model, falling back to the clef-only fit when clairic fails. Every prompt comes from the
`src/prompts.ts` catalog (Japanese and English side by side, Japanese sent, byte-identical to the
version 9 requests), an identical clef request within one generation reuses its first answer, a region whose climax request
holds no opening scoring 1.8 or more is not asked the rest, clef-flash plus clairic screen out gate
candidates below 0.2 (none of the 44 clips clef would ship on 191 judged clips fall below), and each
video logs a `clipsUsage` line with calls and input tokens per model). clef answers a repeated request
identically but a question differently beside other questions, so shortening the wording or splitting a
region's questions changes the clips; measure good clips per video with `bun run clips:eval` before
changing either. Range edges sit on sentence boundaries, and a climax that stops
mid-story is carried on to the unit that settles it. Clips of one video never overlap or share a start or end. Both viewers loop a clip by
default (or play it once) and list each clip's seconds, story, ranges and a title and summary from
`@cf/zai-org/glm-5.3-flash`. The sync needs the repository's `uv` environment for the noun step. The only Cloudflare model used is clairic; the
Worker has no AI binding, an uploaded `data/<id>.json` only updates the video's movie-key pointer,
opening a video without clips reads `missing`, and `POST /api/clips/<id>/reload` answers 410
(recompute with the Mac viewer's 切り抜きを再計算, which runs `bun run clips:mac -- --force <id>`). The
recording pipeline's `clips` step runs `bun run clips:mac` (one machine-wide, `clips-mac.lock`): it
starts `python -m replay.clip_models` (clef-OptiQ-4bit, clef-flash and LFM3-1.7B for titles, from
`edits/models/`; `uv run --isolated --locked --extra clips`, about 27 GB; the offline judges' Bonsai and
Laya load only with `--judges`) unless one already answers on 8791, computes
only videos with no record or changed data, stores through the bearer `PUT`, and stops the server.
If the step fails with "Only N% of memory is free", wait for other model jobs to finish and retry;
it never falls back to Cloudflare. TranscriptViewer reads them with
`CLIPS_API_TOKEN` from `web-viewer/secrets.json` and the first `VIEWER_DOMAIN`; 切り抜きを再計算 in
either viewer recomputes. `bun run clips:eval` (in `web-viewer/`) measures accuracy offline with
the shipping code, a rule check and a separately calibrated judge model; run it on held-out videos
before bumping `ALGORITHM`. Details: [web-viewer/README.md](../web-viewer/README.md#切り抜き).

### Full-screen two-character clips

`replay.face_columns_clip` (user 2026-11-14): a short
vertical clip that shows both characters filling the 9:16 screen, each in a full-height column.
Every frame must show both characters and both faces; speaker-follow and top/bottom splits are
not wanted. The config is `edits/<clip folder>/face-columns.json` (fields in the module
docstring). `faces CONFIG NATIVE` samples Vision faces in the ranges. `picture CONFIG` writes the
movie into its own deliveries folder in resumable parts. `plan CONFIG` writes a caption plan beside
it, with an SRT, the speakers and default caption edits; caption edits the Viewer has already
saved are kept. Each title shows with its speaker's icon (`iconSpans`): a lone title ends at
`captionBottom`, titles that meet keep the plan's row order, and a title moves above the faces
sampled in its time when they lie under it and there is room (user, 2026-11-14). The two 580 px columns overlap by 80 px, and the right one
fades in across the overlap, as the delivery's panels do. Each window pans so that every face it
saw stays in the clear part of its column. Vision misses some faces (a cap or a profile), so look
at those frames yourself.

The windows are upscaled by AI, not stretched (user, 2026-11-14): `replay.face_columns_sr`
runs Real-ESRGAN realesr-animevideov3 on the Neural Engine (a Core ML program built from the
pinned weights, row tiles with the network's 18-row reach, the resize inside, in its own process
because Core ML's predict keeps the GIL) and on the GPU (PyTorch MPS, channels-last, then two
Metal kernels for the pixel shuffle, residual and resize) at once, each engine taking the next frame, and pipes the joined canvases into
libx264 (crf 16, preset medium). It needs `edits/.venv-face-sr`:
`UV_PROJECT_ENVIRONMENT="$PWD/edits/.venv-face-sr" uv sync --locked --no-dev --no-install-project
--extra coreml-extraction --extra ctc-alignment`. `--engines ane` or `gpu` on the module runs one
engine only, for timing.

Another machine can make parts at the same time (user, 2026-11-14): set `REPLAY_REMOTE_SSH` to an
ssh host (Windows with a ROCm-capable Radeon; `my-win` here) before `picture`. Prepare the host once with
`scripts/remote-sr-setup.ps1` (see its header): everything goes under
`%USERPROFILE%\replay-offload`, user scope, no admin. This Mac makes parts from the front and the
host from the back (`replay.face_columns_remote`) until they meet; a `part-NNNN.remote` file marks
a part the host has. This Mac still decodes and crops every frame and sends the windows over ssh,
because x86 FFmpeg converts YUV to RGB 0.7 levels darker on average. The host runs the network
in PyTorch on ROCm (`--engines rocm`, half-precision network as on this Mac's GPU; DirectML is never
used) and encodes with the
same libx264 arguments. Each part is checked (codec, level, time base, frame count) before the
join copies it. A host that is unset, does not answer, or fails leaves its parts to this Mac.
Every part ends with `release` on the host (user, 2026-11-15: 不要になったら my-win 側で解放):
whatever still runs for that part there is ended by its job's name (never another process) and
its staged files are deleted, so a part that was made, refused or given up leaves no Python or
FFmpeg holding the Radeon. The host check asks for the ROCm venv `backends\rocm\venv`, the same
paths the part's command runs. On
Wi-Fi the ssh stream carries about 47 MB/s, about 20 windows a second, which is about what the
Radeon makes. To help a `picture` that is already running, run `python -m replay.face_columns_clip
remote CONFIG` with the variable set.

Upscaling and cleanup share the GPUs through leases (user, 2026-11-14: アップスケールと字幕除去を
効率よく協調). Each local part holds one `edits/work/gpu-leases` slot (job `face-columns`, under
the config's folder name) while it is upscaled, the same slots cleanup chunks take, and waits like
any job outside a pipeline: behind every queued recording, because cleanup is on their critical
path. A host is one more GPU with one slot, `edits/work/remote-<host>` (made with `{"capacity":
1}`, since one stream already saturates it); the host takes it for one part at a time and stops
waiting once nothing is left for it. While cleanup holds this Mac's GPU, the parts here wait and
the host keeps taking parts from the back, so the work moves to it without a planner.
`gpu_orchestra` knows `face-columns` (weight 0.5, an estimate) but stays as `settings.json` sets
it.

Cleanup chunks use the same host (user, 2026-11-14: 字幕除去も my-win で). With
`REPLAY_REMOTE_SSH` set for `source_clean_run run` and an `sttn` recording, a chunk admitted on
memory that finds no free lease here takes the host's slot instead and runs with
`REPLAY_STTN_REMOTE=<host>`: its STTN refill runs on the host (`replay.sttn_remote`, PyTorch
on ROCm, float32; DirectML is never used, user 2026-11-14), everything else (decode, detector,
OCR, audit, encode) here. ROCm on the RX 6900 XT has no fast dilated convolution, so the host runs
the dilation-2 convolution as an undilated one over four polyphase sub-images and splits the
attention scores into 64-row blocks; both are exact rewrites. The first chunk that fails there
keeps the rest of the run here (its retry runs here). The receipt's `sttnCompute` names the
remote compute (`torch-rocm-fp32-undilated-splitk64-<digest>`), so remote and local chunks never
pass for each other. Prepare the host once with the ROCm environment
(`scripts/remote-sr-setup.ps1`), then
`python -m replay.sttn_remote push my-win <checkpoint folder>`, which copies this module,
`architecture.py` and `sttn.pth`; the host's copies are checked by digest at every chunk. MIOpen
compiles each new tile shape once (6–11 s) into `backends\rocm\cache\miopen`.
Measured 2026-11-14: one 240-frame h240 tile is 6.47 s of compute on the host, 51.4 dB from this
Mac's fill (largest difference 33 levels).

## BGM library

BGM is kept apart from TikTok/YouTube replays in `<library>/<video id>/`, where `<library>` is the
`root` of ignored `edits/bgm-library.json` (`{"version": 1, "root": "/Volumes/m.2-ssd/movie/bgm-library"}`;
the Viewer and `replay.bgm_library` both read it, an unmounted volume is reported and never
recreated) or, without it, `edits/bgm-library`:
`<title> [<id>].m4a` (title, channel and artwork embedded, ready to drag into Final Cut Pro or
Logic Pro), `<title> [<id>].jpg` and an allowlisted `track.json` (title, channel, channel URL,
watch URL, duration, upload time; never signed media URLs). Save tracks with
`python -m replay.bgm_library add URL [URL ...]`; only canonical watch URLs are accepted, audio
only is downloaded (no video, no cookies), and a track appears only after its audio decodes.
The audio is YouTube's best stream (`-f ba`, usually Opus ~160k at 48 kHz) decoded once into
24-bit Apple Lossless, so no second lossy generation is added (about 375 MB per 30 min). Do not
let yt-dlp convert it (`-x --audio-format alac` produced AAC). An existing track is reported as
`present`; `--replace` re-downloads it and swaps it in only once the new one decodes. TranscriptViewer opens
the library in its own **BGM** window (toolbar or ⌘B): search title/channel, play audio with the
thumbnail shown, open the YouTube page, Reveal Finder, copy the path, or save a new URL.
`storage_disposition` always keeps `bgm-library`.

The BGM window's **デフォルトに設定** picks the BGM for videos without their own. Under the player
a searchable chooser (artwork, デフォルト, BGMなし, every track) sets one video's BGM; it starts and
pauses with the video, loops, and stays at 1.0x. 手動 is a fixed volume; 自動 keeps the BGM at the
chosen offset (default −22 dB) below the video's level at the playhead (±5 s power mean, pauses
under −50 dBFS held). The Viewer never decodes audio for this: the video's per-second levels are
`edits/excitement-cache/levels-<movie key>.json` (written by `replay.excitement catalog` or
`python -m replay.excitement levels MOVIE...`; the key is size plus first/last MiB, so moved or
offloaded copies match) and the BGM's level is `track.json` `loudness` (written on `add`/`add-loop`;
backfill with `python -m replay.bgm_library loudness`). Missing levels are assumed
(−20 dBFS talk, −10 dBFS BGM) without a separate "no data" note. Both modes follow the video's own
volume and mute. The choice and volume are saved per recording ID (else movie file name) in the
app's preferences, not in `edits/`. **BGMを止める** pauses the BGM for every video without changing
any video's choice or volume; **再開** continues the track where it stopped. The stop lasts until
resumed or the app quits (it is not saved). While the chooser is open, ↑/↓ step through its list
and play the BGM at each step. The timeline under the player draws the video's volume levels and
the speech-recognition density (characters per second); clicking it seeks.

### Clips that loop with their BGM

書き出し joins ranges in the order listed, so a clip can start after a sentence and end with it: list
the later part first, and let the last range end where the first starts, in a pause. **BGMをループで入れる**
mixes the video's BGM into the MP4 at the constant gain 自動 would use over the ranges
(`CaptionExportMusic`). The BGM's part is chosen by comparing log-band spectra a loop's length apart
(`MusicLoopFit`), allowing a 2.5 % pitch-preserving stretch; the end of the rendered BGM folds over
its first 2 s with equal power, so its last sample runs on into its first. The speech is untouched
except 15 ms fades at joins of separate ranges. With BGM, each cut moves to the quietest frame nearby
(`LoopBoundary`: 0.5 s at the wrap, 0.25 s at joins), so ranges need not be marked exactly in a pause.
A title on screen in a range where none of its graphemes is spoken is not drawn there and the report
names it in `speechlessTitles`; the clip's `.srt` leaves out a cue with under half inside. The export
measures its own seam: `loopAudio` in the report, the status line in the Viewer, and
`caption-burn check-loop MOVIE` for any finished file (exit 1 with `problems`: length off the video,
a click, a hole, a level jump, a cut through speech, an abrupt change of spectrum). For eligible
canonical `-review` movies, the save panel suggests `<recording>-loop-<start second>/delivery/`,
where the library lists the clip. Every export writes an `.srt`; BGM exports additionally write
`.bgm.json` (so the Viewer does not add BGM again) and `.export-ranges.json` beside the source to
restore the ranges when that video is reopened. `caption-burn --range ... --music FILE
--music-gain-db DB` makes the same MP4 without the side files.
L in the Viewer loops by seeking, which is not gapless. For a clip with BGM the ∞ button beside it
opens a separate player (`AVPlayerLooper`) that repeats the file with no seek.

### A BGM that loops in musical time

`python -m replay.music_loop MUSIC SECONDS OUTPUT.wav [--from S --to E] [--report REPORT.json]` fits
music to a movie of SECONDS as a loop that runs from its end back into its start (user,
2026-11-08: the spectral fit of the Viewer export still sounded off at the seam). It analyses the
music in musical time: tempo and beats (onset strength, autocorrelation, dynamic-programming beat
tracking), bars (four beats, the downbeat where the bass is), and each bar's chroma, 24-band
spectrum and loudness. It picks whole bars within 4 % of the length, never across quiet bars, whose
following bar (what the end ran into) is most like the first and whose preceding bar is most like
the last. Those bars and the next are stretched together by Rubber Band (R3, pitch kept), and the
next bar folds over the start for one beat with gains that keep the level for the two bars'
correlation. The report gives the tempo, the bars chosen, the stretch, the seam scores and the
rendered wrap: beat spacing against the grid, the level step beside the music's own step at that
point, and the sample jump. Analyse a few minutes of a long track (`--from 0 --to 360`): the
spectrum of a 30-minute loop takes gigabytes. Clip 1103-3084's BGM: t__ULrIUydE, 78.4 BPM, bars
91-110 (277.97-339.10 s) stretched 0.996, chroma 0.95, wrap beat error 19 ms, level step -2.0 dB
against the music's own -2.1 dB. The burned clip mixes it at the Viewer's automatic gain (the voice's
audible level -12 dB against the track's `loudness`) and carries `.bgm.json` so the Viewer adds none.
`python -m replay.burned_clip CLIP --music TRACK` does all of this for a clip's burned delivery and
has Compressor encode it to MP4; `--music-silence START END` (repeatable) drops the BGM exactly to
zero between those seconds, fading out over the `--music-fade` seconds before START and in again
after END (default 2.5 s), leaving the voice untouched. A clean clip never holds the BGM (see
[the caption plan](caption-plan.md#a-clips-burned-delivery-always-compressors-mp4)).

### Ending on a drawn-out last vowel

`python -m replay.ending_fade MOVIE OUTPUT [--vowel START END] [--hold 0.55] [--plan PLAN]` ends
any movie on its last vowel drawn out while it fades (user, 2026-11-08, clip 1056's 「…なのに」).

- **Grains.** The vowel's pitch periods are marked back from the end of its last voiced stretch,
  each on the same peak. The last full-level period ends the vowel. The periods before it whose band
  levels stay within 3 dB of its own are the grains. `--vowel`, in seconds, takes the periods
  inside instead.
- **Synthesis.** The grains are laid end to end (TD-PSOLA): in a seeded random order, a period
  apart, with the period lengthening by 1.5 semitones over the hold and 0.5 % jitter.
- **Fade.** The level falls linearly in dB from the join to -45 dB, then to silence in 20 ms. What
  followed the vowel goes.
- **Picture and captions.** The picture holds its last frame for the time added. The caption plan
  beside the movie (or `--plan`) keeps its last page to the new end, with the SRT made from it.
- **Input.** Give it the movie's unfaded sound: a fade already applied stays.

Rubber Band's R3 drew the last 40 ms out about 20 times. On clip 1056 that window held ん turning
into い, and the result sounded frozen and wrong. Its raised-cosine fade stayed within 2 dB for 0.4
s, which read as no fade at all (user: 「フェードアウトしていない」「伸ばし方も不自然」).

Check a result by measurement:

- the level per 50 ms falls throughout;
- f0 starts at the voice's own;
- the >1.5 kHz ratio stays within 2 dB of the grains';
- the jump at the join is no larger than the vowel's own.

When measuring, decode stereo and average the channels: ffmpeg's `-ac 1` sums them at √2, which
shows as a false 3 dB step.

### Looping BGM from a talk stream

When a stream's BGM is a loop under continuous talk, rebuild it from the separation residual
instead of downloading anything. `python -m replay.bgm_loop residual OUT.wav --part MIX VOCALS
... --keep-seconds S` joins mix minus the separated vocals with exactly the decoded parts and
grid the separation used (verify each part's decode hash against its `sourceSHA256`).
`python -m replay.bgm_loop extract RESIDUAL VOCALS OUT.wav RECEIPT.json --repeats N` measures
the period by autocorrelation, aligns every repetition per 10 s segment (decoding joins and
clock drift included), rebuilds each 1 s block by a spectral median taken per frame over only
the copies in which nobody speaks at that moment (under speech the separation also strips parts
of the music, identically in every talked-over copy) and tiles N seamless periods. Frames with
fewer than three speech-free copies (`fewSpeechFreeBlockSeconds`) take, per frequency bin, the
third of the copies (3-8) with the least vocal-stem magnitude in that bin, because the separation
strips music only where it hears voice; on a held-out speech-free phase rebuilt from talked-over
copies only this cut the 2-16 kHz error by about 1 dB versus the quietest three copies broadband.
The receipt lists `uncleanBlockSeconds` (no two copies agree) and `singleCopyBlockSeconds` (no
median possible); check the result by
separating one period again and comparing its vocal energy with a raw repetition. When the
period holds a silence (a song that ends and is played again), the output starts at the attack
after it (`songStartFrame`); `python -m replay.bgm_loop retile MASTER.wav OUT.wav --repeats N`
re-tiles an exact one-period master the same way. A BGM mixed under talk is quiet: both commands
scale the period once in floating point so its 4x-oversampled true peak meets `--peak-db`
(default -1 dBFS, receipt `gainDB`). Decode the mix parts with `-c:a pcm_s32le`; the residual and
output are 32-bit float WAV (RF64 once past 4 GiB, as a multi-hour residual is), so the gain
amplifies no rounding noise (scaling a saved 16-bit master would). Publish it with
`python -m replay.bgm_library add-loop URL OUT.wav [--replace]`, which fetches only metadata and
the thumbnail and encodes 24-bit Apple Lossless (sample-exact length, so the file wraps gaplessly;
the Viewer's restart at the end of the item is not guaranteed gapless); `--replace` swaps an existing track only after the new one is staged and decodes.
The track is marked `loop` and the Viewer restarts it at its end.

## Jingle library

Jingles (short title-card movies with audio) are kept apart from replays and BGM in ignored
`edits/jingle-library/<id>/`: `<id>.mp4` (an unchanged copy), `<id>.jpg` (the middle frame) and
`jingle.json` (title, duration, width, height, sha256, source path). The ID is the first 12 hex
digits of the movie's SHA-256, so re-importing a file reports `present`. Import a local
`.mp4`/`.mov`/`.m4v` with `python -m replay.jingle_library add FILE [--title TITLE]`; it needs one
video and an audio stream and appears only after every stream decodes. `list` prints each record
as a JSON line. URLs are not accepted. TranscriptViewer lists the library in its **Jingle** window
(sidebar ジングル or ⌘J): thumbnail, title, length and size, in-place preview, Reveal Finder and
Copy Path. Inserting a jingle into a clip is not a Viewer feature. `storage_disposition` always
keeps `jingle-library`.

## Cut a clip from a delivery

`python -m replay.clip build` cuts one clip out of a finished delivery movie and carries everything
the viewers draw onto the clip's clock. Nothing is burned into the movie.

```bash
uv run python -m replay.clip build DELIVERY-MOVIE \
  00:08:54.075-00:09:02.057 00:08:06.093-00:08:13.975 00:08:17.223-00:09:53.639 \
  --out EDITS-DELIVERIES/<clip>/delivery \
  --stand-in ~/Downloads/stand-in.png --stand-in-window 00:09:00.167-00:09:39.045 \
  --countdown three.png two.png one.png --countdown-window 00:08:56.700-00:08:59.748
```

- Ranges and windows are delivery times. Each join fades to black (`--dip`, 0.5 s), holds the screen off for 1 s, then fades in.
- Beside `<movie stem>-clip.mp4` it writes `.captions.json` (the delivery plan's titles and icon
  spans moved onto the clip), `.caption-edits.json` (stand-in windows and countdown), `.srt`, the
  images those files name, and `.clip.json` with the ranges so the clip can be rebuilt exactly.
- Rebuild by reading `.clip.json` and running the same command again; never re-derive ranges by hand.
- The human title corrections are baked into the clip plan, so the clip edits keep empty
  `titles`/`added`: repeating them would apply twice on load and refuse the whole plan.
  Icon spans follow the native run rule (`CaptionEdits.spans`), keeping the delivery's boxes.
- Verify with `edits/work/massage-clip-verify/check_clip.py` (exit 0 means the clip's
  titles, icons, layout, subtitles and frames match the original delivery).
- The clip folder needs a movie named `..._JST_<folder name>-review.mp4` (or `<folder name>.mp4`) for
  the viewers to list it.
