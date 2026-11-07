"""Run the test gate one test file per process, in parallel, keeping coverage per test file.

``python -m replay.quality_check [--changed] [--jobs N] [--cov-report=json:PATH]`` is the pytest
step of ``make check``. pytest-cov spends about 14 seconds per process reporting on every production
file, so it only suits one long process; ``coverage run`` with ``sysmon`` costs almost nothing, and
one report at the end covers all of them.

``--changed`` skips a test file whose inputs hash the same as at its last pass and reuses the
coverage it stored then, so the per-file report still counts every test. Its inputs are the file
and, followed recursively from there: imported modules, modules and repository paths named in its
strings, and modules named in shell scripts, plus the settings every test shares. Contents decide,
not Git, so uncommitted edits count. shortcut: a path built at run time, a module production code
launches by a built name or a tool outside the repository goes unseen, so only the full run without
``--changed`` is the delivery gate.
"""

import argparse
import ast
import fcntl
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from replay.pytest_scratch import writable_retry

WORK = Path("edits/work/quality-check")
SHARED_INPUTS = (
    ".python-version",
    "pyproject.toml",
    "src/replay/__init__.py",
    "src/replay/pytest_scratch.py",
    "tests/conftest.py",
    "uv.lock",
)
MODULE_TEXT = re.compile(r"\breplay[./]([a-z0-9_]+)")
# A name the code completes at run time, such as ``import_module(f"replay.{name}")``.
WHOLE_PACKAGE = ("replay.", "replay/")
PACKAGE = "src/replay"
FAILURE_LINES = 40
JSON_REPORT = "json:"

type RunFile = Callable[[str], int]


@dataclass(slots=True)
class Repository:
    """The checkout's files and what each one was found to depend on."""

    root: Path
    files: frozenset[str]
    folders: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    edges: dict[str, frozenset[str]] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in self.files:
            for parent in Path(name).parents:
                self.folders[str(parent)].add(name)

    def read(self, name: str) -> bytes:
        path = self.root / name
        return path.read_bytes() if path.is_file() and not path.is_symlink() else b""

    def module_files(self, module: str) -> set[str]:
        """Every file that importing ``module`` runs, packages on its way included."""
        parts = module.split(".")
        prefixes = [parts[: size + 1] for size in range(len(parts))]
        options = {
            f"{Path(folder, *prefix)}{ending}"
            for folder in ("src", "", "tests")
            for prefix in prefixes
            for ending in (".py", "/__init__.py")
        }
        return options & self.files

    def named_paths(self, text: str, *, bare: bool) -> set[str]:
        """Repository files a string names. A one-word folder only counts in a test file."""
        if text in self.files:
            return {text}
        folder = text.strip("/")
        if folder == "." or ("/" not in folder and not bare):
            return set()
        return self.folders.get(folder, set())

    def named_modules(self, text: str) -> set[str]:
        found: set[str] = set()
        for match in MODULE_TEXT.finditer(text):
            found |= self.module_files(f"replay.{match[1]}")
        return found

    def dependencies(self, name: str) -> frozenset[str]:
        key = f"{name} {self.file_hash(name)}"
        known = self.edges.get(key)
        if known is None:
            known = frozenset(self._scan(name))
            self.edges[key] = known
        return known

    def _scan(self, name: str) -> set[str]:
        """Only Python and shell run anything; a test reading a Swift file or a doc stops there."""
        if name.endswith(".py"):
            return self._python_references(self.read(name), bare=name.startswith("tests/"))
        if name.endswith(".sh") or name == "Makefile":
            return self.named_modules(self.read(name).decode(errors="replace"))
        return set()

    def _python_references(self, source: bytes, *, bare: bool) -> set[str]:
        tree = ast.parse(source)
        # A string alone as a statement is a docstring: prose, which runs nothing.
        prose = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
        prose |= _prefix_tests(tree)
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found |= {item for alias in node.names for item in self.module_files(alias.name)}
            elif isinstance(node, ast.ImportFrom):
                found |= self._imported(node)
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in prose
            ):
                found |= self._text_reference(node.value, bare=bare)
        return found

    def _imported(self, node: ast.ImportFrom) -> set[str]:
        relative = "replay." if node.level else ""
        base = f"{relative}{node.module or ''}".rstrip(".")
        names = [f"{base}.{alias.name}" if base else alias.name for alias in node.names]
        return {item for name in names for item in self.module_files(name)}

    def _text_reference(self, text: str, *, bare: bool) -> set[str]:
        if text.endswith(WHOLE_PACKAGE) or text.strip("/") == PACKAGE:
            # shortcut: production code that builds a module name reaches the package only from a
            # test that says so, or half of all tests would rerun for any change; the full run
            # still covers a test that really launches such a module.
            return self.folders.get(PACKAGE, set()) if bare and " " not in text else set()
        return self.named_paths(text, bare=bare) | self.named_modules(text)

    def closure(self, start: str) -> set[str]:
        seen = {start}
        waiting = [start]
        while waiting:
            fresh = self.dependencies(waiting.pop()) - seen
            seen |= fresh
            waiting.extend(fresh)
        return seen

    def file_hash(self, name: str) -> str:
        known = self.hashes.get(name)
        if known is None:
            known = hashlib.sha256(self.read(name)).hexdigest()
            self.hashes[name] = known
        return known

    def digest(self, names: Iterable[str]) -> str:
        lines = sorted(f"{name} {self.file_hash(name)}" for name in names)
        return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def _prefix_tests(tree: ast.Module) -> set[int]:
    """``name.startswith("replay.")`` picks among modules that imports already lead to."""
    return {
        id(argument)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "startswith"
        for argument in node.args
    }


