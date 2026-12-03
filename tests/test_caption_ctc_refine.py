"""Refinement must change timing granularity only, never recognized text."""

import json
import math
import stat
import threading
from pathlib import Path

import pytest

from replay import caption_ctc_refine, speech_onsets
from replay.caption_ctc_refine import ALIGNER_MODEL, ALIGNER_PYTHON, refine
from replay.caption_timing import SpokenToken, lexical_token_sources
from replay.core import ReplayError

RATE = 30


def _checkout(root: Path, script: str | None = None) -> Path:
    (root / ALIGNER_MODEL).mkdir(parents=True)
    interpreter = root / ALIGNER_PYTHON
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("#!/bin/sh\n" + (script or 'cp "$4" "$6"') + "\n", encoding="utf-8")
    interpreter.chmod(interpreter.stat().st_mode | stat.S_IEXEC)
    return root


def _prepared(root: Path, text: str = "キツアイビジモキー。") -> tuple[Path, list[object]]:
    """One segment of 300 frames holding a single over-budget recognition token."""
    directory = root / "recognition-inputs"
    directory.mkdir()
    entries: list[object] = [
        {
            "segment": 1,
            "offsetFrame": 0,
            "frames": 300,
            "jobs": [1],
        }
    ]
    (directory / "segments.json").write_text(
        json.dumps({"version": 1, "segments": entries}), encoding="utf-8"
    )
    (directory / "tokens-0001.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clock": "output",
                "tokens": [{"text": text, "start": 1.0, "end": 2.5, "utterance": "asr-1"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return directory, entries


def _audio(root: Path) -> Path:
    audio = root / "tempo" / "candidate.wav"
    audio.parent.mkdir()
    audio.write_bytes(b"RIFF")
    return audio


def _characters(directory: Path, text: str) -> None:
    """A stand-in CTC result: one measured token per character."""
    tokens = [
        {"text": character, "start": 1.0 + index * 0.1, "end": 1.1 + index * 0.1}
        for index, character in enumerate(text)
    ]
    (directory / "refined.json").write_text(
        json.dumps({"version": 1, "tokens": tokens}, ensure_ascii=False), encoding="utf-8"
    )


def test_refine_splits_over_budget_token_into_measured_characters(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path / "checkout")
    directory, entries = _prepared(tmp_path)
    audio = _audio(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    _characters(scratch, "キツアイビジモキー。")

    refined = refine(directory, entries, RATE, audio, scratch, checkout=checkout)

    assert refined is not None
    window = refined[1]
    assert "".join(token.text for token in window) == "キツアイビジモキー。"
    assert len(window) == 10
    assert all(token.start < token.end for token in window)
    assert [token.start for token in window] == sorted(token.start for token in window)
    # Each measured onset stays its own unit, so the planner cannot re-merge them.
    assert len({token.utterance for token in window}) == 10


def test_refine_refuses_substituted_text(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path / "checkout")
    directory, entries = _prepared(tmp_path)
    audio = _audio(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    _characters(scratch, "キツアイビジモキヤ。")

    assert refine(directory, entries, RATE, audio, scratch, checkout=checkout) is None


def test_refine_runs_the_pinned_aligner_once(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path / "checkout")
    directory, entries = _prepared(tmp_path, "アイウ。")
    audio = _audio(tmp_path)
    scratch = tmp_path / "scratch"

    refined = refine(directory, entries, RATE, audio, scratch, checkout=checkout)

    assert refined is not None
    assert [token.text for token in refined[1]] == ["アイウ。"]
    assert (scratch / caption_ctc_refine.SOURCE_NAME).is_file()
    assert (scratch / caption_ctc_refine.REFINED_NAME).is_file()
    # A cached result is reused rather than re-aligned.
    assert refine(directory, entries, RATE, audio, scratch, checkout=checkout) is not None


def test_aligner_input_satisfies_the_speech_token_contract(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path / "checkout")
    directory, entries = _prepared(tmp_path, "アイウ。")
    audio = _audio(tmp_path)
    scratch = tmp_path / "scratch"

    refine(directory, entries, RATE, audio, scratch, checkout=checkout)

    # The pinned aligner reads this document with speech_onsets.read_tokens, and a
    # document it rejects makes every refinement fail silently into the old refusal.
    document = json.loads((scratch / caption_ctc_refine.SOURCE_NAME).read_text(encoding="utf-8"))
    assert [token.text for token in speech_onsets.read_tokens(document)] == ["アイウ。"]


def test_refine_returns_none_when_the_aligner_fails(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path / "checkout", "exit 1")
    directory, entries = _prepared(tmp_path)
    audio = _audio(tmp_path)

    assert refine(directory, entries, RATE, audio, tmp_path / "scratch", checkout=checkout) is None


def test_refine_returns_none_without_an_aligner_or_audio(tmp_path: Path) -> None:
    directory, entries = _prepared(tmp_path)
    audio = _audio(tmp_path)

    bare = tmp_path / "bare"
    bare.mkdir()
    assert refine(directory, entries, RATE, audio, tmp_path / "scratch", checkout=bare) is None

    checkout = _checkout(tmp_path / "checkout")
    assert (
        refine(
            directory, entries, RATE, tmp_path / "missing.wav", tmp_path / "s2", checkout=checkout
        )
        is None
    )


def test_refine_keeps_only_fully_text_identical_segments(tmp_path: Path) -> None:
    """Malformed aligner times are refused, never repaired into plausible ones."""
    checkout = _checkout(tmp_path / "checkout")
    directory, entries = _prepared(tmp_path, "アイ")
    audio = _audio(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    # A negative onset cannot be a measured time; the whole result is refused.
    (scratch / "refined.json").write_text(
        json.dumps(
            {
                "version": 1,
                "tokens": [
                    {"text": "ア", "start": -0.2, "end": 0.1},
                    {"text": "イ", "start": 0.1, "end": 0.4},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    assert refine(directory, entries, RATE, audio, scratch, checkout=checkout) is None


def test_refined_tokens_are_valid_speech_tokens(tmp_path: Path) -> None:
    """A zero-length or negative window must never reach the planner."""
    refined = caption_ctc_refine._split(
        [("ア", 0.0, 0.5), ("イ", 0.5, 1.0)],
        [SpokenToken("アイ", 0.0, 1.0, "asr-1")],
        [{"segment": 1, "offsetFrame": 0, "frames": 300}],
        RATE,
    )

    assert refined is not None
    assert [token.text for token in refined[1]] == ["ア", "イ"]


def test_refined_tokens_never_repeat_an_onset() -> None:
    """Frame-quantized characters share one instant; the planner refuses ambiguous onsets."""
    refined = caption_ctc_refine._split(
        [("ア", 0.0, 0.5), ("イ", 0.0, 0.5), ("ウ", 0.5, 1.0)],
        [SpokenToken("アイウ", 0.0, 1.0, "asr-1")],
        [{"segment": 1, "offsetFrame": 0, "frames": 300}],
        RATE,
    )

    assert refined is not None
    tokens = refined[1]
    assert "".join(token.text for token in tokens) == "アイウ"
    assert [token.start for token in tokens] == [0.0, 0.5]
    # The same contract paging enforces on the refined stream, not a local convention.
    assert [word.text for word in lexical_token_sources(tokens)[0]] == ["アイ", "ウ"]


def test_refined_onsets_increase_across_a_segment_boundary() -> None:
    """Refined spans can overlap a boundary; a caption may not begin before its predecessor."""
    refined = caption_ctc_refine._split(
        [("ア", 2.7, 3.0), ("イ", 2.6, 3.5)],
        [SpokenToken("ア", 0.0, 3.0, "asr-1"), SpokenToken("イ", 3.1, 4.0, "asr-2")],
        [
            {"segment": 1, "offsetFrame": 0, "frames": 90},
            {"segment": 2, "offsetFrame": 75, "frames": 75},
        ],
        RATE,
    )

    assert refined is not None
    # Each segment keeps its own local clock, so the invariant is on global time.
    globals_ = [
        offset + token.start
        for offset, number in ((0.0, 1), (75 / RATE, 2))
        for token in refined[number]
    ]
    assert globals_ == sorted(globals_)
    assert len(set(globals_)) == len(globals_)
    assert "".join(token.text for number in sorted(refined) for token in refined[number]) == "アイ"


def test_refined_onsets_keep_a_display_frame_inside_the_segment() -> None:
    """An onset in the segment's last frame can never be shown, so it joins the previous one."""
    duration = 300 / RATE
    refined = caption_ctc_refine._split(
        [("ア", 0.0, 1.0), ("イ", duration - 0.001, duration)],
        [SpokenToken("アイ", 0.0, duration, "asr-1")],
        [{"segment": 1, "offsetFrame": 0, "frames": 300}],
        RATE,
    )

    assert refined is not None
    tokens = refined[1]
    assert "".join(token.text for token in tokens) == "アイ"
    # The contract fcp_measured.ensure_display_frames enforces, not a local convention.
    assert all(math.ceil(token.start * RATE) / RATE < duration for token in tokens)


def test_refine_reuses_an_alignment_a_concurrent_run_published(tmp_path: Path) -> None:
    """A lost publication race must not discard the alignment that did get published."""
    published = (
        'printf \'%s\' \'{"version": 1, "tokens": ['
        '{"text": "ア", "start": 1.0, "end": 1.7}, '
        '{"text": "イ", "start": 1.7, "end": 2.5}]}\' > "$6"; exit 1'
    )
    checkout = _checkout(tmp_path / "checkout", published)
    directory, entries = _prepared(tmp_path, "アイ")
    audio = _audio(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    refined = refine(directory, entries, RATE, audio, scratch, checkout=checkout)

    assert refined is not None
    assert [token.text for token in refined[1]] == ["ア", "イ"]


def test_concurrent_refines_run_the_aligner_once(tmp_path: Path) -> None:
    """Workers share the refine scratch, so a peer's alignment is reused, not repeated."""
    runs = tmp_path / "runs"
    checkout = _checkout(tmp_path / "checkout", f'sleep 0.3; printf x >> "{runs}"; cp "$4" "$6"')
    directory, entries = _prepared(tmp_path, "アイ")
    audio = _audio(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    refined: list[object] = []

    def run() -> None:
        refined.append(refine(directory, entries, RATE, audio, scratch, checkout=checkout))

    threads = [threading.Thread(target=run) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # One alignment for the whole scratch: the other workers reused it.
    assert runs.read_text(encoding="utf-8") == "x"
    assert all(result is not None for result in refined)


def test_stream_reads_the_prepared_job_token_file(tmp_path: Path) -> None:
    directory, _ = _prepared(tmp_path)

    assert [token.text for token in caption_ctc_refine._stream(directory, RATE)] == [
        "キツアイビジモキー。"
    ]


def test_refine_rejects_a_corrupt_segment_index(tmp_path: Path) -> None:
    directory = tmp_path / "recognition-inputs"
    directory.mkdir()
    (directory / "segments.json").write_text(json.dumps({"version": 1}), encoding="utf-8")

    with pytest.raises(ReplayError, match="segment index"):
        caption_ctc_refine._stream(directory, RATE)


def test_an_alignment_from_other_aligner_code_is_not_reused(tmp_path: Path) -> None:
    """A changed aligner invalidates a published alignment instead of trusting its times."""
    target, stamp = tmp_path / "refined.json", tmp_path / "aligner-code.txt"
    assert not caption_ctc_refine._stale(target, stamp, "code-a")

    target.write_text("{}", encoding="utf-8")
    assert caption_ctc_refine._stale(target, stamp, "code-a")

    stamp.write_text("code-a\n", encoding="utf-8")
    assert not caption_ctc_refine._stale(target, stamp, "code-a")
    assert caption_ctc_refine._stale(target, stamp, "code-b")
