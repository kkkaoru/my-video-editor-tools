"""A sound-effect library registered from 効果音ラボ's category pages, kept apart from replays.

Each sound lives in `ROOT/<id>.mp3` and is listed in `ROOT/index.json` with its title, the
one-line description the page gives it, the category page it came from and the page it belongs
to, so TranscriptViewer browses and places it without touching the network. An id is
`<category>-<file stem>`, so registering the same page twice rewrites nothing and a sound keeps
its id when the page adds others around it. A page is read for `<li><span>title</span>…<a
href="mp3/….mp3">` items only; the site's own player, ads and analytics are ignored, and the
audio is fetched from the page's own directory, never a signed URL. A download is written to a
hidden file and renamed into place once its bytes are there, and the index is replaced whole, so
a listed sound is always complete. The site's sounds are free for commercial use without credit;
its terms still apply to redistribution, so the library stays in this checkout.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from replay.core import ReplayError

DEFAULT_ROOT = Path("edits/se-library")
# `{"version": 1, "root": "/absolute/library"}`: the sounds live there instead.
ROOT_CONFIG = Path("edits/se-library.json")
INDEX_NAME = "index.json"
INDEX_VERSION = 1
PAGE_TIMEOUT_SECONDS = 30
PAGE_LIMIT = 4_000_000
AUDIO_TIMEOUT_SECONDS = 120
AUDIO_LIMIT = 20_000_000
PAGE_USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"
# The pages the Viewer offers: 戦闘 (both pages), 演出・アニメ and ボタン・システム音.
CATEGORY_PAGES = (
    "https://soundeffect-lab.info/sound/battle/",
    "https://soundeffect-lab.info/sound/battle/battle2.html",
    "https://soundeffect-lab.info/sound/anime/",
    "https://soundeffect-lab.info/sound/button/",
)
# One sound: `<li><span>決定ボタンを押す1</span>ピッ。…<a href="mp3/decision1.mp3" download=…>`.
ITEM = re.compile(
    r"<li><span>(?P<title>[^<]+)</span>(?P<description>.*?)"
    r'<a href="(?P<href>mp3/[^"]+\.mp3)"',
    re.DOTALL,
)
TAG = re.compile(r"<[^>]+>")
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
AUDIO_SUFFIX = ".mp3"
# Fetches a URL and returns its bytes; replaced in tests.
Fetcher = Callable[[str], bytes]


@dataclass(frozen=True)
class Sound:
    """One registered sound: its id, the page's words for it, and the file that plays."""

    id: str
    title: str
    description: str
    category: str
    page: str
    file: str

    def as_json(self) -> dict[str, str]:
        return {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "category": self.category,
            "page": self.page,
            "file": self.file,
        }


def category_of(page: str) -> str:
    """The category a page names: `battle2` for `…/sound/battle/battle2.html`, else its folder."""
    path = urllib.parse.urlsplit(page).path
    name = Path(path).stem if path.endswith(".html") else Path(path.rstrip("/")).name
    if name == "index":
        name = Path(path).parent.name
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not SLUG.fullmatch(slug):
        raise ReplayError(f"Expected a soundeffect-lab category page: {page}")
    return slug


def parse(page: str, markup: str) -> tuple[Sound, ...]:
    """The sounds a category page lists, in page order; an id repeats only with a counter."""
    category = category_of(page)
    found: list[Sound] = []
    taken: dict[str, int] = {}
    for match in ITEM.finditer(markup):
        title = html.unescape(match.group("title")).strip()
        href = html.unescape(match.group("href")).strip()
        stem = re.sub(r"[^a-z0-9]+", "-", Path(href).stem.lower()).strip("-")
        if not title or not SLUG.fullmatch(stem):
            continue
        identifier = f"{category}-{stem}"
        count = taken.get(identifier, 0)
        taken[identifier] = count + 1
        if count:
            identifier = f"{identifier}-{count + 1}"
        found.append(
            Sound(
                id=identifier,
                title=title,
                description=TAG.sub(" ", html.unescape(match.group("description"))).strip(),
                category=category,
                page=page,
                file=urllib.parse.urljoin(page, href),
            )
        )
    return tuple(found)


def root_for(config: Path = ROOT_CONFIG, fallback: Path = DEFAULT_ROOT) -> Path:
    """The library root: the config's absolute path when it names one, else `fallback`."""
    if not config.is_file():
        return fallback
    data = json.loads(config.read_text(encoding="utf-8"))
    named = data.get("root") if isinstance(data, dict) else None
    if not isinstance(named, str) or not Path(named).is_absolute():
        raise ReplayError(f'{config}: expected {{"version": 1, "root": "/absolute"}}')
    return Path(named)


def read_index(root: Path) -> tuple[Sound, ...]:
    """The sounds `root/index.json` lists; a missing index is an empty library."""
    index = root / INDEX_NAME
    if not index.is_file():
        return ()
    data = json.loads(index.read_text(encoding="utf-8"))
    sounds = data.get("sounds") if isinstance(data, dict) else None
    if not isinstance(sounds, list):
        raise ReplayError(f'{index}: expected {{"version": 1, "sounds": [...]}}')
    read: list[Sound] = []
    for entry in sounds:
        if not isinstance(entry, dict):
            raise ReplayError(f"{index}: a sound must be an object")
        read.append(
            Sound(
                id=str(entry["id"]),
                title=str(entry["title"]),
                description=str(entry.get("description", "")),
                category=str(entry["category"]),
                page=str(entry["page"]),
                file=str(entry["file"]),
            )
        )
    return tuple(read)


