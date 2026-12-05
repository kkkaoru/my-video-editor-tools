"""Colab GPU remote host: SSH ProxyCommand, Linux CUDA offload for STTN and Real-ESRGAN."""

import shutil
import subprocess
from pathlib import Path

import pytest

from replay import colab_remote, face_columns_remote, sttn_remote
from replay.core import ReplayError


def test_the_colab_pool_is_sized_from_the_work_left(tmp_path: Path) -> None:
    work = tmp_path / "work"
    folder = work / "clean-7708699243012574004-v1"
    (folder / "configs").mkdir(parents=True)
    for index in range(40):
        (folder / "configs" / f"chunk-{index:05d}.json").write_text("{}", encoding="utf-8")
    for index in range(16):
        (folder / "state" / f"chunk-{index:05d}").mkdir(parents=True)
        (folder / "state" / f"chunk-{index:05d}" / "chunk-receipt.json").write_text(
            "{}", encoding="utf-8"
        )
    assert colab_remote.remaining_chunks(work) == 24
    # 24 chunks left: one host per 12 chunks, never more than the account's limit.
    assert colab_remote.wanted_hosts(24) == 2
    assert colab_remote.wanted_hosts(12) == 1
    assert colab_remote.wanted_hosts(0) == 0
    assert colab_remote.wanted_hosts(400) == colab_remote.MAX_COLAB_HOSTS
    with pytest.raises(ReplayError):
        colab_remote.scale(colab_remote.MAX_COLAB_HOSTS + 1, checkout=tmp_path)


def test_scale_starts_and_stops_only_what_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    colab = tmp_path / "colab"
    colab.write_text("", encoding="utf-8")
    monkeypatch.setattr(colab_remote, "colab_binary", lambda explicit=None: colab)
    monkeypatch.setattr(colab_remote, "active_sessions", lambda _colab: {"replay-gpu"})
    started: list[tuple[str, str]] = []
    stopped: list[str] = []

    def prepare(**kw: str) -> int:
        started.append((kw["session"], kw["alias"]))
        return 0

    def stop(**kw: str) -> int:
        stopped.append(kw["session"])
        return 0

    monkeypatch.setattr(colab_remote, "prepare", prepare)
    monkeypatch.setattr(colab_remote, "ensure_ssh_config", lambda **_kw: tmp_path / "cfg")
    monkeypatch.setattr(colab_remote, "ensure_session", lambda *_a, **_kw: None)
    monkeypatch.setattr(colab_remote, "stop", stop)

    assert colab_remote.scale(2, checkout=tmp_path, balance=30.0) == ["started replay-gpu2"]
    assert started == [("replay-gpu2", "colab-replay2")]
    assert colab_remote.scale(0, checkout=tmp_path, balance=30.0) == ["stopped replay-gpu"]
    assert stopped == ["replay-gpu"]
    assert colab_remote.scale(1, checkout=tmp_path, balance=30.0) == []  # nothing to change
    # No compute units: the running runtime is stopped and nothing is started.
    assert colab_remote.scale(2, checkout=tmp_path, balance=0.0) == ["stopped replay-gpu"]
    assert started == [("replay-gpu2", "colab-replay2")]


def test_the_compute_unit_balance_caps_the_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    colab = tmp_path / "colab"
    colab.write_text("", encoding="utf-8")
    reported = {"stdout": "Current balance: 5.50 compute units\nUsage rate: 0.00/hr\n"}

    def usage(*_a: object, **_kw: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 0, reported["stdout"], "")

    monkeypatch.setattr("replay.colab_remote.subprocess.run", usage)
    assert colab_remote.compute_units(colab) == 5.5
    # One runtime per unit, never more than the account's limit, none once spent.
    assert colab_remote.affordable_hosts(0.0) == 0
    assert colab_remote.affordable_hosts(0.99) == 0
    assert colab_remote.affordable_hosts(1.0) == 1
    assert colab_remote.affordable_hosts(5.5) == colab_remote.MAX_COLAB_HOSTS
    assert colab_remote.affordable_hosts(500.0) == colab_remote.MAX_COLAB_HOSTS

    reported["stdout"] = "Usage rate: 0.00/hr\n"
    with pytest.raises(ReplayError):
        colab_remote.compute_units(colab)

    def failed(*_a: object, **_kw: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 1, "", "not signed in")

    monkeypatch.setattr("replay.colab_remote.subprocess.run", failed)
    with pytest.raises(ReplayError, match="not signed in"):
        colab_remote.compute_units(colab)


