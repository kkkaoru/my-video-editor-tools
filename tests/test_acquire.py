import fcntl
import json
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from replay import delivery_offload
from replay.acquire import (
    DownloadOptions,
    DownloadSummary,
    _offloaded,
    acquire_all,
    acquire_one,
    recording_rows,
)
from replay.core import ReplayError
from replay.download import MediaResponseError
from replay.jobs import already_complete, record_path, register_completed
from replay.recordings import Notice, Recording, UnavailableReplay
from replay.tiktok_api import APINetworkError


def test_rows_do_not_expose_creator_id_or_media_urls(tmp_path: Path) -> None:
    api = Mock()
    api.notices.return_value = [Notice(replay_id="1", anchor_id="2", user_type="1")]
    api.resolve.return_value = Recording(
        replay_id="1",
        title="Example",
        available=True,
        duration=10,
        media_url="https://v16m.tiktokcdn.com/a.m3u8?secret=1",
        start_time=1704067200,
    )
    assert recording_rows(api, anchor_id="2", jobs=tmp_path) == [
        {
            "replay_id": "1",
            "title": "Example",
            "available": True,
            "duration": 10,
            "start_time": 1704067200,
            "completed": False,
        }
    ]


def test_one_unresolvable_row_does_not_hide_every_other_recording(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An ongoing or zero-length replay is listed as unresolved; the rest of the list survives."""
    api = Mock()
    api.notices.return_value = [
        Notice(replay_id="1", anchor_id="2", user_type="1"),
        Notice(replay_id="2", anchor_id="2", user_type="1"),
    ]
    api.resolve.side_effect = [
        ReplayError("Invalid replay duration."),
        Recording(replay_id="2", title="Example", available=True, duration=10),
    ]
    assert recording_rows(api, anchor_id="2", jobs=tmp_path) == [
        {
            "replay_id": "1",
            "title": "Unresolved",
            "available": False,
            "duration": None,
            "start_time": None,
            "completed": False,
        },
        {
            "replay_id": "2",
            "title": "Example",
            "available": True,
            "duration": 10,
            "start_time": None,
            "completed": False,
        },
    ]
    assert capsys.readouterr().err == "1: unresolved (Invalid replay duration.)\n"


def test_saved_but_unavailable_row(tmp_path: Path) -> None:
    output = tmp_path / "old.mp4"
    output.write_bytes(b"complete")
    register_completed(root=tmp_path / "jobs", replay_id="1", output=output)
    api = Mock()
    api.notices.return_value = [Notice(replay_id="1", anchor_id="2", user_type="1")]
    api.resolve.return_value = Recording(replay_id="1", title="Unavailable", available=False)
    assert recording_rows(api, anchor_id="2", jobs=tmp_path / "jobs") == [
        {
            "replay_id": "1",
            "title": "Unavailable",
            "available": False,
            "duration": None,
            "start_time": None,
            "completed": True,
        }
    ]


def test_complete_skips_even_url_resolution(tmp_path: Path) -> None:
    output = tmp_path / "old.mp4"
    output.write_bytes(b"complete")
    register_completed(root=tmp_path / "jobs", replay_id="1", output=output)
    api = Mock()
    assert (
        acquire_one(
            api,
            notice=Notice(replay_id="1", anchor_id="2", user_type="1"),
            options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path),
        )
        is False
    )
    api.resolve.assert_not_called()
    assert output.read_bytes() == b"complete"


def _offload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, recorded_bytes: int | None = None
) -> DownloadOptions:
    """A completed original whose file left the disk; ``recorded_bytes`` is the R2 record's size."""
    output = tmp_path / "old.mp4"
    output.write_bytes(b"complete")
    register_completed(root=tmp_path / "jobs", replay_id="1", output=output)
    output.unlink()
    edit = tmp_path / "edits" / "replay-1"
    edit.mkdir(parents=True)
    monkeypatch.setattr(delivery_offload, "edit_root", lambda _recording: edit)
    if recorded_bytes is not None:
        entry = delivery_offload.Entry(
            role="original",
            local_path=str(output),
            key="media-original/old.mp4",
            bytes=recorded_bytes,
            sha256="0" * 64,
            verified_at="2026-11-05T18:00:37+00:00",
        )
        delivery_offload.save(edit, [entry])
    return DownloadOptions(store=tmp_path / "candidates", output=tmp_path)


def test_an_original_moved_to_r2_stays_complete_and_is_not_fetched_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = _offload(tmp_path, monkeypatch, recorded_bytes=len(b"complete"))
    notice = Notice(replay_id="1", anchor_id="2", user_type="1")
    api = Mock()
    assert acquire_one(api, notice=notice, options=options) is False
    api.resolve.assert_not_called()
    assert not (tmp_path / "old.mp4").exists()
    api.notices.return_value = [notice]
    api.resolve.return_value = Recording(replay_id="1", title="Old", available=False)
    rows = recording_rows(api, anchor_id="2", jobs=tmp_path / "jobs")
    assert [row["completed"] for row in rows] == [True]


@pytest.mark.parametrize("recorded_bytes", [None, 1])
def test_a_missing_original_without_a_matching_r2_record_still_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded_bytes: int | None
) -> None:
    options = _offload(tmp_path, monkeypatch, recorded_bytes=recorded_bytes)
    notice = Notice(replay_id="1", anchor_id="2", user_type="1")
    api = Mock()
    api.notices.return_value = [notice]
    api.resolve.return_value = Recording(replay_id="1", title="Old", available=False)
    with pytest.raises(ReplayError, match="missing or changed"):
        recording_rows(api, anchor_id="2", jobs=tmp_path / "jobs")
    with pytest.raises(ReplayError, match="missing or changed"):
        acquire_one(api, notice=notice, options=options)


