"""One command binds a recording and runs its steps idempotently, with forced re-runs."""

import json
import signal
import subprocess
import time
from contextlib import ExitStack
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from replay import (
    code_snapshot,
    failure_notify,
    gpu_lease,
    memory_admission,
    recording_caption_steps,
    recording_steps,
    step_retry,
    volume_events,
)
from replay import recording_pipeline as pipeline
from replay import recording_priority as priority
from replay import recording_retirement as retirement
from replay.core import ReplayError
from replay.stages import Stage, StageError, execution_lock
from replay.workflow_parallel import Children, Load, run_selected


@pytest.fixture(autouse=True)
def no_failure_notices(monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, ...]]:
    """Failure notices go to a list, never to the desktop or the shared failures record."""
    sent: list[tuple[object, ...]] = []
    monkeypatch.setattr(failure_notify, "notify", lambda *args, **kw: sent.append((*args, kw)))
    return sent


@pytest.fixture(autouse=True)
def no_volume_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Steps see no mounted volumes (no diskutil call per step attempt)."""
    monkeypatch.setattr(volume_events, "snapshot", dict)


@pytest.fixture(autouse=True)
def private_gpu_leases(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """GPU stages lease from a test directory, never the checkout's shared one."""
    monkeypatch.setattr(gpu_lease, "root", lambda: tmp_path / "gpu-leases")
    monkeypatch.setenv(gpu_lease.STARTED_VARIABLE, "1")
    monkeypatch.setattr(memory_admission, "root", lambda: tmp_path / "memory-reservations")
    monkeypatch.setattr(memory_admission, "pressure", lambda: (95, 1))


@pytest.fixture(autouse=True)
def no_storage_binding(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, Path]]:
    """Fixture edit roots are minimal; storage binding is tested on its own."""
    bound: list[tuple[Path, Path]] = []
    monkeypatch.setattr(pipeline, "bind_delivery_storage", lambda r, d: bound.append((r, d)))
    return bound


@pytest.fixture(autouse=True)
def zero_origin_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fixture sources are not media; the lead-in copy is tested on its own."""
    monkeypatch.setattr(pipeline, "zero_origin_source", lambda _d, root: pipeline.edit_source(root))


def defaults(tmp_path: Path, **changes: object) -> Path:
    data: dict[str, object] = {
        "version": 1,
        "root": str(tmp_path / "edits/work/recordings"),
        "python": "/py",
        "providerPython": "/provider",
        "native": "/native",
        "ffmpeg": "/ffmpeg",
        "ffprobe": "/ffprobe",
        "references": {name: f"/ref/{name}.json" for name in sorted(recording_steps.REFERENCES)},
        "yolo": {"weights": "/w.pt", "sha256": "a" * 64, "configDirectory": "/c", "step": "2"},
        "maxParallel": 6,
        "gpuSlots": 3,
        "deliveryRoot": str(tmp_path / "deliveries"),
        "captions": {
            "references": {name: "/r" for name in recording_caption_steps.REFERENCES},
            "relocations": "/t.tsv",
            "mediaRoot": str(tmp_path / "media"),
            "placement": {"regionTop": 1, "regionBottom": 2, "clearance": 3, "maximumDrift": 4},
            "motionFinish": [],
            "compressor": {"preset": "/p", "inFlight": 1, "submitWorkers": 1},
            "compose": {"server": "/s", "serverSha256": "a", "workers": 1},
        },
        **changes,
    }
    path = tmp_path / "defaults.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def edit_root(tmp_path: Path) -> Path:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    root = tmp_path / "edits/replay-42"
    root.mkdir(parents=True)
    (root / "edit-config.json").write_text(json.dumps({"source": str(source)}), "utf-8")
    return root


def fake_steps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run every step in this process: it records its name and writes a receipt.

    A real child costs 0.7 s of imports per step, 32 steps per run; test_workflow_parallel covers
    the launch itself.
    """

    def stage_of(layout: pipeline.Layout, python: str, name: str) -> Stage:
        receipts = [layout.steps / f"{p}.json" for p in pipeline.DEPENDENCIES[name]]
        return Stage(
            name=name,
            command=(python, "step", name, str(layout.pipeline)),
            inputs=(layout.pipeline, *receipts),
            outputs=(layout.steps / f"{name}.json",),
            timeout_seconds=60,
        )

    def execute(
        _children: Children, command: tuple[str, ...], log: Path, _timeout: int, **_kw: object
    ) -> None:
        log.touch()
        step, config = command[-2], Path(command[-1])
        with (recording_steps.load(config).steps / "ran.txt").open("a") as stream:
            stream.write(step + "\n")
        graph = replace(pipeline.graph_of(step), steps={step: lambda _p, _r: {}})
        recording_steps.execute(step, config, run=lambda _c, _l: None, graph=graph)

    monkeypatch.setattr(pipeline, "stage_of", stage_of)
    monkeypatch.setattr(Children, "execute", execute)
    # Reading the load runs vm_stat, memory_pressure and ioreg before each scheduling decision.
    idle = Load(8, 0.0, 100, 0, 0)
    monkeypatch.setattr(pipeline, "run_selected", partial(run_selected, measure=lambda: idle))
    monkeypatch.chdir(tmp_path)
    edit_root(tmp_path)
    return defaults(tmp_path)


def ran(tmp_path: Path) -> list[str]:
    text = (tmp_path / "edits/work/recordings/replay-42/steps/ran.txt").read_text("utf-8")
    return text.split()


def test_prepare_writes_the_pipeline_configuration(tmp_path: Path) -> None:
    edit_root(tmp_path)
    layout = pipeline.prepare("42", defaults(tmp_path), checkout=tmp_path)
    config = recording_steps.load(layout.pipeline)
    assert config.text("source") == str(tmp_path / "source.mp4")
    assert config.work == layout.directory / "replay-42"
    assert config.steps == layout.steps


def test_prepare_copies_the_glossary_key_only_when_the_defaults_set_it(tmp_path: Path) -> None:
    edit_root(tmp_path)
    layout = pipeline.prepare("42", defaults(tmp_path), checkout=tmp_path)
    assert ("asrGlossary" in json.loads(layout.pipeline.read_text("utf-8"))) is False
    other = tmp_path / "other"
    other.mkdir()
    edit_root(other)
    glossary = defaults(other, asrGlossary=["/g/common.json"])
    assert pipeline.load_defaults(glossary)["asrGlossary"] == ["/g/common.json"]
    layout = pipeline.prepare("42", glossary, checkout=other)
    assert recording_steps.load(layout.pipeline).data["asrGlossary"] == ["/g/common.json"]


def test_a_recording_prepared_before_the_glossary_key_keeps_its_pipeline(tmp_path: Path) -> None:
    edit_root(tmp_path)
    layout = pipeline.prepare("42", defaults(tmp_path), checkout=tmp_path)
    before = layout.pipeline.read_bytes()
    pipeline.prepare("42", defaults(tmp_path, asrGlossary=["/g/common.json"]), checkout=tmp_path)
    assert layout.pipeline.read_bytes() == before


def test_defaults_with_an_invalid_glossary_key_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="asrGlossary"):
        pipeline.load_defaults(defaults(tmp_path, asrGlossary=["relative.json"]))