def test_a_cpu_only_runtime_is_replaced_instead_of_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    colab = tmp_path / "colab"
    colab.write_text("", encoding="utf-8")
    listed = "[replay-gpu2] m-1 | Hardware: CPU | Shape: Standard | Variant: DEFAULT"
    ran: list[list[str]] = []

    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        ran.append(command)
        return subprocess.CompletedProcess(command, 0, listed if "sessions" in command else "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    # A CPU runtime cannot run a chunk: it is not a host, and asking for it replaces it.
    assert colab_remote.sessions(colab) == {"replay-gpu2": "CPU"}
    assert colab_remote.active_sessions(colab) == set()
    colab_remote.ensure_session(colab, "replay-gpu2", gpu="L4")
    assert ["stop", "-s", "replay-gpu2"] in [c[1:4] for c in ran]
    assert ran[-1][1:] == ["new", "-s", "replay-gpu2", "--gpu", "L4"]


def test_a_new_session_waits_for_its_accelerator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    colab = tmp_path / "colab"
    colab.write_text("", encoding="utf-8")
    waits: list[object] = []

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        waits.append(kwargs.get("timeout"))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(colab_remote, "sessions", lambda _colab: {})
    colab_remote.ensure_session(colab, "replay-gpu2", gpu="L4")
    # An L4 assignment queues for minutes: a 120 s cap killed a real start (2026-12-05).
    assert waits[-1] == colab_remote.SESSION_START_SECONDS


def test_ssh_config_block_is_idempotent_and_preserves_other_hosts(tmp_path: Path) -> None:
    cfg = tmp_path / "ssh_config"
    cfg.write_text("Host existing\n    HostName example.com\n", encoding="utf-8")
    colab = Path("/usr/local/bin/colab")

    colab_remote.ensure_ssh_config(
        alias="colab-replay", session="replay-gpu", colab=colab, config_path=cfg
    )
    first = cfg.read_text(encoding="utf-8")
    assert "Host existing" in first
    assert "ProxyCommand /usr/local/bin/colab ssh --proxy-mode -s replay-gpu" in first
    # One proxy client per runtime: every session multiplexes through one master connection.
    assert "ControlMaster auto" in first
    assert "ControlPath ~/.ssh/replay-control-%C" in first
    assert (cfg.stat().st_mode & 0o777) == 0o600

    # Updating the same alias replaces the block without duplicating it.
    colab_remote.ensure_ssh_config(
        alias="colab-replay", session="other-gpu", colab=colab, config_path=cfg
    )
    second = cfg.read_text(encoding="utf-8")
    assert second.count("Host colab-replay") == 1
    assert "ProxyCommand /usr/local/bin/colab ssh --proxy-mode -s other-gpu" in second
    assert "Host existing" in second


def test_invalid_session_or_alias_or_gpu_is_refused(tmp_path: Path) -> None:
    for bad in ("bad name", "../evil", "", "a;rm"):
        with pytest.raises(ReplayError):
            colab_remote.validate_name(bad, "Colab session")
    with pytest.raises(ReplayError):
        colab_remote.ensure_session(Path("/bin/colab"), "replay-gpu", gpu="V100")


def test_linux_remote_commands_and_sttn_serve_select_cuda_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cmd = face_columns_remote.command(
        "part-000", ["ffmpeg", "-c:v", "libx264", "-crf", "18", "out.mp4"], linux=True
    )
    assert "cd replay-offload" in cmd
    assert (
        "python3 -B -m replay.face_columns_sr jobs/part-000.json --engines rocm --windows-in" in cmd
    )
    assert "| ffmpeg -c:v libx264 -crf 18 parts/part-000.mp4" in cmd

    face_columns_remote._LINUX_HOSTS["colab-replay"] = True
    try:
        calls: list[list[str]] = []

        def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, "ready\n", "")

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert face_columns_remote.ready("colab-replay")
        assert ".linux-cuda" in calls[0][-1]

        face_columns_remote.release("colab-replay", "part-000")
        assert "pkill -f 'jobs/part-000.json'" in calls[1][-1]
    finally:
        face_columns_remote._LINUX_HOSTS.pop("colab-replay", None)

    assert "python3 -B -m replay.sttn_remote serve sttn" in sttn_remote.SERVE_LINUX