def test_a_malformed_record_is_left_to_the_strict_check(tmp_path: Path) -> None:
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    (jobs / "1.json").write_text("[]", encoding="utf-8")
    (jobs / "2.json").write_text(json.dumps({"status": "complete", "output": 1}), encoding="utf-8")
    assert _offloaded(jobs, "1") is False
    assert _offloaded(jobs, "2") is False


def test_a_failed_download_is_retried_three_times_each_from_a_fresh_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    slept: list[float] = []
    monkeypatch.setattr("replay.acquire.sleep", slept.append)
    failures: list[Exception] = [
        httpx.ConnectError("secret URL"),
        MediaResponseError("Refused."),
        httpx.ReadError("secret URL"),
    ]

    def download(path: Path) -> None:
        if failures:
            raise failures.pop(0)
        path.write_bytes(b"video")

    downloader = Mock()
    downloader.return_value.download.side_effect = download
    monkeypatch.setattr("replay.acquire.Downloader", downloader)
    api = Mock()
    api.resolve.side_effect = lambda _notice: Recording(
        replay_id="1",
        title="Example",
        available=True,
        duration=10,
        media_url=f"https://v16m.tiktokcdn.com/{api.resolve.call_count}.m3u8",
        start_time=1704067200,
    )
    saved = acquire_one(
        api,
        notice=Notice(replay_id="1", anchor_id="2", user_type="1"),
        options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path),
    )
    assert saved is True
    assert (tmp_path / "2024-01-01_09-00-00_JST_replay-1.mp4").read_bytes() == b"video"
    assert already_complete(tmp_path / "jobs" / "1.json") is True
    assert api.resolve.call_count == 4
    assert downloader.call_args.kwargs["candidate"].url == "https://v16m.tiktokcdn.com/4.m3u8"
    assert slept == [30.0, 30.0, 30.0]
    assert capsys.readouterr().out == (
        "ConnectError; retry 1/3.\nMediaResponseError; retry 2/3.\nReadError; retry 3/3.\n"
    )


