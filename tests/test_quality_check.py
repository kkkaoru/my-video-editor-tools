import fcntl
import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from replay import quality_check
from replay.quality_check import (
    Repository,
    digests_by_test,
    failed_tests,
    load_edges,
    save_edges,
    tracked_files,
)


def repository(root: Path, files: dict[str, str]) -> Repository:
    written = [root / name for name in files]
    list(map(lambda path: path.parent.mkdir(parents=True, exist_ok=True), written))
    list(map(lambda path, text: path.write_text(text), written, files.values()))
    return Repository(root, frozenset(files))


def git_repository(root: Path, files: dict[str, str]) -> None:
    repository(root, files)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)


def fake_run(failing: set[str]) -> Callable[..., int]:
    def run(test: str, *, root: Path, store: Path) -> int:
        folder = store / Path(test).stem
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "pytest.log").write_text(f"log of {test}\n")
        return 1 if test in failing else 0

    return run


def test_closure_follows_imports_and_named_modules(tmp_path: Path) -> None:
    repo = repository(
        tmp_path,
        {
            "tests/test_a.py": "from replay import a\n",
            "src/replay/__init__.py": "",
            "src/replay/a.py": 'import replay.b\nCOMMAND = ["-m", "replay.c"]\n',
            "src/replay/b.py": "",
            "src/replay/c.py": "",
            "src/replay/unrelated.py": "",
        },
    )
    assert repo.closure("tests/test_a.py") == {
        "tests/test_a.py",
        "src/replay/__init__.py",
        "src/replay/a.py",
        "src/replay/b.py",
        "src/replay/c.py",
    }


def test_closure_follows_a_relative_import_and_a_local_test_helper(tmp_path: Path) -> None:
    repo = repository(
        tmp_path,
        {
            "tests/test_a.py": "import helper\n",
            "tests/helper.py": "from replay import a\n",
            "src/replay/a.py": "from .b import VALUE\n",
            "src/replay/b.py": "VALUE = 1\n",
        },
    )
    assert repo.closure("tests/test_a.py") == {
        "tests/test_a.py",
        "tests/helper.py",
        "src/replay/a.py",
        "src/replay/b.py",
    }


def test_a_docstring_names_nothing(tmp_path: Path) -> None:
    repo = repository(
        tmp_path,
        {
            "src/replay/a.py": '"""Unlike replay.b and scripts/run.sh."""\n',
            "src/replay/b.py": "",
            "scripts/run.sh": "",
        },
    )
    assert repo.dependencies("src/replay/a.py") == frozenset()


def test_a_shell_script_names_modules_and_a_swift_file_does_not(tmp_path: Path) -> None:
    repo = repository(
        tmp_path,
        {
            "scripts/run.sh": "python -m replay.b\n",
            "native/A.swift": "// replay.b\n",
            "src/replay/b.py": "",
        },
    )
    assert repo.dependencies("scripts/run.sh") == frozenset({"src/replay/b.py"})
    assert repo.dependencies("native/A.swift") == frozenset()


def test_a_path_in_a_string_is_a_dependency_when_it_exists(tmp_path: Path) -> None:
    repo = repository(
        tmp_path,
        {
            "src/replay/a.py": 'PATHS = ["scripts/run.sh", "scripts/missing.sh", "docs"]\n',
            "scripts/run.sh": "",
            "scripts/other.sh": "",
            "docs/a.md": "",
        },
    )
    assert repo.dependencies("src/replay/a.py") == frozenset({"scripts/run.sh"})


def test_a_test_naming_a_folder_depends_on_all_of_it(tmp_path: Path) -> None:
    repo = repository(
        tmp_path,
        {
            "tests/test_a.py": 'FOLDER = "docs"\nNESTED = "native/app"\n',
            "docs/a.md": "",
            "native/app/b.swift": "",
            "native/other.swift": "",
        },
    )
    assert repo.dependencies("tests/test_a.py") == frozenset({"docs/a.md", "native/app/b.swift"})


