"""Set repository-local pytest scratch before capture or conftest import.

Load explicitly with ``-p replay.pytest_scratch``. Importing this module has no
filesystem or environment side effects; this is a development-only plugin.
"""

import fcntl
import hashlib
import os
import re
import shutil
import stat
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
TEMP_ENVIRONMENT = ("TMPDIR", "TMP", "TEMP", "PYTEST_DEBUG_TEMPROOT")
RUN_NAME = re.compile(r"run-[0-9a-f]{32}")
KEEP_RUNS = 4  # newest failed runs always kept for inspection
MIN_AGE_SECONDS = 3600  # a run younger than this is never swept


@dataclass(frozen=True)
class Scratch:
    root: Path
    base: Path
    python: Path


STATE = pytest.StashKey[Scratch]()
EXIT_STATUS = pytest.StashKey[int]()
GATE_PLUGIN = "replay.pytest_gate_plugin"
CLEAN_EXITS = frozenset({pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED})


def _checked(path: Path, *, root: Path) -> Path:
    work = root / "edits" / "work"
    default = work / "pytest-default"
    if (
        ".." in path.parts
        or not path.is_absolute()
        or not path.is_relative_to(work)
        or path in (work, default)
        or any(
            part.is_symlink() or (part.exists() and not part.is_dir())
            for part in (path, *path.parents)
        )
        or path != path.resolve()
    ):
        raise pytest.UsageError("pytest scratch must be an unlinked descendant of edits/work")
    return path


def _root_directory(root: Path) -> Path:
    default = root / "edits" / "work" / "pytest-default"
    if default.resolve() != default or any(
        part.is_symlink() or (part.exists() and not part.is_dir())
        for part in (default, *default.parents)
    ):
        raise pytest.UsageError("pytest-default must be a real repository work directory")
    default.mkdir(parents=True, exist_ok=True, mode=0o700)
    return default


def _lock(base: Path, *, root: Path, default: Path) -> int:
    locks = _checked(default / "locks", root=root)
    locks.mkdir(exist_ok=True, mode=0o700)
    name = hashlib.sha256(os.fsencode(base)).hexdigest()
    descriptor = os.open(locks / name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        os.close(descriptor)
        raise pytest.UsageError("pytest scratch is already owned by another test run") from error
    return descriptor


def _finished(run: Path, locks: Path) -> bool:
    """A run is finished when nobody holds the flock its owner took on its base path."""
    name = hashlib.sha256(os.fsencode(run / "pytest")).hexdigest()
    lock = locks / name
    if not lock.is_file() or lock.is_symlink():
        return True
    descriptor = os.open(lock, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    finally:
        os.close(descriptor)
    return True


def sweep(default: Path, *, keep: int = KEEP_RUNS, min_age: float = MIN_AGE_SECONDS) -> list[Path]:
    """Delete finished, old default-scratch runs beyond the newest ``keep``; protect live ones.

    Only real ``run-<uuid>`` directories directly inside ``default`` are considered, never
    symlinks. A run owned by a live pytest process holds its flock and is skipped.
    """
    locks = default / "locks"
    now = time.time()
    runs = sorted(
        (
            path
            for path in default.iterdir()
            if RUN_NAME.fullmatch(path.name) and path.is_dir() and not path.is_symlink()
        ),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    removed: list[Path] = []
    for run in runs[keep:]:
        if now - run.stat().st_mtime < min_age or not _finished(run, locks):
            continue
        shutil.rmtree(run, onexc=writable_retry)
        (locks / hashlib.sha256(os.fsencode(run / "pytest")).hexdigest()).unlink(missing_ok=True)
        removed.append(run)
    return removed


def _remove_run(config: pytest.Config, *, run: Path, base: Path, locks: Path) -> None:
    """Delete this process's run at exit, except a default run that failed, kept for inspection.

    An explicit base lives elsewhere, so its run holds only temporary files worth nothing later.
    The opt-in gate retires its own fixtures after the process ends, so its run stays.
    """
    if config.pluginmanager.hasplugin(GATE_PLUGIN):
        return
    default_run = base.parent == run
    if default_run and config.stash.get(EXIT_STATUS, pytest.ExitCode.OK) not in CLEAN_EXITS:
        return
    if run.exists():
        shutil.rmtree(run, onexc=writable_retry)
    if default_run:
        (locks / hashlib.sha256(os.fsencode(base)).hexdigest()).unlink(missing_ok=True)


def writable_retry(function: Callable[[str], object], path: str, error: BaseException) -> None:
    """Retry a removal refused for permission once the owner may write the entry and its folder.

    Tests leave read-only trees on purpose (code snapshots, git objects); a sweep must not crash.
    """
    if not isinstance(error, PermissionError):
        raise error
    for entry in (Path(path).parent, Path(path)):
        if entry.exists() and not entry.is_symlink():
            entry.chmod(entry.stat().st_mode | stat.S_IRWXU)
    function(path)


def _base(value: object, *, root: Path) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value or any(char in value for char in "\0\r\n"):
        raise pytest.UsageError("Expected a nonempty pytest base path")
    return _checked(Path(value).absolute(), root=root)


def _bootstrap(config: pytest.Config) -> None:
    root = config.rootpath
    if root.resolve() != root or not root.is_relative_to(CHECKOUT):
        raise pytest.UsageError("pytest root must remain inside this checkout")
    explicit = _base(config.known_args_namespace.basetemp, root=root)
    if explicit is not None and explicit.is_relative_to(root / "edits" / "work" / "pytest-default"):
        raise pytest.UsageError("Explicit pytest bases cannot occupy the default scratch tree")
    default = _root_directory(root)
    run = _checked(default / f"run-{uuid.uuid4().hex}", root=root)
    base = _checked(run / "pytest", root=root) if explicit is None else explicit
    descriptor = _lock(base, root=root, default=default)
    config.add_cleanup(lambda: os.close(descriptor))
    sweep(default)
    run.mkdir(mode=0o700)
    scratch = _checked(run / "python-tmp", root=root)
    scratch.mkdir(mode=0o700)
    # Registered before the temporary paths are restored, so this runs after that and after capture.
    config.add_cleanup(lambda: _remove_run(config, run=run, base=base, locks=default / "locks"))
    patch = pytest.MonkeyPatch()
    config.add_cleanup(patch.undo)
    for key in TEMP_ENVIRONMENT:
        patch.setenv(key, str(scratch))
    # An imported plugin may already have cached an OS tempfile path.
    patch.setattr(tempfile, "tempdir", str(scratch))
    config.stash[STATE] = Scratch(root, base, scratch)


def verify_bootstrap(config: pytest.Config) -> None:
    """Check the early hook state before tmp_path can delete/create anything."""
    state = config.stash.get(STATE, None)
    if state is None:
        raise pytest.UsageError(
            "Repository tests require the early -p replay.pytest_scratch plugin"
        )
    configured = _base(config.getoption("basetemp"), root=state.root)
    if configured is not None and configured != state.base:
        raise pytest.UsageError("pytest base changed after scratch bootstrap")
    _checked(state.base, root=state.root)
    _checked(state.python, root=state.root)
    if tempfile.tempdir != str(state.python) or any(
        os.environ.get(key) != str(state.python) for key in TEMP_ENVIRONMENT
    ):
        raise pytest.UsageError("Python temporary paths changed after scratch bootstrap")
    config.option.basetemp = str(state.base)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> Iterator[None]:
    _bootstrap(early_config)
    yield


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    verify_bootstrap(config)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    session.config.stash[EXIT_STATUS] = exitstatus