def write_index(root: Path, sounds: Sequence[Sound]) -> Path:
    """Replaces the index whole, so a reader never sees half of one."""
    root.mkdir(parents=True, exist_ok=True)
    index = root / INDEX_NAME
    staged = index.with_name(f".{INDEX_NAME}.{index.stat().st_mtime_ns if index.exists() else 0}")
    staged.write_text(
        json.dumps(
            {"version": INDEX_VERSION, "sounds": [sound.as_json() for sound in sounds]},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    staged.replace(index)
    return index


def request_for(url: str) -> urllib.request.Request:
    """One request with the headers the site wants: its audio is refused without a same-site
    referer (HTTP 403), so the site's own root is sent with every fetch."""
    parts = urllib.parse.urlsplit(url)
    headers = {
        "User-Agent": PAGE_USER_AGENT,
        "Referer": f"{parts.scheme}://{parts.netloc}/",
    }
    return urllib.request.Request(url, headers=headers)


def fetch_url(url: str) -> bytes:
    """One page or one audio file, read whole; the size limit keeps a wrong URL out."""
    request = request_for(url)
    limit = AUDIO_LIMIT if url.endswith(AUDIO_SUFFIX) else PAGE_LIMIT
    timeout = AUDIO_TIMEOUT_SECONDS if url.endswith(AUDIO_SUFFIX) else PAGE_TIMEOUT_SECONDS
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data: bytes = response.read(limit + 1)
    except (urllib.error.URLError, OSError) as error:
        raise ReplayError(f"{url}: {error}") from error
    if len(data) > limit:
        raise ReplayError(f"{url}: larger than {limit} bytes")
    if not data:
        raise ReplayError(f"{url}: empty response")
    return data


def register(
    pages: Sequence[str],
    root: Path,
    fetch: Fetcher | None = None,
    replace: bool = False,
) -> tuple[int, int]:
    """Downloads every sound the pages list; returns how many were added and already present."""
    fetch = fetch or fetch_url
    known = {sound.id: sound for sound in read_index(root)}
    order = [sound.id for sound in read_index(root)]
    added = 0
    kept = 0
    for page in pages:
        markup = fetch(page).decode("utf-8", errors="replace")
        for sound in parse(page, markup):
            target = root / f"{sound.id}{AUDIO_SUFFIX}"
            if target.is_file() and not replace:
                kept += 1
                if sound.id not in known:
                    known[sound.id] = sound
                    order.append(sound.id)
                continue
            root.mkdir(parents=True, exist_ok=True)
            staged = target.with_name(f".{target.name}.part")
            staged.write_bytes(fetch(sound.file))
            staged.replace(target)
            if sound.id not in known:
                order.append(sound.id)
            known[sound.id] = sound
            added += 1
    write_index(root, [known[identifier] for identifier in order])
    return added, kept


def verify(root: Path) -> list[str]:
    """What stops the library from being usable: a listed sound without its audio."""
    problems: list[str] = []
    seen: set[str] = set()
    for sound in read_index(root):
        if sound.id in seen:
            problems.append(f"{sound.id}: listed twice")
        seen.add(sound.id)
        audio = root / f"{sound.id}{AUDIO_SUFFIX}"
        if not audio.is_file() or audio.stat().st_size == 0:
            problems.append(f"{sound.id}: missing {audio.name}")
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    adding = commands.add_parser("register", help="download the sounds the pages list")
    adding.add_argument("pages", nargs="*", default=list(CATEGORY_PAGES))
    adding.add_argument("--root", type=Path, help="default: edits/se-library.json or edits")
    adding.add_argument("--replace", action="store_true", help="re-download existing sounds")
    listing = commands.add_parser("list", help="print the registered sounds")
    listing.add_argument("--root", type=Path, help="default: edits/se-library.json or edits")
    listing.add_argument("--category", help="only this category")
    checking = commands.add_parser("verify", help="fail when a listed sound has no audio")
    checking.add_argument("--root", type=Path, help="default: edits/se-library.json or edits")
    options = parser.parse_args(argv)
    try:
        root = options.root or root_for()
        if options.command == "register":
            added, kept = register(options.pages or CATEGORY_PAGES, root, replace=options.replace)
            print(f"added={added} kept={kept} total={len(read_index(root))} root={root}")
            return 0
        if options.command == "list":
            for sound in read_index(root):
                if options.category and sound.category != options.category:
                    continue
                print(f"{sound.id}\t{sound.category}\t{sound.title}")
            return 0
        problems = verify(root)
        for problem in problems:
            print(problem)
        print("PASS" if not problems else "FAIL", len(read_index(root)), "sounds", root)
        return 0 if not problems else 1
    except ReplayError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
