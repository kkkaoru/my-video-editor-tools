"""Stages of a cover video: ``python -m replay.cover_song <stage> --config CONFIG.json``."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from replay.core import ReplayError
from replay.cover_align import align, analyze, separate
from replay.cover_captions import captions, transcribe
from replay.cover_check import check
from replay.cover_config import CoverConfig, load_cover_config
from replay.cover_harness import run_harness
from replay.cover_mix import mix, section
from replay.cover_tune import tune
from replay.cover_verify import verify
from replay.cover_video import render

STAGES: Mapping[str, Callable[[CoverConfig], None]] = {
    "separate": separate,
    "analyze": analyze,
    "align": align,
    "tune": tune,
    "section": section,
    "mix": mix,
    "transcribe": transcribe,
    "captions": captions,
    "render": render,
    "verify": verify,
    "check": check,
}
HARNESS = "harness"


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=sorted([*STAGES, HARNESS]))
    parser.add_argument("--config", required=True, type=Path)
    options = parser.parse_args(arguments)
    try:
        if options.stage == HARNESS:
            run_harness(options.config, stages=STAGES)
        else:
            STAGES[options.stage](load_cover_config(options.config))
    except ReplayError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