def test_the_failure_after_the_last_retry_surfaces_and_leaves_the_job_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []
    monkeypatch.setattr("replay.acquire.sleep", slept.append)
    downloader = Mock()
    downloader.return_value.download.side_effect = httpx.ConnectError("offline")
    monkeypatch.setattr("replay.acquire.Downloader", downloader)
    api = Mock()
    api.resolve.return_value = Recording(
        replay_id="1",
        title="Example",
        available=True,
        duration=10,
        media_url="https://v16m.tiktokcdn.com/a.m3u8",
        start_time=1704067200,
    )
    with pytest.raises(httpx.ConnectError, match="offline"):
        acquire_one(
            api,
            notice=Notice(replay_id="1", anchor_id="2", user_type="1"),
            options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path),
        )
    assert downloader.call_count == 4
    assert slept == [30.0, 30.0, 30.0]
    assert json.loads((tmp_path / "jobs" / "1.json").read_text(encoding="utf-8"))["status"] == (
        "failed"
    )


@pytest.mark.parametrize(
    "failure",
    [ReplayError("TikTok session expired or was rejected."), UnavailableReplay("Gone.")],
)
def test_what_the_api_answered_is_not_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: ReplayError
) -> None:
    slept: list[float] = []
    monkeypatch.setattr("replay.acquire.sleep", slept.append)
    api = Mock()
    api.resolve.side_effect = failure
    with pytest.raises(ReplayError):
        acquire_one(
            api,
            notice=Notice(replay_id="1", anchor_id="2", user_type="1"),
            options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path),
        )
    assert api.resolve.call_count == 1
    assert slept == []


def test_a_byte_limit_stop_is_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr("replay.acquire.sleep", slept.append)
    downloader = Mock()
    downloader.return_value.download.side_effect = ReplayError("Download exceeded --max-gib limit.")
    monkeypatch.setattr("replay.acquire.Downloader", downloader)
    api = Mock()
    api.resolve.return_value = Recording(
        replay_id="1",
        title="Example",
        available=True,
        duration=10,
        media_url="https://v16m.tiktokcdn.com/a.m3u8",
        start_time=1704067200,
    )
    with pytest.raises(ReplayError, match="max-gib"):
        acquire_one(
            api,
            notice=Notice(replay_id="1", anchor_id="2", user_type="1"),
            options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path),
        )
    assert downloader.call_count == 1
    assert slept == []


def test_an_api_network_failure_is_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []
    monkeypatch.setattr("replay.acquire.sleep", slept.append)
    api = Mock()
    api.resolve.side_effect = [
        APINetworkError("Unreachable."),
        Recording(replay_id="1", title="Expired", available=False),
    ]
    with pytest.raises(UnavailableReplay):
        acquire_one(
            api,
            notice=Notice(replay_id="1", anchor_id="2", user_type="1"),
            options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path),
        )
    assert api.resolve.call_count == 2
    assert slept == [30.0]


def test_the_catalog_is_listed_again_after_a_network_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []
    monkeypatch.setattr("replay.acquire.sleep", slept.append)
    api = Mock()
    api.notices.side_effect = [APINetworkError("Unreachable."), []]
    summary = acquire_all(
        api,
        anchor_id="2",
        options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path / "output"),
    )
    assert summary == DownloadSummary()
    assert api.notices.call_count == 2
    assert slept == [30.0]


def test_busy_skips_resolution(tmp_path: Path) -> None:
    lock = record_path(tmp_path / "jobs", "1").with_suffix(".lock")
    api = Mock()
    with lock.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        assert (
            acquire_one(
                api,
                notice=Notice(replay_id="1", anchor_id="2", user_type="1"),
                options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path),
            )
            is False
        )
    api.resolve.assert_not_called()


def test_batch_and_credential_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = tmp_path / "old.mp4"
    output.write_bytes(b"complete")
    register_completed(root=tmp_path / "jobs", replay_id="3", output=output)
    api = Mock()
    api.notices.return_value = [
        Notice(replay_id="1", anchor_id="2", user_type="1"),
        Notice(replay_id="2", anchor_id="2", user_type="1"),
        Notice(replay_id="3", anchor_id="2", user_type="1"),
    ]
    api.resolve.side_effect = [
        Recording(
            replay_id="1",
            title="Example",
            available=True,
            duration=10,
            media_url="https://v16m.tiktokcdn.com/a.m3u8",
            start_time=1704067200,
        ),
        Recording(replay_id="2", title="Expired", available=False),
    ]
    downloader = Mock()
    downloader.return_value.download.side_effect = lambda path: path.write_bytes(b"video")
    monkeypatch.setattr("replay.acquire.Downloader", downloader)
    summary = acquire_all(
        api,
        anchor_id="2",
        options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path / "output"),
    )
    assert summary == DownloadSummary(saved=1, skipped=1, unavailable=1)
    assert (tmp_path / "output" / "2024-01-01_09-00-00_JST_replay-1.mp4").read_bytes() == b"video"
    assert api.resolve.call_count == 2
    assert downloader.call_args.kwargs["candidate"].headers == {}
    assert "cookie" not in downloader.call_args.kwargs["client"].headers
    assert list(downloader.call_args.kwargs["client"].cookies) == []