def test_prepare_stages_code_and_sttn_weights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "repo"
    src = checkout / "src" / "replay"
    src.mkdir(parents=True)
    for name in colab_remote.REMOTE_CODE:
        (src / name).write_text("# code", encoding="utf-8")
    models = tmp_path / "sttn"
    models.mkdir()
    for name in sttn_remote.FILES:
        (models / name).write_bytes(b"weights")
    colab = tmp_path / "colab"
    colab.write_text("", encoding="utf-8")
    ssh_cfg = tmp_path / "ssh_config"

    ran: list[list[str]] = []
    copied: list[tuple[list[str], str]] = []

    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        ran.append(command)
        if "sessions" in command:
            stdout = "[replay-gpu]"
        elif "echo ready" in command[-1]:
            stdout = "ready\n"
        elif "echo linux" in command[-1]:
            stdout = "linux\n"
        else:
            stdout = ""
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        face_columns_remote, "copy", lambda sources, target: copied.append((list(sources), target))
    )

    colab_remote.prepare(
        checkout=checkout,
        session="replay-gpu",
        gpu="L4",
        alias="colab-replay",
        colab_path=colab,
        ssh_config=ssh_cfg,
        sttn_dir=models,
    )
    assert "Host colab-replay" in ssh_cfg.read_text(encoding="utf-8")
    assert len(copied) == 2
    assert copied[0][1] == "colab-replay:replay-offload/src/replay/"
    assert copied[1][1] == "colab-replay:replay-offload/sttn/"


def test_the_colab_binary_is_found_or_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    explicit = tmp_path / "colab"
    assert colab_remote.colab_binary(explicit) == explicit
    monkeypatch.setattr(shutil, "which", lambda name: "/opt/colab")
    assert colab_remote.colab_binary() == Path("/opt/colab")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(colab_remote, "DEFAULT_COLAB", tmp_path / "home-colab")
    with pytest.raises(ReplayError, match="colab CLI not found"):
        colab_remote.colab_binary()
    (tmp_path / "home-colab").write_text("", encoding="utf-8")
    assert colab_remote.colab_binary() == tmp_path / "home-colab"