def test_prepare_writes_captions_with_the_recordings_palette(tmp_path: Path) -> None:
    root = edit_root(tmp_path)
    path = defaults(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["captions"]["motionFinish"] = ["--top", "1", "1", "1", "--bottom", "0", "0", "0"]
    path.write_text(json.dumps(data), encoding="utf-8")
    (root / "caption-colors.json").write_text(
        '{"version": 1, "gradientTop": "#B6DF9E", "gradientBottom": "#6DBE3C"}', encoding="utf-8"
    )
    layout = pipeline.prepare("42", path, checkout=tmp_path)
    written = json.loads((layout.directory / "captions.json").read_text(encoding="utf-8"))
    assert written["palette"] == {"gradientTop": "#B6DF9E", "gradientBottom": "#6DBE3C"}
    assert written["motionFinish"][:4] == [
        "--top", "0.7137254901960784", "0.8745098039215686", "0.6196078431372549"
    ]  # fmt: skip


def test_prepare_writes_captions_with_the_recordings_kept_music(tmp_path: Path) -> None:
    root = edit_root(tmp_path)
    audio = {"version": 1, "source": "original-mix", "intent": "kept by request"}
    (root / "delivery-audio.json").write_text(json.dumps(audio), encoding="utf-8")
    layout = pipeline.prepare("42", defaults(tmp_path), checkout=tmp_path)
    written = json.loads((layout.directory / "captions.json").read_text(encoding="utf-8"))
    assert written["deliveryAudio"] == audio
    assert "layout" not in written


def test_prepare_is_idempotent_and_refuses_changed_content(tmp_path: Path) -> None:
    edit_root(tmp_path)
    path = defaults(tmp_path)
    first = pipeline.prepare("42", path, checkout=tmp_path)
    assert pipeline.prepare("42", path, checkout=tmp_path) == first
    with pytest.raises(ReplayError, match="different content"):
        pipeline.prepare("42", defaults(tmp_path, ffmpeg="/other"), checkout=tmp_path)


def test_a_changed_source_sets_the_earlier_setup_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    edit_root(tmp_path)
    path = defaults(tmp_path)
    layout = pipeline.prepare("42", path, checkout=tmp_path)
    (layout.steps / "asr.json").write_text("{}", encoding="utf-8")
    (layout.directory / "replay-42").mkdir()
    (layout.directory / "pipeline-v1.status").write_text("1\n", encoding="utf-8")
    media = Path(json.loads((layout.directory / "captions.json").read_text("utf-8"))["mediaRoot"])
    (media / "replay-42/alpha").mkdir(parents=True)
    monkeypatch.setattr(pipeline, "zero_origin_source", lambda _d, _r: tmp_path / "vertical.mp4")
    monkeypatch.setattr("time.time_ns", lambda: 7)
    assert pipeline.prepare("42", path, checkout=tmp_path) == layout
    assert recording_steps.load(layout.pipeline).text("source") == str(tmp_path / "vertical.mp4")
    assert sorted(item.name for item in layout.steps.iterdir()) == []
    aside = layout.directory / "superseded-7"
    assert sorted(item.name for item in aside.iterdir()) == [
        "captions.json",
        "pipeline.json",
        "replay-42",
        "steps",
    ]
    assert (layout.directory / "captions.json").is_file()
    assert (aside / "steps/asr.json").read_text(encoding="utf-8") == "{}"
    assert (layout.directory / "pipeline-v1.status").read_text(encoding="utf-8") == "1\n"
    assert (media / "replay-42.superseded-7/alpha").is_dir()
    assert not (media / "replay-42").exists()


def test_a_changed_source_is_not_set_aside_under_a_running_pipeline(tmp_path: Path) -> None:
    edit_root(tmp_path)
    layout = pipeline.prepare("42", defaults(tmp_path), checkout=tmp_path)
    config = {**json.loads(layout.pipeline.read_text(encoding="utf-8")), "source": "/other.mp4"}
    with (
        execution_lock(layout.directory, "pipeline"),
        pytest.raises(ReplayError, match="while a run owns"),
    ):
        pipeline.supersede_changed_source(layout, config)
    assert layout.steps.is_dir()


def test_an_unchanged_source_keeps_the_setup(tmp_path: Path) -> None:
    edit_root(tmp_path)
    path = defaults(tmp_path)
    layout = pipeline.prepare("42", path, checkout=tmp_path)
    config = json.loads(layout.pipeline.read_text(encoding="utf-8"))
    assert pipeline.supersede_changed_source(layout, config) is None


def test_prepare_keeps_captions_that_predate_optional_default_keys(tmp_path: Path) -> None:
    edit_root(tmp_path)
    layout = pipeline.prepare("42", defaults(tmp_path), checkout=tmp_path)
    captions = layout.directory / "captions.json"
    before = captions.read_text(encoding="utf-8")
    data = json.loads(defaults(tmp_path).read_text(encoding="utf-8"))
    data["captions"]["voiceLoudness"] = {"targetLufs": -18, "truePeakDbtp": -1}
    later = tmp_path / "later.json"
    later.write_text(json.dumps(data), encoding="utf-8")
    assert pipeline.prepare("42", later, checkout=tmp_path) == layout
    assert captions.read_text(encoding="utf-8") == before
    data["captions"]["relocations"] = "/other.tsv"
    later.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ReplayError, match="captions.json exists with different content"):
        pipeline.prepare("42", later, checkout=tmp_path)


def test_prepare_keeps_captions_that_hold_the_retired_plain_fill(tmp_path: Path) -> None:
    edit_root(tmp_path)
    layout = pipeline.prepare("42", defaults(tmp_path), checkout=tmp_path)
    captions = layout.directory / "captions.json"
    data = json.loads(captions.read_text(encoding="utf-8"))
    held = json.dumps({**data, "plainFill": "#FFFFFF"})
    captions.write_text(held, encoding="utf-8")
    assert pipeline.prepare("42", defaults(tmp_path), checkout=tmp_path) == layout
    assert captions.read_text(encoding="utf-8") == held


def test_run_executes_every_step_then_skips_them_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    pipeline.prepare("42", path, checkout=tmp_path)
    first = pipeline.run("42", path, checkout=tmp_path)
    assert set(first.values()) == {"completed"}
    assert sorted(ran(tmp_path)) == sorted(pipeline.DEPENDENCIES)
    assert ran(tmp_path)[0] == "audio-clock"
    # Both wait only for the audio clock, so neither holds the other back.
    assert pipeline.SCHEDULE["clocks"] == ("audio-clock",)
    assert pipeline.SCHEDULE["separation"] == ("audio-clock",)
    assert ran(tmp_path).index("finish") > ran(tmp_path).index("compose")
    assert ran(tmp_path).index("summary") > ran(tmp_path).index("summarize")
    # cleanup's chunks wait for yolo-track's stored boxes one by one (source_clean_run), so YOLO
    # runs once per recording and cleanup need not wait for the whole pass.
    assert pipeline.SCHEDULE["cleanup"] == ("cleanup-bootstrap",)
    second = pipeline.run("42", path, checkout=tmp_path)
    assert set(second.values()) == {"reused"}
    assert len(ran(tmp_path)) == len(pipeline.DEPENDENCIES)


def test_forcing_a_step_redoes_it_and_its_dependents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    pipeline.prepare("42", path, checkout=tmp_path)
    pipeline.run("42", path, checkout=tmp_path)
    results = pipeline.run("42", path, checkout=tmp_path, forcing=pipeline.Forcing(("separation",)))
    assert results == {
        "audio-clock": "reused",
        "clocks": "reused",
        "separation": "completed",
        "cleanup-bootstrap": "reused",
        "cleanup": "reused",
        "asr": "completed",
        "analysis": "completed",
        "yolo-track": "reused",
        "upload-original": "reused",
        "retire-intermediates": "completed",
        "cut-plan": "completed",
        "voice-repair": "completed",
        "paging": "completed",
        "voice-audio": "completed",
        "onsets": "completed",
        "placement": "completed",
        "caption-parts": "completed",
        "compose": "completed",
        "finish": "completed",
        "voice-remux": "completed",
        "publish": "completed",
        "caption-plan": "completed",
        "youtube-encode": "completed",
        "summarize": "completed",
        "excitement": "completed",
        "upload": "completed",
        "summary": "completed",
        "clips": "completed",
        "retire-renders": "completed",
        "youtube-master": "completed",
        "speech-edit": "completed",
    }


