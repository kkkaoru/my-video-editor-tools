"""Acquire authorized recordings with fresh API URLs and stable-ID locks."""

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import sleep
from typing import Final, TypedDict

import httpx

from replay import delivery_offload
from replay.core import Candidate, ReplayError, Scope, save_candidate
from replay.download import Downloader, MediaResponseError
from replay.jobs import already_complete, prepared_download_once
from replay.recordings import Notice, UnavailableReplay, numeric_id, recording_filename
from replay.tiktok_api import APINetworkError, TikTokAPI

# Exact hosts the authorized replay API has advertised; v16m-ttgl first on 2026-11-11.
DEFAULT_MEDIA_HOSTS = (
    "v16m.tiktokcdn.com",
    "v16m-ttgl.tiktokcdn.com",
    "sf16-videoarch-live-tos-sign.tiktokcdn.com",
)
DOWNLOAD_RETRIES: Final[int] = 3
RETRY_WAIT_SECONDS: Final[float] = 30.0
# Nothing answered, or the media host refused a URL the next attempt resolves afresh. What the
# authorized API answered (a rejected session above all) is never asked again.
RETRIED_FAILURES: Final = (httpx.HTTPError, APINetworkError, MediaResponseError)


class RecordingRow(TypedDict):
    replay_id: str
    title: str
    available: bool
    duration: float | None
    start_time: int | None
    completed: bool


@dataclass(frozen=True, kw_only=True)
class DownloadOptions:
    store: Path
    output: Path
    hosts: tuple[str, ...] = DEFAULT_MEDIA_HOSTS
    workers: int = 6
    max_bytes: int = 20 * 1024**3


@dataclass
class DownloadSummary:
    saved: int = 0
    skipped: int = 0
    unavailable: int = 0


def _retrying[T](operation: Callable[[], T]) -> T:
    """Run an acquisition step, and again from its start after a failure worth retrying."""
    for retry in range(1, DOWNLOAD_RETRIES + 1):
        try:
            return operation()
        except RETRIED_FAILURES as error:
            # Only the class name: an httpx message can carry a signed URL.
            print(f"{type(error).__name__}; retry {retry}/{DOWNLOAD_RETRIES}.", flush=True)
            sleep(RETRY_WAIT_SECONDS)
    return operation()


def _offloaded(jobs: Path, replay_id: str) -> bool:
    """A completed original that disk relief moved to R2 after proving the copy equal."""
    path = jobs / f"{replay_id}.json"
    if not path.exists():
        return False
    data: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("status") != "complete":
        return False
    output: object = data.get("output")
    if not isinstance(output, str) or Path(output).exists():
        return False
    root = delivery_offload.edit_root(replay_id)
    entry = delivery_offload.offloaded(root, Path(output), "original")
    return entry is not None and entry.bytes == data.get("size")


def recording_rows(api: TikTokAPI, *, anchor_id: str, jobs: Path) -> list[RecordingRow]:
    notices = tuple(api.notices(anchor_id=anchor_id))
    rows: list[RecordingRow] = []
    for notice in notices:
        completed = _offloaded(jobs, notice.replay_id) or already_complete(
            jobs / f"{notice.replay_id}.json"
        )
        try:
            replay = api.resolve(notice)
        except ReplayError as error:
            # One row the API cannot resolve (an ongoing or zero-length replay, say) must not
            # fail the whole listing: the ID stays listed as unavailable and the reason names it.
            print(f"{notice.replay_id}: unresolved ({error})", file=sys.stderr, flush=True)
            rows.append(
                {
                    "replay_id": notice.replay_id,
                    "title": "Unresolved",
                    "available": False,
                    "duration": None,
                    "start_time": None,
                    "completed": completed,
                }
            )
            continue
        rows.append(
            {
                "replay_id": notice.replay_id,
                "title": replay.title,
                "available": replay.available,
                "duration": replay.duration,
                "start_time": replay.start_time,
                "completed": completed,
            }
        )
    return rows


def acquire_one(api: TikTokAPI, *, notice: Notice, options: DownloadOptions) -> bool:
    jobs = options.store.parent / "jobs"
    if _offloaded(jobs, notice.replay_id):
        return False

    def prepare() -> tuple[Path, Callable[[], None]]:
        # Both filename and URL resolution occur after locking and deduplication.
        replay = api.resolve(notice)
        if not replay.available or replay.media_url is None:
            raise UnavailableReplay("Recording is currently unavailable.")
        output = options.output / recording_filename(replay)
        candidate = Candidate(replay.media_url, {}, "hls", "api-advertised")

        def fetch() -> None:
            save_candidate(options.store, candidate)
            # Separate client: no API cookies or account headers can reach media hosts.
            with httpx.Client(timeout=httpx.Timeout(30, connect=15), trust_env=False) as client:
                Downloader(
                    client=client,
                    scope=Scope(options.hosts),
                    candidate=candidate,
                    workers=options.workers,
                    max_bytes=options.max_bytes,
                ).download(output)

        return output, fetch

    return _retrying(
        lambda: prepared_download_once(root=jobs, replay_id=notice.replay_id, prepare=prepare)
    )


def acquire_all(
    api: TikTokAPI,
    *,
    anchor_id: str,
    options: DownloadOptions,
    replay_id: str | None = None,
) -> DownloadSummary:
    if not 1 <= options.workers <= 16 or options.max_bytes <= 0:
        raise ReplayError("Invalid worker count or download byte limit.")
    if replay_id is not None:
        numeric_id(replay_id)
    # Finish pagination before any media transfer, so partial lists are not treated as complete.
    notices = _retrying(lambda: tuple(api.notices(anchor_id=anchor_id)))
    if replay_id is not None:
        notices = tuple(notice for notice in notices if notice.replay_id == replay_id)
        if not notices:
            raise ReplayError("Selected replay is not in the authorized creator's notices.")
    options.output.mkdir(parents=True, exist_ok=True)
    summary = DownloadSummary()
    for notice in notices:
        try:
            saved = acquire_one(api, notice=notice, options=options)
        except UnavailableReplay:
            summary.unavailable += 1
            continue
        if saved:
            summary.saved += 1
        else:
            summary.skipped += 1
    return summary
