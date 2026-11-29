"""The 効果音ラボ catalogue: page parsing, idempotent registration and the index check."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from replay import se_library
from replay.core import ReplayError

PAGE = """<html><body><main><ul>
<li><span>決定ボタンを押す1</span>ピッ。アプリなどに<a href="mp3/decision1.mp3"><img></a></li>
<li><span>決定ボタンを押す2</span>使いやすさ重視の電子音<a href="mp3/decision2.mp3"><img></a></li>
<li><span>説明のない音</span><a href="mp3/plain.mp3"><img></a></li>
<li><span></span>empty title is skipped<a href="mp3/empty.mp3"><img></a></li>
</ul></main></body></html>"""


def fetcher(files: dict[str, bytes]) -> se_library.Fetcher:
    def read(url: str) -> bytes:
        if url not in files:
            raise AssertionError(f"unexpected fetch: {url}")
        return files[url]

    return read


def test_theCategoryOfEachPageTheViewerOffers() -> None:
    pages = se_library.CATEGORY_PAGES
    assert [se_library.category_of(page) for page in pages] == [
        "battle",
        "battle2",
        "anime",
        "button",
    ]


def test_aCategoryPageIsReadForItsTitleDescriptionAndAudio() -> None:
    sounds = se_library.parse("https://soundeffect-lab.info/sound/button/", PAGE)
    assert [sound.id for sound in sounds] == [
        "button-decision1",
        "button-decision2",
        "button-plain",
    ]
    first = sounds[0]
    assert first.title == "決定ボタンを押す1"
    assert first.description == "ピッ。アプリなどに"
    assert first.category == "button"
    assert first.file == "https://soundeffect-lab.info/sound/button/mp3/decision1.mp3"
    # A sound with no description is still a sound.
    assert sounds[2].description == ""


def test_aSecondPageOfACategoryResolvesAudioBesideIt() -> None:
    sounds = se_library.parse(
        "https://soundeffect-lab.info/sound/battle/battle2.html",
        '<li><span>斬撃1</span>鋭い<a href="mp3/slash1.mp3"><img src="/i.gif"></a></li>',
    )
    assert [(sound.id, sound.file) for sound in sounds] == [
        ("battle2-slash1", "https://soundeffect-lab.info/sound/battle/mp3/slash1.mp3")
    ]


def test_aRepeatedFileNameInOneCategoryKeepsBothSounds() -> None:
    markup = (
        '<li><span>a</span>1<a href="mp3/hit.mp3"><img></a></li>'
        '<li><span>b</span>2<a href="mp3/hit.mp3"><img></a></li>'
    )
    sounds = se_library.parse("https://soundeffect-lab.info/sound/battle/", markup)
    assert [sound.id for sound in sounds] == ["battle-hit", "battle-hit-2"]
    assert [sound.title for sound in sounds] == ["a", "b"]


def test_registerDownloadsEverySoundOnceAndListsIt(tmp_path: Path) -> None:
    page = "https://soundeffect-lab.info/sound/button/"
    files = {
        page: PAGE.encode(),
        f"{page}mp3/decision1.mp3": b"one",
        f"{page}mp3/decision2.mp3": b"two",
        f"{page}mp3/plain.mp3": b"three",
    }
    added, kept = se_library.register([page], tmp_path, fetch=fetcher(files))
    assert (added, kept) == (3, 0)
    assert (tmp_path / "button-decision1.mp3").read_bytes() == b"one"
    assert not (tmp_path / ".button-decision1.mp3.part").exists()
    index = json.loads((tmp_path / se_library.INDEX_NAME).read_text(encoding="utf-8"))
    assert index["version"] == se_library.INDEX_VERSION
    assert [entry["id"] for entry in index["sounds"]] == [
        "button-decision1",
        "button-decision2",
        "button-plain",
    ]
    assert se_library.verify(tmp_path) == []

    # A second run downloads nothing and keeps the index it wrote.
    again = fetcher({page: PAGE.encode()})
    assert se_library.register([page], tmp_path, fetch=again) == (0, 3)
    assert [sound.id for sound in se_library.read_index(tmp_path)] == [
        "button-decision1",
        "button-decision2",
        "button-plain",
    ]

    # `--replace` fetches the audio again.
    replaced = se_library.register([page], tmp_path, fetch=fetcher(files), replace=True)
    assert replaced == (3, 0)


def test_verifyNamesTheSoundWhoseAudioIsGone(tmp_path: Path) -> None:
    page = "https://soundeffect-lab.info/sound/button/"
    se_library.register(
        [page],
        tmp_path,
        fetch=fetcher(
            {
                page: PAGE.encode(),
                f"{page}mp3/decision1.mp3": b"x",
                f"{page}mp3/decision2.mp3": b"y",
                f"{page}mp3/plain.mp3": b"z",
            }
        ),
    )
    (tmp_path / "button-decision2.mp3").unlink()
    assert se_library.verify(tmp_path) == ["button-decision2: missing button-decision2.mp3"]


def test_aPageThatIsNotACategoryPageIsRefused() -> None:
    with pytest.raises(ReplayError):
        se_library.category_of("https://soundeffect-lab.info/")


def test_theRootComesFromTheConfigOrFallsBackToTheCheckout(tmp_path: Path) -> None:
    config = tmp_path / se_library.ROOT_CONFIG.name
    assert se_library.root_for(config, tmp_path / "se-library") == tmp_path / "se-library"
    config.write_text(json.dumps({"version": 1, "root": "/Volumes/x/se"}), encoding="utf-8")
    assert se_library.root_for(config) == Path("/Volumes/x/se")
    config.write_text(json.dumps({"version": 1, "root": "relative/se"}), encoding="utf-8")
    with pytest.raises(ReplayError):
        se_library.root_for(config)


def test_theCommandRegistersListsAndChecksTheLibrary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    page = "https://soundeffect-lab.info/sound/button/"
    monkeypatch.setattr(
        se_library,
        "fetch_url",
        fetcher(
            {
                page: PAGE.encode(),
                f"{page}mp3/decision1.mp3": b"x",
                f"{page}mp3/decision2.mp3": b"y",
                f"{page}mp3/plain.mp3": b"z",
            }
        ),
    )
    assert se_library.main(["register", page, "--root", str(tmp_path)]) == 0
    assert "added=3 kept=0 total=3" in capsys.readouterr().out

    assert se_library.main(["list", "--root", str(tmp_path), "--category", "button"]) == 0
    listed = capsys.readouterr().out.splitlines()
    assert listed == [
        "button-decision1\tbutton\t決定ボタンを押す1",
        "button-decision2\tbutton\t決定ボタンを押す2",
        "button-plain\tbutton\t説明のない音",
    ]

    assert se_library.main(["verify", "--root", str(tmp_path)]) == 0
    assert "PASS 3 sounds" in capsys.readouterr().out

    (tmp_path / "button-plain.mp3").unlink()
    assert se_library.main(["verify", "--root", str(tmp_path)]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_theAudioIsFetchedWithASameSiteReferer() -> None:
    request = se_library.request_for(
        "https://soundeffect-lab.info/sound/battle/mp3/sword-slash1.mp3"
    )
    assert request.get_header("Referer") == "https://soundeffect-lab.info/"
    assert request.get_header("User-agent") == se_library.PAGE_USER_AGENT


def test_aFetchFailureIsReportedAsAFailedCommand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(url: str) -> bytes:
        raise ReplayError(f"{url}: 404")

    monkeypatch.setattr(se_library, "fetch_url", broken)
    assert se_library.main(["register", "--root", str(tmp_path)]) == 1
    assert "error:" in capsys.readouterr().err