def test_forcing_everything_redoes_every_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    pipeline.prepare("42", path, checkout=tmp_path)
    pipeline.run("42", path, checkout=tmp_path)
    results = pipeline.run("42", path, checkout=tmp_path, forcing=pipeline.Forcing(every=True))
    assert set(results.values()) == {"completed"}
    assert len(ran(tmp_path)) == 2 * len(pipeline.DEPENDENCIES)


def test_a_second_run_of_the_same_recording_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    layout = pipeline.prepare("42", path, checkout=tmp_path)
    with (
        execution_lock(layout.directory, "pipeline"),
        pytest.raises(ReplayError, match="Another run"),
    ):
        pipeline.run("42", path, checkout=tmp_path)


def test_downstream_includes_every_dependent_step() -> None:
    assert pipeline.downstream(["cleanup-bootstrap"]) == [
        "cleanup-bootstrap",
        "cleanup",
        "retire-intermediates",
        "analysis",
        "compose",
        "finish",
        "voice-remux",
        "publish",
        "youtube-encode",
        "caption-plan",
        "youtube-master",
        "excitement",
        "upload",
        "summarize",
        "summary",
        "clips",
        "retire-renders",
        "speech-edit",
    ]
    assert pipeline.downstream([]) == []
    with pytest.raises(ReplayError, match="Unknown steps: nope"):
        pipeline.downstream(["nope"])


def test_forcing_arguments_round_trip() -> None:
    assert pipeline.Forcing(("asr", "cleanup")).arguments() == [
        "--force",
        "asr",
        "--force",
        "cleanup",
    ]
    assert pipeline.Forcing(every=True).arguments() == ["--force-all"]


def test_a_new_recording_is_bound_through_edit_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda command, **_k: calls.append(command))
    assert pipeline.bind("42", "/py", tmp_path) == tmp_path / "edits/replay-42"
    assert calls == [
        ["/py", "-B", "-m", "replay.edit_completion", "init", str(tmp_path / "edits/replay-42"),
         "--engine", str(tmp_path / "src/replay"), "--executor-scope", str(tmp_path)],
    ]  # fmt: skip


def test_a_replay_id_must_be_digits(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="TikTok replay ID or youtube-<video id>"):
        pipeline.bind("../x", "/py", tmp_path)


def test_a_youtube_recording_must_be_bound_from_its_original_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: pytest.fail("no download job"))
    with pytest.raises(ReplayError, match="Bind youtube-Eg9-gl3Z954 first"):
        pipeline.bind("youtube-Eg9-gl3Z954", "/py", tmp_path)
    root = tmp_path / "edits/youtube-Eg9-gl3Z954"
    root.mkdir(parents=True)
    (root / "edit-config.json").write_text("{}", encoding="utf-8")
    assert pipeline.bind("youtube-Eg9-gl3Z954", "/py", tmp_path) == root


def test_a_missing_source_is_refused(tmp_path: Path) -> None:
    root = edit_root(tmp_path)
    (tmp_path / "source.mp4").unlink()
    with pytest.raises(ReplayError, match="no existing source"):
        pipeline.edit_source(root)


def test_a_pipeline_root_outside_the_work_tree_is_refused(tmp_path: Path) -> None:
    edit_root(tmp_path)
    with pytest.raises(ReplayError, match="edits/work"):
        pipeline.prepare("42", defaults(tmp_path, root=str(tmp_path / "x")), checkout=tmp_path)


@pytest.mark.parametrize(
    "change",
    [{"version": 2}, {"references": {}}, {"maxParallel": 0}, {"gpuSlots": True}],
)
def test_invalid_defaults_are_refused(tmp_path: Path, change: dict[str, object]) -> None:
    with pytest.raises(ReplayError):
        pipeline.load_defaults(defaults(tmp_path, **change))


def test_start_launches_the_run_detached_with_its_forcing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    edit_root(tmp_path)
    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda command, **_k: calls.append(command))
    path = defaults(tmp_path)
    forcing = pipeline.Forcing(("asr",))
    assert pipeline.start("42", path, checkout=tmp_path, forcing=forcing) == "pipeline-v1"
    directory = tmp_path / "edits/work/recordings/replay-42"
    assert calls == [
        [str(tmp_path / "scripts/tmux-job.sh"), str(directory), "pipeline-v1", "/py", "-B", "-m",
         "replay.recording_pipeline", "run", "42", "--defaults", str(path), "--force", "asr"],
    ]  # fmt: skip


def test_a_launch_name_skips_earlier_launches(tmp_path: Path) -> None:
    (tmp_path / "pipeline-v1.launch").mkdir()
    assert pipeline.launch_name(pipeline.Layout(tmp_path)) == "pipeline-v2"


def test_a_launch_name_skips_a_name_whose_log_remains(tmp_path: Path) -> None:
    (tmp_path / "pipeline-v1.log").write_text("killed\n", encoding="utf-8")
    assert pipeline.launch_name(pipeline.Layout(tmp_path)) == "pipeline-v2"


def test_too_many_launches_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "MAX_LAUNCHES", 1)
    (tmp_path / "pipeline-v1.launch").mkdir()
    with pytest.raises(ReplayError, match="Too many"):
        pipeline.launch_name(pipeline.Layout(tmp_path))


def test_the_cli_prepares_and_reports_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    edit_root(tmp_path)
    path = defaults(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert pipeline.main(["prepare", "42", "--defaults", str(path)]) == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / "edits/work/recordings/replay-42")
    assert pipeline.main(["prepare", "4x", "--defaults", str(path)]) == 1
    assert "Pipeline stopped (ReplayError)" in capsys.readouterr().err


def test_the_cli_runs_and_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    assert pipeline.main(["run", "42", "--defaults", str(path), "--force-all"]) == 0
    assert "pipeline wall seconds" in capsys.readouterr().out
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: None)
    assert pipeline.main(["start", "42", "--defaults", str(path)]) == 0
    assert capsys.readouterr().out.strip() == "pipeline-v1"


def test_sigterm_stops_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    edit_root(tmp_path)
    monkeypatch.chdir(tmp_path)

    def interrupted(*_a: object, **_k: object) -> pipeline.Layout:
        handler = signal.getsignal(signal.SIGTERM)
        if callable(handler):
            handler(signal.SIGTERM, None)
        raise AssertionError("unreachable")

    monkeypatch.setattr(pipeline, "prepare", interrupted)
    assert pipeline.main(["prepare", "42", "--defaults", str(defaults(tmp_path))]) == 1
    assert "Pipeline stopped (StageError)" in capsys.readouterr().err


def test_delivery_storage_is_bound_once_under_the_delivery_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    calls: list[tuple[Path, Path]] = []

    class Config:
        storage_root: Path | None = None

    monkeypatch.setattr(pipeline, "load_config", lambda _root: Config())
    monkeypatch.setattr(pipeline, "bind_storage", lambda r, d: calls.append((r, d)))
    root = tmp_path / "edits/replay-42"
    pipeline.bind_delivery_storage(root, tmp_path / "deliveries")
    assert calls == [(root, tmp_path / "deliveries/replay-42")]
    assert (tmp_path / "deliveries/replay-42").is_dir()
    Config.storage_root = tmp_path / "bound"
    pipeline.bind_delivery_storage(root, tmp_path / "deliveries")
    assert len(calls) == 1