def test_a_module_name_built_at_run_time_depends_on_the_whole_package(tmp_path: Path) -> None:
    repo = repository(
        tmp_path,
        {
            "tests/test_a.py": 'NAME = f"replay.{1}"\n',
            "src/replay/a.py": "",
            "src/replay/b.py": "",
        },
    )
    assert repo.dependencies("tests/test_a.py") == frozenset({"src/replay/a.py", "src/replay/b.py"})


def test_the_whole_package_is_only_reached_from_a_test(tmp_path: Path) -> None:
    repo = repository(
        tmp_path,
        {
            "tests/test_a.py": 'ROOT = "src/replay"\n',
            "src/replay/launcher.py": 'NAME = f"replay.{1}"\nROOT = "src/replay"\n',
            "src/replay/a.py": "",
        },
    )
    assert repo.dependencies("src/replay/launcher.py") == frozenset()
    assert repo.dependencies("tests/test_a.py") == frozenset(
        {"src/replay/a.py", "src/replay/launcher.py"}
    )


def test_a_sentence_ending_in_replay_names_nothing(tmp_path: Path) -> None:
    repo = repository(
        tmp_path,
        {"tests/test_a.py": 'TEXT = "not for this replay."\n', "src/replay/a.py": ""},
    )
    assert repo.dependencies("tests/test_a.py") == frozenset()


def test_a_prefix_test_names_nothing(tmp_path: Path) -> None:
    repo = repository(
        tmp_path,
        {"tests/test_a.py": 'OK = "x".startswith("replay.")\n', "src/replay/a.py": ""},
    )
    assert repo.dependencies("tests/test_a.py") == frozenset()


def test_digest_moves_only_for_a_test_whose_input_changed(tmp_path: Path) -> None:
    files = {
        "tests/test_a.py": "import replay.a\n",
        "tests/test_b.py": "import replay.b\n",
        "tests/helper.py": "",
        "src/replay/a.py": "",
        "src/replay/b.py": "",
    }
    first = digests_by_test(repository(tmp_path, files), environment="same")
    second = digests_by_test(
        repository(tmp_path, {**files, "src/replay/a.py": "VALUE = 1\n"}), environment="same"
    )
    assert sorted(first) == ["tests/test_a.py", "tests/test_b.py"]
    assert first["tests/test_a.py"] != second["tests/test_a.py"]
    assert first["tests/test_b.py"] == second["tests/test_b.py"]


def test_digest_moves_for_every_test_with_a_shared_input_or_the_environment(tmp_path: Path) -> None:
    files = {"tests/test_a.py": "", "uv.lock": "one"}
    first = digests_by_test(repository(tmp_path, files), environment="same")
    second = digests_by_test(repository(tmp_path, {**files, "uv.lock": "two"}), environment="same")
    third = digests_by_test(repository(tmp_path, {**files, "uv.lock": "two"}), environment="other")
    assert first["tests/test_a.py"] != second["tests/test_a.py"]
    assert second["tests/test_a.py"] != third["tests/test_a.py"]


def test_saved_edges_load_only_for_the_same_files(tmp_path: Path) -> None:
    repo = repository(tmp_path, {"src/replay/a.py": "import replay.b\n", "src/replay/b.py": ""})
    repo.dependencies("src/replay/a.py")
    saved = tmp_path / "edges.json"
    save_edges(saved, repository=repo)
    loaded = load_edges(saved, files=repo.files)
    assert list(loaded.values()) == [frozenset({"src/replay/b.py"})]
    assert load_edges(saved, files=frozenset({"src/replay/a.py"})) == {}
    assert load_edges(tmp_path / "missing.json", files=repo.files) == {}
    saved.write_text(saved.read_text().replace('"scanner": "', '"scanner": "old'))
    assert load_edges(saved, files=repo.files) == {}