@pytest.mark.parametrize("replay_id", [None, "1"])
def test_partial_catalog_does_not_start_downloads(tmp_path: Path, replay_id: str | None) -> None:
    def partial() -> Iterator[Notice]:
        yield Notice(replay_id="1", anchor_id="2", user_type="1")
        raise ReplayError("incomplete")

    api = Mock()
    api.notices.return_value = partial()
    with pytest.raises(ReplayError, match="incomplete"):
        acquire_all(
            api,
            anchor_id="2",
            options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path / "output"),
            replay_id=replay_id,
        )
    api.resolve.assert_not_called()
    assert not (tmp_path / "output").exists()


def test_selected_replay_downloads_only_observed_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = Mock()
    api.notices.return_value = [
        Notice(replay_id="1", anchor_id="2", user_type="1"),
        Notice(replay_id="3", anchor_id="2", user_type="1"),
    ]
    operation = Mock(return_value=True)
    monkeypatch.setattr("replay.acquire.acquire_one", operation)
    options = DownloadOptions(store=tmp_path / "candidates", output=tmp_path / "output")
    assert acquire_all(api, anchor_id="2", options=options, replay_id="3") == DownloadSummary(
        saved=1, skipped=0, unavailable=0
    )
    operation.assert_called_once_with(
        api, notice=Notice(replay_id="3", anchor_id="2", user_type="1"), options=options
    )
    api.notices.assert_called_once_with(anchor_id="2")


def test_unobserved_replay_stops_before_resolution_or_output(tmp_path: Path) -> None:
    api = Mock()
    api.notices.return_value = [Notice(replay_id="1", anchor_id="2", user_type="1")]
    with pytest.raises(ReplayError, match="not in the authorized creator's notices"):
        acquire_all(
            api,
            anchor_id="2",
            options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path / "output"),
            replay_id="3",
        )
    api.resolve.assert_not_called()
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("replay_id", ["", "../1", "abc", "1" * 33])
def test_invalid_selected_id_stops_before_api(tmp_path: Path, replay_id: str) -> None:
    api = Mock()
    with pytest.raises(ReplayError, match="Invalid numeric"):
        acquire_all(
            api,
            anchor_id="2",
            options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path / "output"),
            replay_id=replay_id,
        )
    api.notices.assert_not_called()
    assert not (tmp_path / "output").exists()


def test_selected_completed_replay_is_not_redownloaded(tmp_path: Path) -> None:
    output = tmp_path / "old.mp4"
    output.write_bytes(b"complete")
    register_completed(root=tmp_path / "jobs", replay_id="1", output=output)
    api = Mock()
    api.notices.return_value = [Notice(replay_id="1", anchor_id="2", user_type="1")]
    assert acquire_all(
        api,
        anchor_id="2",
        options=DownloadOptions(store=tmp_path / "candidates", output=tmp_path / "output"),
        replay_id="1",
    ) == DownloadSummary(saved=0, skipped=1, unavailable=0)
    api.resolve.assert_not_called()
    assert output.read_bytes() == b"complete"


@pytest.mark.parametrize("workers,max_bytes", [(0, 1), (17, 1), (1, 0)])
def test_invalid_options(tmp_path: Path, workers: int, max_bytes: int) -> None:
    with pytest.raises(ReplayError, match="Invalid worker"):
        acquire_all(
            Mock(),
            anchor_id="2",
            options=DownloadOptions(
                store=tmp_path / "candidates", output=tmp_path, workers=workers, max_bytes=max_bytes
            ),
        )
