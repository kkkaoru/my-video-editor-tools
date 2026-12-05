"""Ordered compute backends across Mac, My-Win, and Google Colab."""

import json
import subprocess
from pathlib import Path

import pytest

from replay import face_columns_remote as remote
from replay import gpu_lease, remote_orchestra
from replay.core import ReplayError


def test_order_normalizes_aliases_and_always_keeps_mac_as_fallback(tmp_path: Path) -> None:
    cfg = tmp_path / "settings.json"
    saved = remote_orchestra.save_order(["google-colab", "my-win"], path=cfg)
    assert saved == ("colab-replay", "my-win", "mac")
    assert remote_orchestra.load_order(path=cfg, environ={}) == ("colab-replay", "my-win", "mac")
    assert (cfg.stat().st_mode & 0o777) == 0o600

    # Env override wins over the stored order.
    assert remote_orchestra.load_order(path=cfg, environ={remote.ENV: "my-win, colab-replay"}) == (
        "my-win",
        "colab-replay",
        "mac",
    )

    with pytest.raises(ReplayError):
        remote_orchestra.validated_order([])
    with pytest.raises(ReplayError):
        remote_orchestra.normalize("bad host")


def test_first_ready_remote_follows_the_configured_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "settings.json"
    remote_orchestra.save_order(["my-win", "colab-replay", "mac"], path=cfg)
    ready_set = {"colab-replay"}
    monkeypatch.setattr(remote, "ready", lambda host: host in ready_set)

    assert remote_orchestra.ready_backends(("my-win", "colab-replay", "mac")) == [
        "colab-replay",
        "mac",
    ]
    # my-win is offline, so colab-replay is chosen; when my-win comes online, it wins.
    assert remote_orchestra.first_ready_remote(path=cfg, environ={}) == "colab-replay"
    ready_set.add("my-win")
    assert remote_orchestra.first_ready_remote(path=cfg, environ={}) == "my-win"


def test_safe_capacity_respects_vram_ram_cpu_and_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert remote_orchestra.safe_capacity(15.8, 25.8) == 4  # my-win: 15.8 * 0.7 / 2.5
    assert remote_orchestra.safe_capacity(22.0, 45.0) == 5  # Colab L4: capped at MAX_CAPACITY
    assert remote_orchestra.safe_capacity(5.0, 25.8) == 1  # 5 * 0.7 / 2.5 = 1
    assert remote_orchestra.safe_capacity(11.0, 25.8) == 3  # 11 * 0.7 / 2.5 = 3
    assert remote_orchestra.safe_capacity(20.0, 4.0) == 1  # RAM-bound
    assert remote_orchestra.safe_capacity(15.8, 25.8, cpu_percent=90.0) == 1  # CPU-throttled
    assert remote_orchestra.safe_capacity(15.8, 1.5) == 0  # OOM guard: pauses new work

    monkeypatch.setattr(gpu_lease, "root", lambda: tmp_path / "gpu-leases")
    written = remote_orchestra.set_capacity("my-win", 2)
    assert written.read_text(encoding="utf-8") == '{"capacity": 2}\n'
    with pytest.raises(ReplayError):
        remote_orchestra.set_capacity("my-win", 99)

    remote_orchestra._LAST_PROBED.clear()
    monkeypatch.setattr(remote, "is_linux", lambda _h: False)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_k: type("R", (), {"returncode": 0, "stdout": "25.8,18.5\n"})(),
    )
    assert remote_orchestra.refresh_host_capacity("my-win", now=100.0) == 4
    assert (tmp_path / "remote-my-win" / "settings.json").read_text() == '{"capacity": 4}\n'
    # Rate-limited: a second call within 30s does not re-probe.
    assert remote_orchestra.refresh_host_capacity("my-win", now=105.0) is None

    # Linux/Colab host: probes live free VRAM, RAM, and CPU load.
    remote_orchestra._LAST_PROBED.clear()
    monkeypatch.setattr(remote, "is_linux", lambda _h: True)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_k: type("R", (), {"returncode": 0, "stdout": "22.10,45.00,12.0\n"})(),
    )
    # A Colab runtime's capacity is a constant: its tunnel is multiplexed, so three streams fit.
    assert remote_orchestra.refresh_host_capacity("colab-replay", now=200.0) == 3
    assert (tmp_path / "remote-colab-replay" / "settings.json").read_text() == '{"capacity": 3}\n'


def test_cli_sets_order_and_reports_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gpu_lease, "root", lambda: tmp_path / "gpu-leases")
    monkeypatch.setattr(remote, "ready", lambda host: host == "colab-replay")
    assert remote_orchestra.main(["order", "colab", "my-win", "mac"]) == 0
    assert "order: colab-replay, my-win, mac" in capsys.readouterr().out
    assert remote_orchestra.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "colab-replay: ready" in out
    assert "my-win: offline" in out
    assert "mac: ready (local)" in out


def test_a_host_name_normalizes_to_itself_and_a_missing_file_means_local(
    tmp_path: Path,
) -> None:
    assert remote_orchestra.normalize("my-host") == "my-host"
    assert remote_orchestra.load_order(path=tmp_path / "absent.json", environ={}) == ("mac",)
    bad = tmp_path / "bad.json"
    bad.write_text('{"order": "my-win"}', encoding="utf-8")
    with pytest.raises(ReplayError, match="Invalid backend order"):
        remote_orchestra.load_order(path=bad, environ={})


def test_a_probe_that_fails_or_answers_oddly_leaves_the_capacity_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remote, "leases", lambda host: tmp_path / host)
    monkeypatch.setattr(remote, "is_linux", lambda host: False)
    answers: list[object] = [
        OSError("no ssh"),
        subprocess.CompletedProcess([], 1, "", ""),
        subprocess.CompletedProcess([], 0, "8.0\n", ""),
        subprocess.CompletedProcess([], 0, "x,1.0\n", ""),
    ]
    for host, answer in zip(("probe-a", "probe-b", "probe-c", "probe-d"), answers, strict=True):
        (tmp_path / host).mkdir()

        def run(*_args: object, said: object = answer, **_kwargs: object) -> object:
            if isinstance(said, OSError):
                raise said
            return said

        monkeypatch.setattr(subprocess, "run", run)
        assert remote_orchestra.refresh_host_capacity(host, now=1000.0) is None
        assert (tmp_path / host / "settings.json").exists() is False


def test_a_measured_host_sets_its_capacity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(remote, "leases", lambda host: tmp_path / host)
    monkeypatch.setattr(remote, "is_linux", lambda host: False)
    (tmp_path / "probe-e").mkdir()
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, "8.0,10.0\n", ""),
    )
    capacity = remote_orchestra.refresh_host_capacity("probe-e", now=1000.0)
    assert capacity == remote_orchestra.safe_capacity(15.8, 8.0, cpu_percent=10.0)
    assert capacity is not None and capacity >= 1
    written = json.loads((tmp_path / "probe-e" / "settings.json").read_text(encoding="utf-8"))
    assert written["capacity"] == capacity


def test_first_ready_remote_honours_an_explicit_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(remote, "ready", lambda host: host == "colab-replay2")
    explicit = remote_orchestra.first_ready_remote("colab-replay2, my-win", environ={})
    assert explicit == "colab-replay2"
    monkeypatch.setattr(remote, "ready", lambda host: False)
    assert remote_orchestra.first_ready_remote("my-win", environ={}) is None


def test_main_reports_an_invalid_order(capsys: pytest.CaptureFixture[str]) -> None:
    assert remote_orchestra.main(["order", "bad host"]) == 1
    assert "remote-orchestra:" in capsys.readouterr().out