def test_tracked_files_include_new_files_and_leave_out_ignored_ones(tmp_path: Path) -> None:
    git_repository(tmp_path, {"a.py": "", ".gitignore": "ignored.py\n", "ignored.py": ""})
    assert tracked_files(tmp_path) == frozenset({"a.py", ".gitignore"})


def test_only_a_failure_that_repeats_alone_fails(capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[str] = []

    def run(test: str) -> int:
        calls.append(test)
        return 1 if test == "broken" or calls.count(test) == 1 and test == "flaky" else 0

    assert failed_tests(["fine", "flaky", "broken"], run=run, jobs=1) == ["broken"]
    assert calls == ["fine", "flaky", "broken", "flaky", "broken"]
    assert capsys.readouterr().out == "passed alone after failing in parallel: flaky\n"


def test_changed_runs_only_what_moved_and_full_runs_all(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git_repository(tmp_path, {"tests/test_a.py": "", "tests/test_b.py": "VALUE = 1\n"})
    run = fake_run(set())
    assert quality_check.check(tmp_path, changed=True, jobs=1, report=None, run=run) == 0
    assert "2 test files passed, 0 failed, 0 unchanged" in capsys.readouterr().out
    (tmp_path / "tests/test_b.py").write_text("VALUE = 2\n")
    assert quality_check.check(tmp_path, changed=True, jobs=1, report=None, run=run) == 0
    assert "1 test files passed, 0 failed, 1 unchanged" in capsys.readouterr().out
    assert quality_check.check(tmp_path, changed=True, jobs=1, report=None, run=run) == 0
    assert "0 test files passed, 0 failed, 2 unchanged" in capsys.readouterr().out
    assert quality_check.check(tmp_path, changed=False, jobs=1, report=None, run=run) == 0
    assert "2 test files passed, 0 failed, 0 unchanged" in capsys.readouterr().out


def test_a_failure_fails_the_gate_prints_its_log_and_runs_again_next_time(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git_repository(tmp_path, {"tests/test_a.py": ""})
    report = tmp_path / "report.json"
    failing = fake_run({"tests/test_a.py"})
    assert quality_check.check(tmp_path, changed=True, jobs=1, report=report, run=failing) == 1
    out = capsys.readouterr().out
    assert "FAILED tests/test_a.py\nlog of tests/test_a.py\n" in out
    assert not report.exists()
    assert (
        quality_check.check(tmp_path, changed=True, jobs=1, report=None, run=fake_run(set())) == 0
    )
    assert "1 test files passed" in capsys.readouterr().out


def test_a_removed_test_loses_its_stored_coverage(tmp_path: Path) -> None:
    git_repository(tmp_path, {"tests/test_a.py": "", "tests/test_b.py": ""})
    run = fake_run(set())
    assert quality_check.check(tmp_path, changed=False, jobs=1, report=None, run=run) == 0
    (tmp_path / "tests/test_b.py").unlink()
    assert quality_check.check(tmp_path, changed=True, jobs=1, report=None, run=run) == 0
    store = tmp_path / quality_check.WORK / "tests"
    assert (store / "test_a").is_dir()
    assert not (store / "test_b").exists()


def test_run_test_file_keeps_each_test_apart_on_sysmon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[list[str], str | None, Path]] = []

    def run(
        command: list[str], *, cwd: Path, env: dict[str, str], **_: object
    ) -> subprocess.CompletedProcess[bytes]:
        seen.append((command[1:], env.get("COVERAGE_CORE"), cwd))
        return subprocess.CompletedProcess(command, 3)

    monkeypatch.setattr(subprocess, "run", run)
    stale = tmp_path / "store/test_a/passed"
    stale.parent.mkdir(parents=True)
    stale.write_text("old")
    code = quality_check.run_test_file("tests/test_a.py", root=tmp_path, store=tmp_path / "store")
    assert code == 3
    assert not stale.exists()
    assert seen == [
        (
            [
                "-m",
                "coverage",
                "run",
                "--source=replay",
                f"--data-file={tmp_path}/store/test_a/coverage",
                "-m",
                "pytest",
                "tests/test_a.py",
                "-p",
                "replay.pytest_scratch",
                "-o",
                "addopts=",
                "-q",
                "-p",
                "no:cacheprovider",
                f"--basetemp={tmp_path}/store/test_a/tmp",
            ],
            "sysmon",
            tmp_path,
        )
    ]


def test_run_test_file_removes_the_test_files_even_when_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = tmp_path / "store/test_a/tmp/locked"

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        locked.mkdir(parents=True)
        (locked / "file").write_text("left behind")
        locked.chmod(0o500)
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(subprocess, "run", run)
    code = quality_check.run_test_file("tests/test_a.py", root=tmp_path, store=tmp_path / "store")
    assert code == 1
    assert sorted(path.name for path in (tmp_path / "store/test_a").iterdir()) == ["pytest.log"]


def test_passing_check_combines_every_stored_coverage_into_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git_repository(tmp_path, {"tests/test_a.py": ""})
    store = tmp_path / quality_check.WORK / "tests"
    (store / "test_a").mkdir(parents=True)
    (store / "test_a/coverage").write_text("data")
    (store / "combined").write_text("stale")
    commands: list[list[str]] = []
    real_run = subprocess.run

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        if command[0] == "git":
            return real_run(command, cwd=tmp_path, capture_output=True, check=True)
        commands.append(command[1:])
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    report = tmp_path / "reports/report.json"
    assert (
        quality_check.check(tmp_path, changed=True, jobs=1, report=report, run=fake_run(set())) == 0
    )
    assert not (store / "combined").exists()
    assert report.parent.is_dir()
    assert commands == [
        [
            "-m",
            "coverage",
            "combine",
            "--keep",
            "-q",
            f"--data-file={store}/combined",
            f"{store}/test_a/coverage",
        ],
        ["-m", "coverage", "json", "-q", f"--data-file={store}/combined", "-o", str(report)],
    ]


def test_environment_digest_is_a_sha256() -> None:
    assert len(quality_check.environment_digest()) == 64


def test_main_passes_the_report_make_check_gives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[Path, bool, int, Path | None]] = []

    def check(root: Path, *, changed: bool, jobs: int, report: Path | None) -> int:
        seen.append((root, changed, jobs, report))
        return 7

    monkeypatch.setattr(quality_check, "check", check)
    monkeypatch.chdir(tmp_path)
    assert quality_check.main(["--changed", "--jobs", "2", "--cov-report=json:out/r.json"]) == 7
    assert quality_check.main(["--jobs", "3"]) == 7
    assert seen == [
        (tmp_path, True, 2, Path("out/r.json")),
        (tmp_path, False, 3, None),
    ]


def test_main_waits_for_a_run_already_going(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modes: list[int] = []
    monkeypatch.setattr(fcntl, "flock", lambda _, mode: modes.append(mode))
    monkeypatch.setattr(quality_check, "check", lambda *_, **__: 0)
    monkeypatch.chdir(tmp_path)
    assert quality_check.main([]) == 0
    assert modes == [2]
    assert (tmp_path / "edits/work/quality-check/lock").is_file()


def test_main_refuses_any_other_report_form(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        quality_check.main(["--cov-report=term-missing"])
    assert stopped.value.code == 2
    assert "--cov-report takes json:PATH" in capsys.readouterr().err


def test_saved_edges_are_json_with_sorted_lists(tmp_path: Path) -> None:
    repo = repository(tmp_path, {"a.py": "import b\nimport c\n", "b.py": "", "c.py": ""})
    repo.dependencies("a.py")
    saved = tmp_path / "edges.json"
    save_edges(saved, repository=repo)
    data = json.loads(saved.read_text())
    assert data["files"] == ["a.py", "b.py", "c.py"]
    assert list(data["edges"].values()) == [["b.py", "c.py"]]
