"""Speaker turns from Nemotron 3.5 Transcribe's speaker branch, as the transcribe app takes them.

``nemo-speech serve`` (the app's build with ``scripts/release/nemo-speech.patch``, which keeps
each speaker's number between the requests of one ``session``) loads the 201 MB speaker encoder
(``--salm-encoder``) and, in place of the 21.6 GB decoder, the app's stand-in: the decoder's
vocabulary and settings (``speaker-decoder-head.gguf``) extended with zeros to the decoder's size.
The turns end at the encoder and never decode, so the stand-in gives the same turns at about 3 GB
(``native/transcribe-multiplatform-app/src-tauri/src/engines.rs``); warmup and speculative
decoding need the real weights and stay off. The server refuses more than ``LONGEST_REQUEST``
seconds a request, so longer audio goes in back-to-back requests of one session, the last marked
``final``. The answer is written as ``{"file", "model", "segments": [{"start", "end",
"speaker"}]}``, the shape ``replay.diarized_words.read_diarization`` reads, the speaker turns
``replay.multi_speaker_assign`` reads.

    python -m replay.speaker_turns MONO.wav OUTPUT.json [--nemo BIN] [--encoder GGUF]
        [--head GGUF] [--work DIR] [--device auto|cpu]
"""

import argparse
import hashlib
import json
import socket
import subprocess
import time
import urllib.error
import urllib.request
import wave
from collections.abc import Callable, Sequence
from io import BytesIO
from pathlib import Path
from typing import Protocol, TypedDict

from replay.core import ReplayError
from replay.repository import root as checkout_root

ENCODER = Path(
    "edits/models/nemotron-3.5-speaker/NVIDIA-Nemotron-3.5-Transcribe-30B-A4B-Speaker-Encoder-F16.gguf"
)
ENCODER_SHA256 = "657afaeac267f6f8f38501927a354eeac1da19b34b87f10c71d320eb5bb757c5"
HEAD = Path("native/transcribe-multiplatform-app/src-tauri/resources/speaker-decoder-head.gguf")
HEAD_SHA256 = "4072f5c796ddc46434140743953615bfacc40ba0aef5c12ebd58b8a9af5a280c"
DECODER_BYTES = 445_521_952
# The app's macOS release build of the patched nemo-speech (speakers kept across requests).
NEMO = Path("edits/work/transcribe-app/runtime-macos/nemo/bin/nemo-speech")
NEMO_SHA256 = "ed5e0624a1b048bcda2140b922308f5b50c76ef62b89ba63bd045036e16cc6cd"
LONGEST_REQUEST = 3600.0
SESSION = "video"
SERVER_ARGS = ("--no-warmup", "--asr.salm.mtp_draft", "0")
SOCKET_SECONDS = "3600"
READY_SECONDS = 1800.0
POLL_SECONDS = 0.1
BOUNDARY = "replay-speaker-turns-5b0e1c7d9a2f4e63"
LOOPBACK = "127.0.0.1"


class Turn(TypedDict):
    start: float
    end: float
    speaker: int


Post = Callable[[str, bytes], bytes]


class Process(Protocol):
    returncode: int | None

    def poll(self) -> int | None: ...


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def pinned(path: Path, sha256: str) -> Path:
    if not path.is_file() or digest(path) != sha256:
        raise ReplayError(f"{path} is missing or not the pinned file")
    return path


def stand_in(head: Path, work: Path) -> Path:
    """The decoder's head extended with zeros to the decoder's size, in ``work``."""
    pinned(head, HEAD_SHA256)
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    made = work / head.name
    made.write_bytes(head.read_bytes())
    with made.open("r+b") as stream:
        stream.truncate(DECODER_BYTES)
    return made


def spans(seconds: float, longest: float) -> list[tuple[float, float]]:
    """Back-to-back requests of at most ``longest`` seconds; audio that fits one is left whole."""
    count = max(1, -(-int(seconds * 1000) // int(longest * 1000)))
    return [(index * longest, min(seconds, (index + 1) * longest)) for index in range(count)]


def wav_part(wav: Path, start: float, end: float) -> bytes:
    """``start``-``end`` seconds of ``wav`` as a WAV file of its own format."""
    with wave.open(str(wav), "rb") as source:
        rate = source.getframerate()
        source.setpos(round(start * rate))
        frames = source.readframes(round(end * rate) - round(start * rate))
        params = source.getparams()
    out = BytesIO()
    with wave.open(out, "wb") as made:
        made.setparams(params)
        made.writeframes(frames)
    return out.getvalue()


def form(audio: bytes, fields: Sequence[tuple[str, str]]) -> bytes:
    parts = [
        f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in fields
    ]
    head = (
        f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n"
    ).encode()
    return b"".join([*parts, head, audio, f"\r\n--{BOUNDARY}--\r\n".encode()])


def post(url: str, body: bytes) -> bytes:
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"},
    )  # fmt: skip
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=float(SOCKET_SECONDS)) as reply:
            return bytes(reply.read())
    except urllib.error.HTTPError as error:
        raise ReplayError(f"nemo-speech answered {error.code}: {error.read()[:400]!r}") from error