def _scanner() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def load_edges(path: Path, *, files: frozenset[str]) -> dict[str, frozenset[str]]:
    """Scans saved by an earlier run, parsing every file being most of the digest time.

    A new or removed file can change what any string names, and new code what a scan finds, so
    either voids all of them.
    """
    if not path.is_file():
        return {}
    saved = json.loads(path.read_text(encoding="utf-8"))
    if saved["files"] != sorted(files) or saved.get("scanner") != _scanner():
        return {}
    return {key: frozenset(found) for key, found in saved["edges"].items()}


def save_edges(path: Path, *, repository: Repository) -> None:
    edges = {key: sorted(found) for key, found in repository.edges.items()}
    fresh = path.with_suffix(".new")
    saved = {"files": sorted(repository.files), "scanner": _scanner(), "edges": edges}
    fresh.write_text(json.dumps(saved), "utf-8")
    fresh.replace(path)


def tracked_files(root: Path) -> frozenset[str]:
    """Tracked and new files, so a test that names an uncommitted file still depends on it."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        check=True,
    )
    return frozenset(item.decode() for item in listed.stdout.split(b"\0") if item)


def environment_digest() -> str:
    """Python and every installed distribution, since a test runs against all of them."""
    installed = sorted(
        f"{item.metadata['Name']}=={item.version}" for item in importlib.metadata.distributions()
    )
    return hashlib.sha256("\n".join([sys.version, *installed]).encode()).hexdigest()


def digests_by_test(repository: Repository, *, environment: str) -> dict[str, str]:
    """Each test file's digest over its inputs, the shared inputs and the environment."""
    shared = repository.digest(name for name in SHARED_INPUTS if name in repository.files)
    tests = sorted(
        name
        for name in repository.files
        if name.startswith("tests/test_") and name.endswith(".py") and name.count("/") == 1
    )
    return {
        name: hashlib.sha256(
            f"{environment} {shared} {repository.digest(repository.closure(name))}".encode()
        ).hexdigest()
        for name in tests
        if (repository.root / name).is_file()
    }


def run_test_file(test: str, *, root: Path, store: Path) -> int:
    """One test file in its own process, with its log and coverage data in its own folder."""
    folder = store / Path(test).stem
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    base = folder / "tmp"
    command = [
        sys.executable,
        "-m",
        "coverage",
        "run",
        "--source=replay",
        f"--data-file={folder / 'coverage'}",
        "-m",
        "pytest",
        test,
        "-p",
        "replay.pytest_scratch",
        "-o",
        "addopts=",
        "-q",
        "-p",
        "no:cacheprovider",
        f"--basetemp={base}",
    ]
    with (folder / "pytest.log").open("wb") as log:
        code = subprocess.run(
            command,
            cwd=root,
            env={**os.environ, "COVERAGE_CORE": "sysmon"},
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        ).returncode
    # A full run would otherwise leave gigabytes of test files until the next sweep.
    if base.exists():
        shutil.rmtree(base, onexc=writable_retry)
    return code


