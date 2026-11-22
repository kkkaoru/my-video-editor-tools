"""The caption density and audio analysis one recording keeps beside its pipeline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest

from replay import media_analysis as analysis


def missing_of(payload: dict[str, object]) -> list[str]:
    return cast(list[str], payload["missing"])


def admission(path: Path, masks: list[dict[str, object]]) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "admission.json").write_text(json.dumps({"masks": masks}), encoding="utf-8")
    return path


def mask(start: float, end: float, x: int = 16, y: int = 889) -> dict[str, object]:
    return {
        "startSeconds": start,
        "endSeconds": end,
        "region": {"x": x, "y": y, "width": 696, "height": 130},
    }


def test_caption_density_counts_the_masked_frames_of_every_chunk(tmp_path: Path) -> None:
    clean = tmp_path / "clean"
    admission(
        clean / "state" / "chunk-00000" / "attempt-sampled", [mask(0.0, 0.033), mask(0.033, 0.1)]
    )
    admission(clean / "state" / "chunk-00001" / "attempt-sampled", [mask(0.0, 0.5)])
    density = analysis.caption_density(sorted((clean / "state").glob("chunk-*")))
    assert density["chunks"] == 2
    assert density["frames"] == 3
    assert density["maskedFrames"] == 3
    assert density["maskedSeconds"] == 0.6
    assert density["band"] == [16, 889, 696, 130]


def test_a_chunk_without_masks_is_not_counted(tmp_path: Path) -> None:
    clean = tmp_path / "clean"
    admission(clean / "state" / "chunk-00000" / "attempt-sampled", [])
    admission(clean / "state" / "chunk-00001" / "attempt-sampled", [mask(0.0, 0.25)])
    density = analysis.caption_density(sorted((clean / "state").glob("chunk-*")))
    assert density["chunks"] == 1
    assert density["frames"] == 1


def test_audio_analysis_reads_the_onsets_and_labels(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "asr-v1" / "prepared").mkdir(parents=True)
    (work / "separation-v1").mkdir()
    (work / "speech-onsets-voice-v1.json").write_text(
        json.dumps({"counts": {"windows": 4, "characters": 120}}), encoding="utf-8"
    )
    (work / "asr-v1" / "prepared" / "labels.json").write_text(
        json.dumps(
            {
                "labels": [
                    {"text": "a", "start": 0.0, "end": 1.0},
                    {"text": "b", "start": 1.0, "end": 3.0},
                ]
            }
        ),
        encoding="utf-8",
    )
    audio = analysis.audio_analysis(work)
    assert audio["onsets"] == {"windows": 4, "characters": 120}
    assert audio["words"] == 2
    assert audio["spokenSeconds"] == 3.0
    assert audio["wordsPerMinute"] == 40.0
    assert audio["separated"] is True


def test_the_dtw_labels_and_a_plain_onset_list_are_read_too(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "asr-v1" / "prepared").mkdir(parents=True)
    (work / "asr-v1" / "prepared" / "labels-dtw-v1.json").write_text(
        json.dumps({"labels": [{"text": "a", "start": 0.0, "end": 6.0}]}), encoding="utf-8"
    )
    (work / "speech-onsets-v1.json").write_text(
        json.dumps({"counts": {"windows": 2}}), encoding="utf-8"
    )
    audio = analysis.audio_analysis(work)
    assert audio["words"] == 1
    assert audio["onsets"] == {"windows": 2}
    assert audio["labelled"] is True


def test_the_caption_survey_is_kept_beside_the_masked_frames(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "caption-absence-v1").mkdir(parents=True)
    (work / "caption-absence-v1" / "summary.json").write_text(
        json.dumps({"reason": "no-repeatable-caption-band-observed", "totalFrames": 240}),
        encoding="utf-8",
    )
    payload = analysis.build("replay-1", work, tmp_path / "clean")
    caption = cast(dict[str, object], payload["caption"])
    assert caption["survey"] == {
        "reason": "no-repeatable-caption-band-observed",
        "surveyedFrames": 240,
    }


def test_a_recording_without_a_survey_reports_none(tmp_path: Path) -> None:
    payload = analysis.build("replay-1", tmp_path, tmp_path / "clean")
    caption = cast(dict[str, object], payload["caption"])
    assert caption["survey"] is None
    assert "cleanup chunks" in missing_of(payload)


def test_a_survey_that_found_no_band_explains_the_absent_chunk_state(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "caption-absence-v1").mkdir(parents=True)
    (work / "caption-absence-v1" / "summary.json").write_text(
        json.dumps({"reason": "no-repeatable-caption-band-observed", "totalFrames": 240}),
        encoding="utf-8",
    )
    payload = analysis.build("replay-1", work, tmp_path / "clean")
    assert "cleanup chunks" not in missing_of(payload)


def test_build_lists_the_artifacts_it_could_not_read(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    payload = analysis.build("replay-1", work, tmp_path / "clean")
    assert payload["kind"] == "media-analysis"
    assert payload["recording"] == "replay-1"
    assert sorted(missing_of(payload)) == [
        "asr labels",
        "caption survey",
        "cleanup chunks",
        "onsets",
        "separation",
    ]


def test_write_keeps_the_analysis_beside_the_pipeline(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "separation-v1").mkdir(parents=True)
    clean = tmp_path / "clean"
    admission(clean / "state" / "chunk-00000" / "attempt-sampled", [mask(0.0, 1.0)])
    path = analysis.write("replay-1", work, clean)
    assert path == work / "analysis.json"
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["caption"]["maskedSeconds"] == 1.0
    assert not (work / ".analysis.json.partial").exists()


def test_the_cli_writes_the_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    work = tmp_path / "work"
    (work / "separation-v1").mkdir(parents=True)
    clean = tmp_path / "clean"
    admission(clean / "state" / "chunk-00000" / "attempt-sampled", [mask(0.0, 1.0)])
    assert analysis.main(["replay-1", str(work), str(clean)]) == 0
    assert json.loads(capsys.readouterr().out) == {"analysis": str(work / "analysis.json")}
