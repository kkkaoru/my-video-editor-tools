"""Refinement must change timing granularity only, never recognized text."""

import json
import math
import stat
import threading
from pathlib import Path

import pytest

from replay import caption_ctc_refine, speech_onsets
from replay.caption_ctc_refine import ALIGNER_CODE, ALIGNER_MODEL, ALIGNER_PYTHON, refine
from replay.caption_timing import SpokenToken, lexical_token_sources
from replay.core import ReplayError

RATE = 30


def _checkout(root: Path, script: str | None = None) -> Path:
    (root / ALIGNER_MODEL).mkdir(parents=True)
    # The aligner step digests this module from the checkout it runs against.
    code = root / ALIGNER_CODE
    code.parent.mkdir(parents=True)
    code.write_text("", encoding="utf-8")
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


def _characters(directory: Path, text: str) -> Path:
    """A stand-in CTC result: one measured token per character, for the fake aligner."""
    tokens = [
        {"text": character, "start": 1.0 + index * 0.1, "end": 1.1 + index * 0.1}
        for index, character in enumerate(text)
    ]
    seed = directory / "simulated.json"
    seed.write_text(
        json.dumps({"version": 1, "tokens": tokens}, ensure_ascii=False), encoding="utf-8"
    )
    return seed


def test_refine_splits_over_budget_token_into_measured_characters(tmp_path: Path) -> None:
    # A stale refined.json is discarded before the aligner runs, so the simulated
    # alignment has to be delivered by the fake aligner itself.
    seed = _characters(tmp_path, "キツアイビジモキー。")
    checkout = _checkout(tmp_path / "checkout", f'cp "{seed}" "$6"')
    directory, entries = _prepared(tmp_path)
    audio = _audio(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    refined = refine(directory, entries, RATE, audio, scratch, checkout=checkout)

    assert refined is not None
    window = refined[1]
    assert "".join(token.text for token in window) == "キツアイビジモキー。"
    assert len(window) == 10
    assert all(token.start < token.end for token in window)
    assert [token.start for token in window] == sorted(token.start for token in window)
    # Each measured onset stays its own unit, and all of them keep the utterance they were
    # aligned from: a label minted per character made the planner reset at every character, so
    # every caption was one character wide and no word could be grouped or carried.
    assert [token.start for token in window] == sorted({token.start for token in window})
    assert {token.utterance for token in window} == {"asr-1"}


def test_refine_refuses_substituted_text(tmp_path: Path) -> None:
    seed = _characters(tmp_path, "キツアイビジモキヤ。")
    checkout = _checkout(tmp_path / "checkout", f'cp "{seed}" "$6"')
    directory, entries = _prepared(tmp_path)
    audio = _audio(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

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


def test_refine_returns_none_without_an_aligner(tmp_path: Path) -> None:
    directory, entries = _prepared(tmp_path)
    audio = _audio(tmp_path)

    bare = tmp_path / "bare"
    bare.mkdir()
    assert refine(directory, entries, RATE, audio, tmp_path / "scratch", checkout=bare) is None


def test_refine_refuses_a_lost_candidate_audio(tmp_path: Path) -> None:
    """A lost producer output must not degrade into a refusal about token size."""
    checkout = _checkout(tmp_path / "checkout")
    directory, entries = _prepared(tmp_path)

    with pytest.raises(ReplayError, match="tempo candidate audio"):
        refine(
            directory, entries, RATE, tmp_path / "missing.wav", tmp_path / "s2", checkout=checkout
        )


def test_refine_keeps_only_fully_text_identical_segments(tmp_path: Path) -> None:
    """Malformed aligner times are refused, never repaired into plausible ones."""
    malformed = tmp_path / "simulated.json"
    malformed.write_text(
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
    checkout = _checkout(tmp_path / "checkout", f'cp "{malformed}" "$6"')
    directory, entries = _prepared(tmp_path, "アイ")
    audio = _audio(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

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


def test_a_zero_length_character_holds_until_the_next_measured_onset() -> None:
    """The aligner's zero-length characters still carry onsets, so they keep their own caption."""
    refined = caption_ctc_refine._split(
        [("ア", 0.0, 0.0), ("イ", 0.2, 0.2), ("ウ", 0.4, 0.4)],
        [SpokenToken("アイウ", 0.0, 1.0, "asr-1")],
        [{"segment": 1, "offsetFrame": 0, "frames": 300}],
        RATE,
    )

    assert refined is not None
    tokens = refined[1]
    # Merging these onto one onset rebuilt the 25-character over-budget token paging refuses.
    assert [token.text for token in tokens] == ["ア", "イ", "ウ"]
    assert [token.start for token in tokens] == [0.0, 0.2, 0.4]
    assert all(token.end > token.start for token in tokens)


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


def test_a_segment_field_and_a_token_time_are_typed() -> None:
    with pytest.raises(ReplayError, match="integer segment field"):
        caption_ctc_refine._integer(True)
    with pytest.raises(ReplayError, match="numeric token time"):
        caption_ctc_refine._number("1.0")
    with pytest.raises(ReplayError, match="finite token time"):
        caption_ctc_refine._number(float("inf"))


def test_a_segment_without_job_membership_is_refused(tmp_path: Path) -> None:
    directory = tmp_path / "recognition-inputs"
    directory.mkdir()
    entry = {"segment": 1, "offsetFrame": 0, "frames": 30}
    (directory / "segments.json").write_text(
        json.dumps({"version": 1, "segments": [entry]}), encoding="utf-8"
    )

    with pytest.raises(ReplayError, match="job membership"):
        caption_ctc_refine._stream(directory, RATE)


def test_token_files_on_another_clock_are_refused(tmp_path: Path) -> None:
    directory, _ = _prepared(tmp_path)
    token = {"text": "ア", "start": 1.0, "end": 2.0, "utterance": "asr-1"}
    (directory / "tokens-0001.json").write_text(
        json.dumps({"version": 1, "clock": "source", "tokens": [token]}, ensure_ascii=False),
        encoding="utf-8",
    )

    with pytest.raises(ReplayError, match="output clock"):
        caption_ctc_refine._stream(directory, RATE)


def test_a_token_count_outside_the_range_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(caption_ctc_refine, "MAX_TOKENS", 0)
    directory, _ = _prepared(tmp_path)

    with pytest.raises(ReplayError, match="token count is out of range"):
        caption_ctc_refine._stream(directory, RATE)


def test_a_refined_document_without_measured_text_is_no_measurement(tmp_path: Path) -> None:
    target = tmp_path / "refined.json"
    target.write_text(json.dumps({"version": 1, "tokens": []}), encoding="utf-8")
    assert caption_ctc_refine._read_refined(target) is None

    target.write_text(
        json.dumps({"version": 1, "tokens": [{"text": 3, "start": 0.0, "end": 1.0}]}),
        encoding="utf-8",
    )
    assert caption_ctc_refine._read_refined(target) is None


def test_split_refuses_characters_that_do_not_rebuild_the_token_text() -> None:
    assert (
        caption_ctc_refine._split(
            [("ア", 0.0, 0.5)],
            [SpokenToken("イ", 0.0, 1.0, "asr-1")],
            [{"segment": 1, "offsetFrame": 0, "frames": 300}],
            RATE,
        )
        is None
    )


def test_a_character_before_the_segment_keeps_its_text_on_the_first_onset() -> None:
    """A span outside the segment's window has no frame of its own, so its text joins the next."""
    refined = caption_ctc_refine._split(
        [("ア", 0.0, 0.1), ("イ", 3.0, 3.5)],
        [SpokenToken("ア", 3.0, 3.1, "asr-1"), SpokenToken("イ", 3.0, 3.5, "asr-1")],
        [{"segment": 1, "offsetFrame": 90, "frames": 30}],
        RATE,
    )

    assert refined is not None
    assert [(token.text, token.start) for token in refined[1]] == [("アイ", 0.0)]


def test_a_segment_with_no_displayable_character_is_left_unrefined() -> None:
    assert (
        caption_ctc_refine._split(
            [("ア", 0.0, 0.1)],
            [SpokenToken("ア", 3.0, 3.1, "asr-1")],
            [{"segment": 1, "offsetFrame": 90, "frames": 30}],
            RATE,
        )
        is None
    )


def test_refine_notes_a_failure_and_keeps_the_original_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _checkout(tmp_path / "checkout")
    audio = _audio(tmp_path)
    directory = tmp_path / "recognition-inputs"
    directory.mkdir()

    assert refine(directory, [], RATE, audio, tmp_path / "scratch", checkout=checkout) is None
    assert "ctc-refine: failed: FileNotFoundError" in capsys.readouterr().err


def test_a_published_alignment_from_other_aligner_code_is_replaced(tmp_path: Path) -> None:
    seed = _characters(tmp_path, "アイ")
    checkout = _checkout(tmp_path / "checkout", f'cp "{seed}" "$6"')
    directory, entries = _prepared(tmp_path, "アイ")
    audio = _audio(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    published = {"version": 1, "tokens": [{"text": "イ", "start": 0.0, "end": 1.0}]}
    (scratch / caption_ctc_refine.REFINED_NAME).write_text(json.dumps(published), encoding="utf-8")
    (scratch / caption_ctc_refine.CODE_NAME).write_text("other-code\n", encoding="utf-8")

    refined = refine(directory, entries, RATE, audio, scratch, checkout=checkout)

    assert refined is not None
    assert [token.text for token in refined[1]] == ["ア", "イ"]


def test_malformed_aligner_output_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _checkout(
        tmp_path / "checkout", """printf '%s' '{"version": 1, "tokens": [' > "$6\""""
    )
    directory, entries = _prepared(tmp_path, "アイ")
    audio = _audio(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    assert refine(directory, entries, RATE, audio, scratch, checkout=checkout) is None
    assert "malformed aligner output" in capsys.readouterr().err