def segments(answer: bytes) -> list[Turn]:
    """The answer's turns with a speaker number above zero, as the app keeps them."""
    data: object = json.loads(answer)
    if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
        raise ReplayError("nemo-speech answered without segments")
    found: list[Turn] = []
    for segment in data["segments"]:
        if not isinstance(segment, dict):
            raise ReplayError(f"nemo-speech turn is not an object: {segment}")
        start, end, speaker = segment.get("start"), segment.get("end"), segment.get("speaker")
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            raise ReplayError(f"nemo-speech turn without times: {segment}")
        if type(speaker) is int and speaker > 0:
            found.append(
                Turn(start=float(start), end=max(float(end), float(start)), speaker=speaker)
            )
    return found


def turn_order(turn: Turn) -> tuple[float, float, int]:
    return turn["start"], turn["end"], turn["speaker"]


def turns(wav: Path, url: str, send: Post) -> list[Turn]:
    """Every request's turns in start order: the session numbers and times them for the whole
    file."""
    with wave.open(str(wav), "rb") as source:
        seconds = source.getnframes() / source.getframerate()
    parts = spans(seconds, LONGEST_REQUEST)
    found: list[Turn] = []
    for index, (start, end) in enumerate(parts):
        # One request needs no session; several are tied together and the last one ends it.
        fields = [("session", SESSION), ("final", str(index + 1 == len(parts)).lower())]
        body = form(wav_part(wav, start, end), fields if len(parts) > 1 else [])
        found += segments(send(url, body))
    return sorted(found, key=turn_order)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind((LOOPBACK, 0))
        return int(probe.getsockname()[1])


def ready(base: str, server: Process) -> None:
    began = time.monotonic()
    while server.poll() is None:
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                f"{base}/health", timeout=5
            ) as reply:
                if reply.status == 200:
                    return
        except OSError:
            pass
        if time.monotonic() - began > READY_SECONDS:
            raise ReplayError("The speaker server never became ready")
        time.sleep(POLL_SECONDS)
    raise ReplayError(f"The speaker server exited ({server.returncode}) before it was ready")


def run(wav: Path, output: Path, *, nemo: Path, encoder: Path, head: Path, work: Path,
        device: str) -> int:  # fmt: skip
    decoder = stand_in(head, work)
    port = free_port()
    command = [
        str(pinned(nemo, NEMO_SHA256)), "serve", "--no-ui", "--host", LOOPBACK, "--port", str(port),
        "--asr-model", str(decoder), "--salm-encoder", str(pinned(encoder, ENCODER_SHA256)),
        *SERVER_ARGS, "--device", device, "--read-timeout", SOCKET_SECONDS,
        "--write-timeout", SOCKET_SECONDS,
    ]  # fmt: skip
    with (work / "server.log").open("wb") as log:
        server = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
        try:
            base = f"http://{LOOPBACK}:{port}"
            ready(base, server)
            found = turns(wav, f"{base}/v1/audio/diarizations", post)
        finally:
            server.terminate()
            server.wait(timeout=60)
    if not found:
        raise ReplayError("Nemotron 3.5 found no speech")
    output.write_text(
        json.dumps({"file": str(wav), "model": "nemotron-3.5-speaker", "segments": found},
                   indent=1) + "\n",
        encoding="utf-8",
    )  # fmt: skip
    decoder.unlink()
    return len(found)


def main(argv: Sequence[str] | None = None) -> int:
    root = checkout_root()
    parser = argparse.ArgumentParser(prog="python -m replay.speaker_turns")
    parser.add_argument("wav", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--nemo", type=Path, default=root / NEMO)
    parser.add_argument("--encoder", type=Path, default=root / ENCODER)
    parser.add_argument("--head", type=Path, default=root / HEAD)
    parser.add_argument("--work", type=Path)
    parser.add_argument("--device", default="auto", choices=("auto", "cpu"))
    args = parser.parse_args(argv)
    work = args.work or args.output.parent / "speaker-turns-work"
    count = run(args.wav, args.output, nemo=args.nemo, encoder=args.encoder, head=args.head,
                work=work, device=args.device)  # fmt: skip
    print(f"{count} turns")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