def test_sessions_refuses_a_failed_listing_and_reads_unknown_hardware(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    colab = tmp_path / "colab"

    def failing(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, "", "boom")

    monkeypatch.setattr(subprocess, "run", failing)
    with pytest.raises(ReplayError, match="colab sessions failed: boom"):
        colab_remote.sessions(colab)

    def listed(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        out = "noise\n[replay-gpu] m-1 | Shape: Standard\n[replay-gpu2] m-2 | Hardware: L4\n"
        return subprocess.CompletedProcess(command, 0, out, "")

    monkeypatch.setattr(subprocess, "run", listed)
    assert colab_remote.sessions(colab) == {"replay-gpu": "unknown", "replay-gpu2": "L4"}
    assert colab_remote.session_active(colab, "replay-gpu2")
    assert not colab_remote.session_active(colab, "replay-gpu9")


def test_a_work_folder_without_chunks_owes_nothing(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "clean-empty" / "state").mkdir(parents=True)
    assert colab_remote.remaining_chunks(work) == 0


def test_prepare_asks_for_high_memory_and_refuses_an_unready_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "repo"
    (checkout / "src" / "replay").mkdir(parents=True)
    for name in colab_remote.REMOTE_CODE:
        (checkout / "src" / "replay" / name).write_text("# code", encoding="utf-8")
    models = tmp_path / "sttn"
    models.mkdir()
    for name in sttn_remote.FILES:
        (models / name).write_bytes(b"weights")
    colab = tmp_path / "colab"
    colab.write_text("", encoding="utf-8")
    ran: list[list[str]] = []

    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        ran.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(face_columns_remote, "copy", lambda sources, target: None)
    monkeypatch.setattr(colab_remote, "ensure_ssh_config", lambda **_kw: tmp_path / "cfg")
    monkeypatch.setattr(face_columns_remote, "ready", lambda alias: False)
    with pytest.raises(ReplayError, match="did not pass readiness"):
        colab_remote.prepare(
            checkout=checkout,
            colab_path=colab,
            ssh_config=tmp_path / "cfg",
            sttn_dir=models,
            high_mem=True,
        )
    assert [c for c in ran if "new" in c][0][-1] == "--high-mem"
    (models / sttn_remote.FILES[0]).unlink()
    with pytest.raises(ReplayError, match="Missing STTN model file"):
        colab_remote.prepare(
            checkout=checkout, colab_path=colab, ssh_config=tmp_path / "cfg", sttn_dir=models
        )


def test_the_command_line_prepares_reports_and_scales(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    colab = tmp_path / "colab"
    colab.write_text("", encoding="utf-8")
    monkeypatch.setattr(colab_remote, "colab_binary", lambda explicit=None: colab)
    prepared: list[tuple[str, str, str, bool]] = []
    monkeypatch.setattr(
        colab_remote,
        "prepare",
        lambda **kw: prepared.append((kw["session"], kw["gpu"], kw["alias"], kw["high_mem"])),
    )
    monkeypatch.setattr(colab_remote, "status", lambda **kw: 0)
    monkeypatch.setattr(colab_remote, "stop", lambda **kw: 0)
    monkeypatch.setattr(colab_remote, "remaining_chunks", lambda work: 30)
    monkeypatch.setattr(colab_remote, "compute_units", lambda _colab: 0.0)
    monkeypatch.setattr(colab_remote, "scale", lambda wanted, **kw: [f"started {wanted}"])

    assert colab_remote.main(["prepare", "--high-mem"]) == 0
    assert capsys.readouterr().out == "ready: colab-replay (session=replay-gpu, gpu=L4)\n"
    assert prepared == [("replay-gpu", "L4", "colab-replay", True)]
    assert colab_remote.main(["status"]) == 0
    assert colab_remote.main(["stop"]) == 0
    assert colab_remote.main(["scale", "--wanted", "1"]) == 0
    assert (
        capsys.readouterr().out == "colab hosts: 0 (chunks left 30, balance 0.00 CU); started 0\n"
    )
    assert colab_remote.main(["scale"]) == 0  # no --wanted: sized from the work left
    assert (
        capsys.readouterr().out == "colab hosts: 0 (chunks left 30, balance 0.00 CU); started 0\n"
    )
    # The balance caps the pool: the work left asks for two, one unit pays for one.
    monkeypatch.setattr(colab_remote, "compute_units", lambda _colab: 1.0)
    assert colab_remote.main(["scale"]) == 0
    assert (
        capsys.readouterr().out == "colab hosts: 1 (chunks left 30, balance 1.00 CU); started 1\n"
    )


def test_a_failing_command_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(**_kw: object) -> int:
        raise ReplayError("no colab")

    monkeypatch.setattr(colab_remote, "stop", boom)
    assert colab_remote.main(["stop"]) == 1
    assert capsys.readouterr().out == "colab-remote: no colab\n"