def passed_digest(store: Path, test: str) -> str | None:
    record = store / Path(test).stem / "passed"
    return record.read_text(encoding="utf-8") if record.is_file() else None


def drop_removed_tests(store: Path, tests: Iterable[str]) -> None:
    """A deleted test's stored coverage must stop counting."""
    alive = {Path(test).stem for test in tests}
    folders = [path for path in store.iterdir() if path.is_dir() and path.name not in alive]
    for folder in folders:
        shutil.rmtree(folder)


def failure_tail(store: Path, test: str) -> str:
    log = store / Path(test).stem / "pytest.log"
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-FAILURE_LINES:])


def failed_tests(tests: Sequence[str], *, run: RunFile, jobs: int) -> list[str]:
    """Run ``tests`` in parallel, then each failure alone, as a busy machine can fail a timing test.

    Only a failure that repeats alone fails the gate, and a pass on the second try is printed.
    """
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        codes = list(pool.map(run, tests))
    first = [test for test, code in zip(tests, codes, strict=True) if code != 0]
    final = [test for test in first if run(test) != 0]
    for test in sorted(set(first) - set(final)):
        print(f"passed alone after failing in parallel: {test}", flush=True)
    return final


def write_coverage(*, root: Path, store: Path, report: Path) -> None:
    """Combine every test file's stored coverage into ``report``."""
    combined = store / "combined"
    combined.unlink(missing_ok=True)
    data = sorted(str(path) for path in store.glob("*/coverage"))
    python = [sys.executable, "-m", "coverage"]
    subprocess.run(
        [*python, "combine", "--keep", "-q", f"--data-file={combined}", *data],
        cwd=root,
        check=True,
    )
    report.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [*python, "json", "-q", f"--data-file={combined}", "-o", str(report)],
        cwd=root,
        check=True,
    )


def check(
    root: Path,
    *,
    changed: bool,
    jobs: int,
    report: Path | None,
    run: Callable[..., int] = run_test_file,
) -> int:
    """Run the gate's tests; 0 when every test file passed and the report, if asked, is written."""
    started = time.monotonic()
    store = root / WORK / "tests"
    store.mkdir(parents=True, exist_ok=True)
    files = tracked_files(root)
    edges = root / WORK / "edges.json"
    repository = Repository(root, files, edges=load_edges(edges, files=files))
    digests = digests_by_test(repository, environment=environment_digest())
    save_edges(edges, repository=repository)
    drop_removed_tests(store, digests)
    tests = [
        test
        for test, digest in digests.items()
        if not changed or passed_digest(store, test) != digest
    ]
    failures = failed_tests(tests, run=lambda test: run(test, root=root, store=store), jobs=jobs)
    for test in failures:
        print(f"FAILED {test}\n{failure_tail(store, test)}", flush=True)
    for test in set(tests) - set(failures):
        (store / Path(test).stem / "passed").write_text(digests[test], encoding="utf-8")
    print(
        f"{len(tests) - len(failures)} test files passed, {len(failures)} failed, "
        f"{len(digests) - len(tests)} unchanged and skipped, "
        f"{time.monotonic() - started:.1f} s",
        flush=True,
    )
    if failures:
        return 1
    if report is not None:
        write_coverage(root=root, store=store, report=report)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--changed", action="store_true", help="skip tests whose inputs are same")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument("--cov-report", help="json:PATH, the form make check passes to pytest")
    args = parser.parse_args(argv)
    value: str | None = args.cov_report
    if value is not None and not value.startswith(JSON_REPORT):
        parser.error("--cov-report takes json:PATH")
    report = None if value is None else Path(value.removeprefix(JSON_REPORT))
    root = Path.cwd()
    (root / WORK).mkdir(parents=True, exist_ok=True)
    # Two runs in one checkout would delete each other's logs and coverage.
    with (root / WORK / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return check(root, changed=args.changed, jobs=args.jobs, report=report)


if __name__ == "__main__":
    raise SystemExit(main())
