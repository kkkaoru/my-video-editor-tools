# Mirrored text repair (one-off tool, kept for similar videos)

Some streams show game text mirrored left to right (first seen on replay-7706843730221402886,
2026-11-11: a cooking game's animated captions and combo counters drawn over a mirrored camera).
This tool finds that text and flips each line back in place. It is not part of the pipeline.

How it works:

1. `ocr.swift`: Apple Vision OCR (ja-JP, accurate) of PNGs, one JSON line per image.
   Build: `swiftc -O scripts/mirrored-text/ocr.swift -o scripts/mirrored-text/ocr`.
2. `detect.py`: a line is mirrored when Vision reads it confidently only on the horizontally
   flipped frame (>= 2 Japanese characters, or a short confident counter such as `32連`) and no
   confident line sits at the same place in the unflipped frame (HUD text stays put).
3. `mirror.py`: groups 4 fps samples into spans (two confident reads, or one confident read and
   three shared characters), then OCRs every frame of each span (animated text slides) and, per
   line rectangle merged over nearby frames, masks the letters (warm fill grown by its outline;
   the dark outline itself where it holds letter fill), inpaints the background (OpenCV Telea) and
   pastes the letters flipped about the line's centre.

Usage (paths under `edits/work/`):

```sh
# sample OCR: write <dir>/o/%05d.png and <dir>/f/%05d.png (hflip) at 4 fps, OCR them into
# <dir>/o.jsonl and <dir>/f.jsonl with ./ocr, then:
.venv/bin/python -I scripts/mirrored-text/mirror.py DIR START_SECONDS 4                # list spans
.venv/bin/python -I scripts/mirrored-text/mirror.py DIR START 4 SOURCE.mp4 CLIP_START CLIP_SECONDS OUT.mp4 one|sbs
```

Whole video (second version, used for the 2026-11-12 delivery of replay-7706843730221402886):

4. `mirror2.py`: the background under the mirrored letters is filled by the repository's pinned
   STTN (`edits/models/sttn-det/...`), and only pixels standing off that background are flipped
   back, so clothes and floor around a letter stay put.
5. `apply.py FULL_DIR SOURCE OUTPUT`: every span in `FULL_DIR/seg-<start>` (300 s probes, 4 fps
   `o.jsonl`/`f.jsonl` as above) in pieces of 9000 frames, re-encoded once (libx264 crf 14).
   Finished pieces are kept and skipped on a rerun. 1 to 4 workers run at once, chosen from free
   memory and each worker's measured peak (up to about 23 GB on long windows). The GPU is used
   by one worker at a time.
   Run it detached through `run-guarded.sh`, which stops everything under 30% free memory:
   `scripts/tmux-job.sh WORK NAME scripts/mirrored-text/run-guarded.sh FULL_DIR SOURCE OUT.mp4`.
6. `check.py`: OCR readability check of a before/after clip (the repaired text must read as
   the flipped source does).

Before replacing a delivery, check the output in this order:
- Fully decode it.
- Check its duration and frame count against the source.
- OCR sample frames of the repaired windows, and look at them yourself.

Known limits: thresholds were tuned on one game's text style (orange, yellow and cream fills with
a dark brown outline); a faint grey patch can remain where the inpainted background is large.