def test_a_late_video_source_is_rebound_to_its_lead_in_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = edit_root(tmp_path)
    monkeypatch.undo()
    calls: list[tuple[Path, Path, str, str]] = []
    bound: list[tuple[Path, Path]] = []

    def prepared(source: Path, directory: Path, *, ffmpeg: str, ffprobe: str) -> Path:
        calls.append((source, directory, ffmpeg, ffprobe))
        return directory / source.name

    class Config:
        source = tmp_path / "source.mp4"
        storage_root: Path | None = tmp_path / "deliveries/replay-42"

    monkeypatch.setattr("replay.source_lead_in.prepared", prepared)
    monkeypatch.setattr("replay.source_decodable.prepared", lambda source, *_a, **_k: source)
    monkeypatch.setattr("replay.yolo_track.probe_video", lambda *_a: (1080, 1920, 30))
    monkeypatch.setattr(pipeline, "load_config", lambda _root: Config)
    monkeypatch.setattr(pipeline, "bind_source", lambda r, s: bound.append((r, s)))
    data: dict[str, object] = {"ffmpeg": "/ffmpeg", "ffprobe": "/ffprobe"}
    copy = tmp_path / "deliveries/source-lead-in/replay-42/source.mp4"
    assert pipeline.zero_origin_source(data, root) == copy
    assert calls == [
        (tmp_path / "source.mp4", tmp_path / "deliveries/source-lead-in/replay-42", "/ffmpeg",
         "/ffprobe")
    ]  # fmt: skip
    assert bound == [(root, copy)]
    monkeypatch.setattr("replay.source_lead_in.prepared", lambda source, *_a, **_k: source)
    assert pipeline.zero_origin_source(data, root) == tmp_path / "source.mp4"
    assert bound == [(root, copy)]
    Config.storage_root = None
    with pytest.raises(ReplayError, match="no bound storage"):
        pipeline.zero_origin_source(data, root)


def test_an_undecodable_source_is_copied_for_the_pipeline_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = edit_root(tmp_path)
    monkeypatch.undo()
    bound: list[tuple[Path, Path]] = []

    class Config:
        source = tmp_path / "source.mp4"
        storage_root: Path | None = tmp_path / "deliveries/youtube-Eg9-gl3Z954"

    monkeypatch.setattr(
        "replay.source_decodable.prepared", lambda source, directory, **_k: directory / source.name
    )
    monkeypatch.setattr("replay.source_lead_in.prepared", lambda source, *_a, **_k: source)
    monkeypatch.setattr("replay.yolo_track.probe_video", lambda *_a: (720, 1280, 30))
    monkeypatch.setattr(pipeline, "load_config", lambda _root: Config)
    monkeypatch.setattr(pipeline, "bind_source", lambda r, s: bound.append((r, s)))
    data: dict[str, object] = {"ffmpeg": "/ffmpeg", "ffprobe": "/ffprobe"}
    assert pipeline.zero_origin_source(data, root) == (
        tmp_path / "deliveries/source-decodable/replay-42/source.mp4"
    )
    assert bound == []


def test_a_wide_source_without_an_orientation_follows_the_character(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = edit_root(tmp_path)
    monkeypatch.undo()
    calls: list[tuple[Path, Path, tuple[int, int]]] = []

    def prepared(source: Path, directory: Path, *, aspect: tuple[int, int], **_k: object) -> Path:
        calls.append((source, directory, aspect))
        return directory / source.name

    class Config:
        source = tmp_path / "source.mp4"
        storage_root: Path | None = tmp_path / "deliveries/youtube-x"

    monkeypatch.setattr(
        "replay.source_decodable.prepared", lambda source, directory, **_k: directory / source.name
    )
    monkeypatch.setattr("replay.yolo_track.probe_video", lambda *_a: (1920, 1080, 60))
    monkeypatch.setattr("replay.source_vertical.prepared", prepared)
    monkeypatch.setattr("replay.source_lead_in.prepared", lambda source, *_a, **_k: source)
    monkeypatch.setattr(pipeline, "load_config", lambda _root: Config)
    monkeypatch.setattr(pipeline, "bind_source", lambda _r, _s: pytest.fail("rebound"))
    data: dict[str, object] = {
        "ffmpeg": "/ffmpeg", "ffprobe": "/ffprobe", "python": "/py", "native": "/n",
        "yolo": {"step": "2"},
    }  # fmt: skip
    assert pipeline.zero_origin_source(data, root) == (
        tmp_path / "deliveries/source-vertical/replay-42/source.mp4"
    )
    assert calls == [
        (tmp_path / "deliveries/source-decodable/replay-42/source.mp4",
         tmp_path / "deliveries/source-vertical/replay-42", (9, 16))
    ]  # fmt: skip


def test_a_wide_source_kept_as_it_is_on_the_portrait_canvas_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = edit_root(tmp_path)
    (root / "video-config.json").write_text(
        json.dumps({"version": 1, "orientation": "source"}), encoding="utf-8"
    )
    monkeypatch.setattr("replay.yolo_track.probe_video", lambda *_a: (1920, 1080, 60))
    with pytest.raises(ReplayError, match="would letterbox a wide source"):
        pipeline.portrait_crop(root, tmp_path / "source.mp4", "/ffprobe")


def test_a_wide_source_on_a_landscape_canvas_keeps_its_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = edit_root(tmp_path)
    (root / "video-config.json").write_text(
        json.dumps({
            "version": 1,
            "orientation": "source",
            "captions": {"layout": {"canvas": [1920, 1080], "align": "left", "originX": 780,
                                    "regionTop": 560, "regionBottom": 1056,
                                    "regionRight": 1880}},
        }),
        encoding="utf-8",
    )  # fmt: skip
    monkeypatch.setattr("replay.yolo_track.probe_video", lambda *_a: (1920, 1080, 60))
    assert pipeline.portrait_crop(root, tmp_path / "source.mp4", "/ffprobe") is None


def test_a_reframe_intent_crops_the_decodable_copy_before_the_lead_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = edit_root(tmp_path)
    monkeypatch.undo()
    calls: list[tuple[Path, Path, str, dict[str, object], tuple[int, int]]] = []

    def prepared(
        source: Path,
        directory: Path,
        *,
        ffmpeg: str,
        ffprobe: str,
        python: str,
        yolo: dict[str, object],
        native: str,
        aspect: tuple[int, int],
    ) -> Path:
        calls.append((source, directory, python + native, yolo, aspect))
        return directory / source.name

    class Config:
        source = tmp_path / "source.mp4"
        storage_root: Path | None = tmp_path / "deliveries/youtube-x"

    monkeypatch.setattr(
        "replay.source_decodable.prepared", lambda source, directory, **_k: directory / source.name
    )
    monkeypatch.setattr("replay.source_vertical.prepared", prepared)
    monkeypatch.setattr("replay.source_lead_in.prepared", lambda source, *_a, **_k: source)
    monkeypatch.setattr(pipeline, "load_config", lambda _root: Config)
    monkeypatch.setattr(pipeline, "bind_source", lambda _r, _s: pytest.fail("rebound"))
    (root / "reframe.json").write_text(
        '{"version": 1, "aspect": [9, 16], "follow": "character"}', encoding="utf-8"
    )
    data: dict[str, object] = {
        "ffmpeg": "/ffmpeg", "ffprobe": "/ffprobe", "python": "/py", "native": "/n",
        "yolo": {"step": "2"},
    }  # fmt: skip
    assert pipeline.zero_origin_source(data, root) == (
        tmp_path / "deliveries/source-vertical/replay-42/source.mp4"
    )
    assert calls == [
        (tmp_path / "deliveries/source-decodable/replay-42/source.mp4",
         tmp_path / "deliveries/source-vertical/replay-42", "/py/n", {"step": "2"}, (9, 16))
    ]  # fmt: skip


def test_a_stacked_orientation_is_recomposed_between_the_decodable_and_lead_in_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = edit_root(tmp_path)
    monkeypatch.undo()
    (root / "video-config.json").write_text(
        json.dumps({
            "version": 1,
            "orientation": {"stack": [{"crop": [0, 8, 4, 4], "height": 960},
                                      {"crop": [0, 8, 4, 4], "height": 960}]},
        }),
        encoding="utf-8",
    )  # fmt: skip
    calls: list[tuple[Path, Path, object]] = []

    def prepared(
        source: Path, directory: Path, panels: object, *, ffmpeg: str, ffprobe: str
    ) -> Path:
        calls.append((source, directory, panels))
        return directory / source.name

    class Config:
        source = tmp_path / "source.mp4"
        storage_root: Path | None = tmp_path / "deliveries/youtube-x"

    monkeypatch.setattr(
        "replay.source_decodable.prepared", lambda source, directory, **_k: directory / source.name
    )
    monkeypatch.setattr("replay.source_stack.prepared", prepared)
    monkeypatch.setattr("replay.source_vertical.prepared", lambda *_a, **_k: pytest.fail("crop"))
    monkeypatch.setattr("replay.source_lead_in.prepared", lambda source, *_a, **_k: source)
    monkeypatch.setattr(pipeline, "load_config", lambda _root: Config)
    monkeypatch.setattr(pipeline, "bind_source", lambda _r, _s: pytest.fail("rebound"))
    data: dict[str, object] = {"ffmpeg": "/ffmpeg", "ffprobe": "/ffprobe"}
    assert pipeline.zero_origin_source(data, root) == (
        tmp_path / "deliveries/source-vertical/replay-42/source.mp4"
    )
    assert calls[0][:2] == (
        tmp_path / "deliveries/source-decodable/replay-42/source.mp4",
        tmp_path / "deliveries/source-vertical/replay-42",
    )


def test_a_bust_orientation_is_cut_out_between_the_decodable_and_lead_in_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The intake's measured window is what the recording is composed with, not a re-measurement."""
    root = edit_root(tmp_path)
    monkeypatch.undo()
    (root / "video-config.json").write_text(
        json.dumps({
            "version": 1,
            "orientation": {"aspect": [9, 16], "follow": "bust", "inset": [1400, 540, 520, 520]},
        }),
        encoding="utf-8",
    )  # fmt: skip
    calls: list[tuple[Path, Path, object, str, bool]] = []

    def prepared(
        source: Path,
        directory: Path,
        inset: object,
        *,
        ffmpeg: str,
        ffprobe: str,
        native: str,
        fitted: bool,
    ) -> Path:
        calls.append((source, directory, inset, native, fitted))
        return directory / source.name

    class Config:
        source = tmp_path / "source.mp4"
        storage_root: Path | None = tmp_path / "deliveries/youtube-x"

    monkeypatch.setattr(
        "replay.source_decodable.prepared", lambda source, directory, **_k: directory / source.name
    )
    monkeypatch.setattr("replay.source_bust.prepared", prepared)
    monkeypatch.setattr("replay.source_stack.prepared", lambda *_a, **_k: pytest.fail("stack"))
    monkeypatch.setattr("replay.source_vertical.prepared", lambda *_a, **_k: pytest.fail("crop"))
    monkeypatch.setattr("replay.source_lead_in.prepared", lambda source, *_a, **_k: source)
    monkeypatch.setattr(pipeline, "load_config", lambda _root: Config)
    monkeypatch.setattr(pipeline, "bind_source", lambda _r, _s: pytest.fail("rebound"))
    data: dict[str, object] = {"ffmpeg": "/ffmpeg", "ffprobe": "/ffprobe", "native": "/n"}
    assert pipeline.zero_origin_source(data, root) == (
        tmp_path / "deliveries/source-bust/replay-42/source.mp4"
    )
    assert calls == [
        (
            tmp_path / "deliveries/source-decodable/replay-42/source.mp4",
            tmp_path / "deliveries/source-bust/replay-42",
            (1400, 540, 520, 520),
            "/n",
            False,
        )
    ]


def test_a_screen_orientation_reaches_the_copy_as_a_fitted_picture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The screen pattern must be the copy ``prepare`` makes, not a 9:16 crop of it."""
    root = edit_root(tmp_path)
    monkeypatch.undo()
    (root / "video-config.json").write_text(
        json.dumps({
            "version": 1,
            "orientation": {
                "aspect": [9, 16], "follow": "bust", "inset": [1400, 540, 520, 520],
                "picture": "screen",
            },
        }),
        encoding="utf-8",
    )  # fmt: skip
    seen: list[bool] = []

    def prepared(
        source: Path,
        directory: Path,
        inset: object,
        *,
        ffmpeg: str,
        ffprobe: str,
        native: str,
        fitted: bool,
    ) -> Path:
        seen.append(fitted)
        return directory / source.name

    class Config:
        source = tmp_path / "source.mp4"
        storage_root: Path | None = tmp_path / "deliveries/youtube-x"

    monkeypatch.setattr(
        "replay.source_decodable.prepared", lambda source, directory, **_k: directory / source.name
    )
    monkeypatch.setattr("replay.source_bust.prepared", prepared)
    monkeypatch.setattr("replay.source_stack.prepared", lambda *_a, **_k: pytest.fail("stack"))
    monkeypatch.setattr("replay.source_vertical.prepared", lambda *_a, **_k: pytest.fail("crop"))
    monkeypatch.setattr("replay.source_lead_in.prepared", lambda source, *_a, **_k: source)
    monkeypatch.setattr(pipeline, "load_config", lambda _root: Config)
    monkeypatch.setattr(pipeline, "bind_source", lambda _r, _s: pytest.fail("rebound"))
    data: dict[str, object] = {"ffmpeg": "/ffmpeg", "ffprobe": "/ffprobe", "native": "/n"}
    pipeline.zero_origin_source(data, root)
    assert seen == [True]


def test_named_overlays_are_filled_in_the_decodable_copy_before_the_lead_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = edit_root(tmp_path)
    monkeypatch.undo()
    (root / "video-config.json").write_text(
        json.dumps({"version": 1, "cleanup": {"overlays": [[24, 268, 696, 64]]}}), encoding="utf-8"
    )
    cleanup = tmp_path / "clean-defaults.json"
    cleanup.write_text(json.dumps({"sttn": {"checkpointSHA256": "c"}}), encoding="utf-8")
    calls: list[tuple[Path, Path, object, object, str]] = []

    def prepared(
        source: Path, output: Path, boxes: object, *, sttn: object, ffmpeg: str, ffprobe: str,
        lease: str,
    ) -> Path:  # fmt: skip
        calls.append((source, output, boxes, sttn, lease))
        return output

    class Config:
        source = tmp_path / "source.mp4"
        storage_root: Path | None = tmp_path / "deliveries/youtube-x"

    monkeypatch.setattr(
        "replay.source_decodable.prepared", lambda source, directory, **_k: directory / source.name
    )
    monkeypatch.setattr("replay.source_overlay_clean.prepared", prepared)
    monkeypatch.setattr("replay.yolo_track.probe_video", lambda *_a: (720, 1280, 30))
    monkeypatch.setattr("replay.source_lead_in.prepared", lambda source, *_a, **_k: source)
    monkeypatch.setattr(pipeline, "load_config", lambda _root: Config)
    monkeypatch.setattr(pipeline, "bind_source", lambda _r, _s: pytest.fail("rebound"))
    data: dict[str, object] = {
        "ffmpeg": "/ffmpeg", "ffprobe": "/ffprobe", "references": {"cleanupDefaults": str(cleanup)},
    }  # fmt: skip
    copy = tmp_path / "deliveries/source-overlay-clean/replay-42/source.mp4"
    assert pipeline.zero_origin_source(data, root) == copy
    assert calls == [
        (tmp_path / "deliveries/source-decodable/replay-42/source.mp4", copy, [(24, 268, 696, 64)],
         {"checkpointSHA256": "c"}, "replay-42")
    ]  # fmt: skip


def test_caption_render_waits_on_compressor_without_a_gpu_lease() -> None:
    assert (
        frozenset(
            {
                "separation",
                "asr",
                "yolo-track",
                "onsets",
                "compose",
                "clips",
                "speech-edit",
            }
        )
        == pipeline.GPU_STEPS
    )


def test_compressor_leases_hold_one_render_at_a_time(tmp_path: Path) -> None:
    directory = pipeline.serial_leases("youtube-encode")
    assert directory == tmp_path / "compressor-leases"
    assert gpu_lease.settings(directory) == (1, ())
    first = gpu_lease.Waiter(directory, "1", start=1)
    held = first.try_acquire()
    assert held is not None
    second = gpu_lease.Waiter(directory, "2", start=2)
    assert second.try_acquire() is None
    second.close()
    gpu_lease.release(held)


def test_the_broadcast_comes_from_the_dated_original(monkeypatch: pytest.MonkeyPatch) -> None:
    original = Path("/originals/2026-10-21_18-30-00_JST_replay-2.mp4")
    monkeypatch.setattr(pipeline, "load_config", lambda _root: SimpleNamespace(source=original))
    assert pipeline.broadcast(Path("/edits/replay-2")) == 1792575000000000000


def test_the_lease_rank_serves_the_newest_broadcast_first(monkeypatch: pytest.MonkeyPatch) -> None:
    starts = {"replay-2": 1792575000000000000, "replay-1": 1792488600000000000}
    monkeypatch.setattr(pipeline, "broadcast", lambda root: starts[root.name])
    assert pipeline.lease_rank(Path("/edits/replay-2")) == 1207425000000000000
    assert pipeline.lease_rank(Path("/edits/replay-1")) == 1207511400000000000


def test_a_recording_without_a_dated_original_ranks_by_start_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time, "time_ns", lambda: 7)
    assert pipeline.lease_rank(edit_root(tmp_path)) == 7


def test_finish_shares_the_compose_lease(tmp_path: Path) -> None:
    assert pipeline.serial_leases("finish") == tmp_path / "compose-leases"


def test_composes_take_their_own_single_machine_wide_lease(tmp_path: Path) -> None:
    directory = pipeline.serial_leases("compose")
    assert directory == tmp_path / "compose-leases"
    assert gpu_lease.settings(directory) == (1, ())


def ml_stage(name: str) -> Stage:
    return Stage(
        name=name,
        command=("py", "-m", "x", name),
        inputs=(Path("/in.json"),),
        outputs=(Path("/out.json"),),
        timeout_seconds=1,
    )


def test_an_ml_step_holds_its_memory_reservation_and_gets_a_measured_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(memory_admission, "physical", lambda: 48 * 2**30)
    monkeypatch.setattr(memory_admission, "pressure", lambda: (95, 1))  # not this machine's
    directory = tmp_path / "memory-reservations"
    with ExitStack() as held:
        assert pipeline.admitted_command(ml_stage("asr"), "1", held) == ("py", "-m", "x", "asr")
        assert memory_admission.reserved(directory) == 6 * 2**30
    assert memory_admission.reserved(directory) == 0
    memory_admission.record_peak(directory, "onsets", 4 * 2**30)
    memory_admission.record_peak(directory, "onsets", 4 * 2**30)  # two runs measured
    with ExitStack() as held:
        assert pipeline.admitted_command(ml_stage("onsets"), "1", held) == (
            "/usr/bin/env",
            "PYTORCH_MPS_HIGH_WATERMARK_RATIO=0.2137",
            "PYTORCH_MPS_LOW_WATERMARK_RATIO=0.2137",
            "py", "-m", "x", "onsets",
        )  # fmt: skip
    with ExitStack() as held:
        assert pipeline.admitted_command(ml_stage("clocks"), "1", held) == (
            "py", "-m", "x", "clocks",
        )  # fmt: skip


def test_the_clips_step_reserves_its_model_footprint_until_measured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(memory_admission, "physical", lambda: 48 * 2**30)
    monkeypatch.setattr(memory_admission, "pressure", lambda: (95, 1))  # not this machine's
    directory = tmp_path / "memory-reservations"
    with ExitStack() as held:
        assert pipeline.admitted_command(ml_stage("clips"), "1", held) == ("py", "-m", "x", "clips")
        assert memory_admission.reserved(directory) == 30 * 2**30
    memory_admission.record_peak(directory, "clips", 22 * 2**30)
    with ExitStack() as held:
        pipeline.admitted_command(ml_stage("clips"), "1", held)
        assert memory_admission.reserved(directory) == 27.5 * 2**30  # measured x 1.25
    assert memory_admission.reserved(directory) == 0


def test_a_drained_run_exits_with_its_own_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    edit_root(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pipeline, "prepare", lambda *_a, **_k: None)

    def drained(*_a: object, **_k: object) -> None:
        raise StageError("Workflow stages failed: asr: StageError: Drained (drain) before asr")

    monkeypatch.setattr(pipeline, "run", drained)
    arguments = ["run", "42", "--defaults", str(defaults(tmp_path))]
    assert pipeline.main(arguments) == 1  # no drain was asked for: a failure
    priority.drain(tmp_path, "42", "drain")  # gpu_lease.root() is tmp_path / "gpu-leases"
    assert pipeline.main(arguments) == pipeline.DRAINED_EXIT
    assert capsys.readouterr().err.count("Drained (drain) before asr") == 2


def test_a_step_that_fails_while_drained_reports_the_drain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    pipeline.prepare("42", path, checkout=tmp_path)

    def drained_midway(*_a: object, **_k: object) -> None:
        priority.drain(tmp_path, "42", "relaunch")  # gpu_lease.root() is tmp_path / "gpu-leases"
        raise StageError("Stage command failed; inspect the log")

    monkeypatch.setattr(step_retry, "run_with_retry", drained_midway)
    with pytest.raises(StageError, match=r"Drained \(relaunch\) during audio-clock"):
        pipeline.run("42", path, checkout=tmp_path)


def test_a_step_runs_from_a_code_snapshot_once_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(code_snapshot, "root", lambda: tmp_path / "snapshots")
    with ExitStack() as held:
        assert pipeline.snapshotted("paging", held) == ()
    (tmp_path / "snapshots").mkdir()
    (tmp_path / "snapshots" / "settings.json").write_text('{"enabled": true}', "utf-8")
    monkeypatch.setattr(
        code_snapshot, "materialise", lambda _package: ("ab" * 32, tmp_path / "snapshots" / "x")
    )
    (tmp_path / "snapshots" / "x").mkdir()
    with ExitStack() as held:
        assert pipeline.snapshotted("paging", held) == (
            f"PYTHONPATH={tmp_path / 'snapshots' / 'x'}",
            "REPLAY_CODE_SNAPSHOT=" + "ab" * 32,
            f"REPLAY_REPOSITORY_ROOT={Path(pipeline.__file__).resolve().parents[2]}",
        )
        assert len(list((tmp_path / "snapshots").glob("x.in-use.*"))) == 1
        assert pipeline.snapshotted("caption-render", held) == ()
    assert list((tmp_path / "snapshots").glob("x.in-use.*")) == []


def test_defaults_may_turn_native_caption_rendering_on(tmp_path: Path) -> None:
    path = defaults(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    native = {"binary": "/b", "binarySha256": "a" * 64, "floor": "/f.json", "sample": 2,
              "workers": 2}  # fmt: skip
    data["captions"]["nativeRender"] = native
    data["captions"]["voiceLoudness"] = {"targetLufs": -18, "truePeakDbtp": -1}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert pipeline.load_defaults(path) == data
    data["captions"]["unknown"] = {}
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ReplayError, match="Incomplete caption pipeline defaults"):
        pipeline.load_defaults(path)


def test_retirement_settings_live_beside_the_defaults(tmp_path: Path) -> None:
    path = defaults(tmp_path)
    assert pipeline.retirement_settings(path) == retirement.Settings()
    settings = path.with_name(pipeline.RETIREMENT_SETTINGS)
    settings.write_text(
        '{"version": 1, "retainIntermediates": true, "retirementHold": ["replay-7"]}',
        encoding="utf-8",
    )
    assert pipeline.retirement_settings(path) == retirement.Settings(
        retain=True, hold=("replay-7",)
    )
    settings.write_text('{"version": 1, "other": 1}', encoding="utf-8")
    with pytest.raises(ReplayError, match="Unsupported retirement settings"):
        pipeline.retirement_settings(path)
    settings.write_text('{"version": 1, "retainIntermediates": "yes"}', encoding="utf-8")
    with pytest.raises(ReplayError, match="must be a boolean"):
        pipeline.retirement_settings(path)
    settings.write_text('{"version": 1, "retirementHold": [""]}', encoding="utf-8")
    with pytest.raises(ReplayError, match="edit-root name"):
        pipeline.retirement_settings(path)


def test_a_finished_run_retires_and_a_later_run_forces_what_a_step_needs_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    layout = pipeline.prepare("42", path, checkout=tmp_path)
    calls: list[object] = []

    def retire(_pipeline: object, settings: object) -> dict[str, object]:
        calls.append(settings)
        return {"bytes": 0}

    monkeypatch.setattr(retirement, "retire", retire)
    pipeline.run("42", path, checkout=tmp_path)
    assert calls == [retirement.Settings()]
    assert 'retirement: {"bytes": 0}' in capsys.readouterr().out
    gone = tmp_path / "gone.mov"
    (layout.steps / retirement.RECORD).write_text(
        json.dumps({"version": 1, "retired": [
            {"category": "cleaned-source", "path": str(gone), "producer": "cleanup",
             "consumers": ["cleanup", "compose"]},
        ]}),
        encoding="utf-8",
    )  # fmt: skip
    # Nothing to run: nothing is forced.
    assert set(pipeline.run("42", path, checkout=tmp_path).values()) == {"reused"}
    # Published, compose's redo may not force cleanup (outside its scope): nothing is removed.
    with pytest.raises(ReplayError, match=r"cleanup \(for compose\) outside this redo's scope"):
        pipeline.run("42", path, checkout=tmp_path, forcing=pipeline.Forcing(("compose",)))
    assert (layout.steps / "compose.json").is_file()
    assert (layout.steps / "cleanup.json").is_file()
    # Unpublished, the redo forces the producer as before.
    (layout.steps / "publish.json").unlink()
    results = pipeline.run("42", path, checkout=tmp_path, forcing=pipeline.Forcing(("compose",)))
    out = capsys.readouterr().out
    assert f"retired intermediates: forcing cleanup for compose ({gone})" in out
    assert results["cleanup"] == "completed"
    assert results["compose"] == "completed"
    assert results["separation"] == "reused"


def test_step_progress_counts_output_files_bytes_and_the_step_logs(tmp_path: Path) -> None:
    outputs = tmp_path / "out"
    (outputs / "part").mkdir(parents=True)
    (outputs / "part" / "a.bin").write_bytes(b"12345")
    single = tmp_path / "receipt.json"
    single.write_bytes(b"{}")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "compose.log").write_bytes(b"abc")
    (logs / "other.log").write_bytes(b"ignored")
    progress = pipeline.step_progress([outputs, single, tmp_path / "missing"], logs, "compose")
    assert progress == (1 + 5) + (1 + 2) + (1 + 3)
    (outputs / "part" / "b.bin").write_bytes(b"x")
    assert pipeline.step_progress([outputs], logs, "compose") == (1 + 5) + (1 + 1) + (1 + 3)


def test_every_step_is_bounded_by_progress_under_the_outer_cap() -> None:
    assert (
        set(pipeline.IDLE_SECONDS)
        == set(pipeline.TIMEOUTS)
        == set(pipeline.ORDER) | {"retire-intermediates"}
    )
    assert set(pipeline.TIMEOUTS.values()) == {pipeline.OUTER_CAP}
    layout = pipeline.Layout(Path("/checkout/edits/work/recordings/replay-1"))
    # Every step's stage is valid: stages.Stage refuses a timeout over 24 h (10-26 regression).
    assert [
        pipeline.stage_of(layout, "py", name).timeout_seconds for name in pipeline.TIMEOUTS
    ] == [24 * pipeline.HOUR] * len(pipeline.TIMEOUTS)
    assert max(pipeline.IDLE_SECONDS.values()) == 2 * pipeline.HOUR
    assert pipeline.IDLE_SECONDS["cleanup"] == pipeline.HOUR


def test_a_video_config_glossary_replaces_the_defaults(tmp_path: Path) -> None:
    root = edit_root(tmp_path)
    (root / "video-config.json").write_text(
        '{"version": 1, "asrGlossary": ["/g/video.json"]}', encoding="utf-8"
    )
    layout = pipeline.prepare("42", defaults(tmp_path, asrGlossary=["/g/common.json"]),
                              checkout=tmp_path)  # fmt: skip
    written = json.loads(layout.pipeline.read_text("utf-8"))
    assert written["asrGlossary"] == ["/g/video.json"]


def test_forcing_outside_a_run_refuses_receipts_the_published_evidence_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    layout = pipeline.prepare("42", path, checkout=tmp_path)
    pipeline.run("42", path, checkout=tmp_path)
    loaded = recording_steps.load(layout.pipeline)
    receipt = loaded.steps / "placement.json"
    monkeypatch.setattr(pipeline, "published_evidence", lambda _pipeline: {receipt})
    with pytest.raises(ReplayError, match="placement.json"):
        pipeline.apply_forcing(loaded, pipeline.Forcing(("placement",)))
    assert receipt.is_file()
    removed = pipeline.apply_forcing(loaded, pipeline.Forcing(("placement",)), rerun=True)
    assert str(receipt) in [item["path"] for item in removed]


def test_retired_producers_are_not_forced_past_the_published_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    layout = pipeline.prepare("42", path, checkout=tmp_path)
    pipeline.run("42", path, checkout=tmp_path)
    loaded = recording_steps.load(layout.pipeline)
    receipt = loaded.steps / "compose.json"
    monkeypatch.setattr(pipeline, "published_evidence", lambda _pipeline: {receipt})
    monkeypatch.setattr(
        retirement, "forced_producers",
        lambda _pipeline, _pending: [("cleanup", "compose", tmp_path / "gone.mov")],
    )  # fmt: skip
    with pytest.raises(ReplayError, match="compose.json"):
        pipeline.force_retired_producers(loaded, ("compose",))
    assert receipt.is_file()


def test_unpublished_recordings_have_no_published_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    layout = pipeline.prepare("42", path, checkout=tmp_path)
    assert pipeline.published_evidence(recording_steps.load(layout.pipeline)) == set()


def published_without(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, added: str) -> Path:
    """A published fake recording whose receipts were computed before ``added`` existed."""
    path = fake_steps(tmp_path, monkeypatch)
    layout = pipeline.prepare("42", path, checkout=tmp_path)
    pipeline.run("42", path, checkout=tmp_path)
    loaded = recording_steps.load(layout.pipeline)
    (layout.steps / f"{added}.json").unlink()
    marker = layout.steps / recording_steps.LEGACY / f"{added}.json"
    marker.parent.mkdir()
    marker.write_text("{}", encoding="utf-8")
    for name in pipeline.DEPENDENCIES:  # rebind every later receipt without it, in graph order
        receipt = layout.steps / f"{name}.json"
        if receipt.is_file():
            data = json.loads(receipt.read_text(encoding="utf-8"))
            data["inputs"] = recording_steps.inputs(loaded, name, pipeline.graph_of(name))
            receipt.write_text(json.dumps(data), encoding="utf-8")
    marker.unlink()
    (layout.steps / "ran.txt").unlink()
    return path


def test_a_redo_of_a_published_recording_runs_only_its_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 10-29 (a YouTube recording): voice-repair, added after publication, read a retired voice;
    # `redo --from clips` forced separation and removed the delivery's receipts and render.
    path = published_without(tmp_path, monkeypatch, "voice-repair")
    steps_dir = tmp_path / "edits/work/recordings/replay-42/steps"
    (steps_dir / retirement.RECORD).write_text(
        json.dumps({"version": 1, "retired": [
            {"category": "separated-voice", "path": str(tmp_path / "vocals.wav"),
             "producer": "separation", "consumers": ["voice-repair", "paging"]},
        ]}),
        encoding="utf-8",
    )  # fmt: skip
    receipts = sorted(p.name for p in steps_dir.glob("*.json"))
    capsys.readouterr()
    results = pipeline.run("42", path, checkout=tmp_path, forcing=pipeline.Forcing(("clips",)))
    out = capsys.readouterr().out
    assert ran(tmp_path) == ["clips", "speech-edit"]
    assert results["clips"] == "completed"
    assert results["voice-repair"] == "skipped"
    assert {name for name, result in results.items() if result == "completed"} == {
        "clips",
        "speech-edit",
    }
    assert "not applicable: voice-repair (added after the published receipts of" in out
    assert "retired intermediates" not in out
    forced = [line for line in out.splitlines() if line.startswith("forced:")]
    assert forced and all("clips" in line or "speech-edit" in line for line in forced)
    assert sorted(p.name for p in steps_dir.glob("*.json")) == receipts
    assert (steps_dir / recording_steps.LEGACY / "voice-repair.json").is_file()


def test_a_plain_run_of_a_published_recording_never_runs_a_later_added_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = published_without(tmp_path, monkeypatch, "voice-repair")
    results = pipeline.run("42", path, checkout=tmp_path)
    assert results["voice-repair"] == "skipped"
    assert set(results.values()) == {"reused", "skipped"}
    assert not (tmp_path / "edits/work/recordings/replay-42/steps/ran.txt").exists()


def test_a_redo_including_the_added_step_runs_it_and_clears_its_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = published_without(tmp_path, monkeypatch, "voice-repair")
    pipeline.run("42", path, checkout=tmp_path)  # marks it
    marker = tmp_path / "edits/work/recordings/replay-42/steps" / recording_steps.LEGACY
    assert (marker / "voice-repair.json").is_file()
    results = pipeline.run(
        "42", path, checkout=tmp_path, forcing=pipeline.Forcing(("voice-repair",))
    )
    assert results["voice-repair"] == "completed"
    assert results["separation"] == "reused"
    assert not (marker / "voice-repair.json").exists()


def test_a_redo_of_a_published_recording_leaves_a_missing_step_outside_its_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    layout = pipeline.prepare("42", path, checkout=tmp_path)
    pipeline.run("42", path, checkout=tmp_path)
    (layout.steps / "retire-renders.json").unlink()  # a leaf without dependents' receipts
    results = pipeline.run("42", path, checkout=tmp_path, forcing=pipeline.Forcing(("clips",)))
    assert results["retire-renders"] == "skipped"
    assert results["clips"] == "completed"
    assert not (layout.steps / recording_steps.LEGACY / "retire-renders.json").exists()


def test_an_unpublished_redo_from_cut_plan_keeps_the_normal_behaviour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    layout = pipeline.prepare("42", path, checkout=tmp_path)
    pipeline.run("42", path, checkout=tmp_path)
    (layout.steps / "publish.json").unlink()
    (layout.steps / "retire-renders.json").unlink()
    results = pipeline.run("42", path, checkout=tmp_path, forcing=pipeline.Forcing(("cut-plan",)))
    assert results["cut-plan"] == "completed"
    assert results["publish"] == "completed"
    assert results["separation"] == "reused"
    assert results["retire-renders"] == "completed"
    assert "skipped" not in results.values()


def test_the_youtube_encode_starts_before_the_summary_and_the_clips() -> None:
    assert pipeline.SCHEDULE["summarize"] == ("publish", "caption-plan", "youtube-encode")
    assert pipeline.SCHEDULE["summary"] == ("upload", "summarize")
    assert pipeline.SCHEDULE["clips"] == ("upload", "summary", "youtube-master")
    assert pipeline.SCHEDULE["youtube-master"] == ("youtube-encode", "caption-plan", "summary")


def test_a_speech_edit_binds_the_clips_it_waits_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fake_steps(tmp_path, monkeypatch)
    layout = pipeline.prepare("42", path, checkout=tmp_path)
    pipeline.run("42", path, checkout=tmp_path)
    loaded = recording_steps.load(layout.pipeline)
    bound = recording_steps.inputs(loaded, "speech-edit", pipeline.graph_of("speech-edit"))
    assert str(layout.steps / "clips.json") in bound
    (layout.steps / "clips.json").unlink()
    with pytest.raises(ReplayError, match="step has not passed; speech-edit waits for it"):
        recording_steps.inputs(loaded, "speech-edit", pipeline.graph_of("speech-edit"))


def test_a_step_waits_for_a_volume_that_went_away_and_comes_back(
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = {"/Volumes/m.2-ssd": volume_events.Volume("uuid-1", 7)}
    away = {"before": before, "now": {}}
    waits: list[dict[str, volume_events.Volume]] = []

    def current() -> dict[str, volume_events.Volume]:
        return away["now"]

    def wait(snapshot: dict[str, volume_events.Volume]) -> str | None:
        waits.append(snapshot)
        away["now"] = before
        return None

    pipeline.wait_for_volumes("youtube-encode", before, current=current, wait=wait)
    assert waits == [before]
    out = capsys.readouterr().out
    assert "waiting for it" in out
    assert "the volume is back" in out


def test_a_step_refuses_when_the_volume_never_returns() -> None:
    before = {"/Volumes/m.2-ssd": volume_events.Volume("uuid-1", 7)}
    with pytest.raises(StageError, match="did not return"):
        pipeline.wait_for_volumes(
            "youtube-encode", before, current=dict, wait=lambda _snapshot: "away"
        )


def test_a_step_runs_at_once_when_every_volume_is_still_there() -> None:
    before = {"/Volumes/m.2-ssd": volume_events.Volume("uuid-1", 7)}
    pipeline.wait_for_volumes(
        "youtube-encode",
        before,
        current=lambda: before,
        wait=lambda _snapshot: pytest.fail("waited although every volume was mounted"),
    )


def test_write_captions_applies_a_changed_compose_workers(tmp_path: Path) -> None:
    """A changed render concurrency is a runtime knob: it applies instead of blocking a relaunch."""
    path = tmp_path / "captions.json"
    pipeline.write_captions(path, {"version": 1, "compose": {"server": "s", "workers": 1}})
    pipeline.write_captions(path, {"version": 1, "compose": {"server": "s", "workers": 3}})
    assert json.loads(path.read_text(encoding="utf-8"))["compose"]["workers"] == 3


def test_write_captions_refuses_another_changed_setting(tmp_path: Path) -> None:
    """Any other difference still refuses, so a real setup conflict is not silently overwritten."""
    path = tmp_path / "captions.json"
    pipeline.write_captions(path, {"version": 1, "placement": {"x": 1}})
    with pytest.raises(ReplayError):
        pipeline.write_captions(path, {"version": 1, "placement": {"x": 2}})
