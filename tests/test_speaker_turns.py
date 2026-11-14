import json
import subprocess
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from replay import speaker_turns
from replay.core import ReplayError


def silence(path: Path, seconds: float, rate: int = 100) -> Path:
    with wave.open(str(path), "wb") as made:
        made.setnchannels(1)
        made.setsampwidth(2)
        made.setframerate(rate)
        made.writeframes(b"\0\0" * round(seconds * rate))
    return path


def test_long_audio_goes_in_back_to_back_requests_and_short_audio_whole() -> None:
    assert speaker_turns.spans(10.0, 3600.0) == [(0.0, 10.0)]
    assert speaker_turns.spans(7300.0, 3600.0) == [
        (0.0, 3600.0),
        (3600.0, 7200.0),
        (7200.0, 7300.0),
    ]
    assert speaker_turns.spans(7200.0, 3600.0) == [(0.0, 3600.0), (3600.0, 7200.0)]


def test_a_part_of_the_audio_is_a_wav_of_its_own(tmp_path: Path) -> None:
    part = tmp_path / "part.wav"
    part.write_bytes(speaker_turns.wav_part(silence(tmp_path / "a.wav", 3.0), 1.0, 2.5))
    with wave.open(str(part), "rb") as made:
        assert (made.getframerate(), made.getnchannels(), made.getnframes()) == (100, 1, 150)


def test_turns_keep_positive_speakers_and_refuse_answers_without_times() -> None:
    answer = {"segments": [{"start": 2, "end": 1.5, "speaker": 1},
                           {"start": 3.0, "end": 4.0, "speaker": 0}]}  # fmt: skip
    assert speaker_turns.segments(json.dumps(answer).encode()) == [
        {"start": 2.0, "end": 2.0, "speaker": 1}
    ]
    with pytest.raises(ReplayError, match="without segments"):
        speaker_turns.segments(b"{}")
    with pytest.raises(ReplayError, match="not an object"):
        speaker_turns.segments(b'{"segments": [1]}')
    with pytest.raises(ReplayError, match="without times"):
        speaker_turns.segments(b'{"segments": [{"start": "1", "end": 2, "speaker": 1}]}')


def test_requests_of_one_file_share_a_session_and_the_last_is_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speaker_turns, "LONGEST_REQUEST", 2.0)
    wav = silence(tmp_path / "a.wav", 5.0)
    sent: list[bytes] = []
    answers = iter([
        {"segments": [{"start": 1.0, "end": 3.5, "speaker": 2}]},
        {"segments": [{"start": 0.5, "end": 1.0, "speaker": 1}]},
        {"segments": []},
    ])  # fmt: skip

    def send(url: str, body: bytes) -> bytes:
        assert url == "http://x/v1/audio/diarizations"
        sent.append(body)
        return json.dumps(next(answers)).encode()

    found = speaker_turns.turns(wav, "http://x/v1/audio/diarizations", send)
    assert found == [{"start": 0.5, "end": 1.0, "speaker": 1},
                     {"start": 1.0, "end": 3.5, "speaker": 2}]  # fmt: skip
    assert [b'name="session"\r\n\r\nvideo' in body for body in sent] == [True, True, True]
    assert [b'name="final"\r\n\r\ntrue' in body for body in sent] == [False, False, True]


def test_one_request_has_no_session(tmp_path: Path) -> None:
    sent: list[bytes] = []

    def send(_url: str, body: bytes) -> bytes:
        sent.append(body)
        return b'{"segments": []}'

    assert speaker_turns.turns(silence(tmp_path / "a.wav", 1.0), "u", send) == []
    assert b'name="session"' not in sent[0]
    assert b'name="file"; filename="audio.wav"' in sent[0]


def test_the_stand_in_is_the_pinned_head_grown_to_the_decoder_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = tmp_path / "head.gguf"
    head.write_bytes(b"GGUF")
    monkeypatch.setattr(speaker_turns, "HEAD_SHA256", speaker_turns.digest(head))
    monkeypatch.setattr(speaker_turns, "DECODER_BYTES", 10)
    made = speaker_turns.stand_in(head, tmp_path / "work")
    assert made.read_bytes() == b"GGUF" + b"\0" * 6
    head.write_bytes(b"other")
    with pytest.raises(ReplayError, match="not the pinned file"):
        speaker_turns.stand_in(head, tmp_path / "work")


class FakeServer:
    def __init__(self, command: list[str], **_: object) -> None:
        self.command = command
        self.returncode: int | None = None
        FakeServer.started.append(command)

    started: list[list[str]] = []

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = -15

    def wait(self, timeout: float) -> int:
        return -15


def test_run_starts_the_speaker_branch_and_writes_what_read_diarization_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {}
    for name in ("nemo", "encoder", "head"):
        files[name] = tmp_path / name
        files[name].write_bytes(name.encode())
    monkeypatch.setattr(speaker_turns, "NEMO_SHA256", speaker_turns.digest(files["nemo"]))
    monkeypatch.setattr(speaker_turns, "ENCODER_SHA256", speaker_turns.digest(files["encoder"]))
    monkeypatch.setattr(speaker_turns, "HEAD_SHA256", speaker_turns.digest(files["head"]))
    monkeypatch.setattr(speaker_turns, "DECODER_BYTES", 8)
    monkeypatch.setattr(speaker_turns, "free_port", lambda: 4321)
    monkeypatch.setattr(subprocess, "Popen", FakeServer)
    monkeypatch.setattr(speaker_turns, "ready", lambda base, server: None)
    monkeypatch.setattr(
        speaker_turns,
        "post",
        lambda url, body: b'{"segments": [{"start": 0, "end": 1, "speaker": 1}]}',
    )
    wav, output = silence(tmp_path / "a.wav", 1.0), tmp_path / "out.json"
    assert (
        speaker_turns.main(
            [
                str(wav),
                str(output),
                "--nemo",
                str(files["nemo"]),
                "--encoder",
                str(files["encoder"]),
                "--head",
                str(files["head"]),
            ]
        )
        == 0
    )
    written = json.loads(output.read_text(encoding="utf-8"))
    assert written == {"file": str(wav), "model": "nemotron-3.5-speaker",
                       "segments": [{"start": 0.0, "end": 1.0, "speaker": 1}]}  # fmt: skip
    assert FakeServer.started[-1][1:] == [
        "serve", "--no-ui", "--host", "127.0.0.1", "--port", "4321", "--asr-model",
        str(tmp_path / "speaker-turns-work" / "head"), "--salm-encoder", str(files["encoder"]),
        "--no-warmup", "--asr.salm.mtp_draft", "0", "--device", "auto", "--read-timeout", "3600",
        "--write-timeout", "3600",
    ]  # fmt: skip
    assert not (tmp_path / "speaker-turns-work" / "head").exists()
    monkeypatch.setattr(speaker_turns, "post", lambda url, body: b'{"segments": []}')
    with pytest.raises(ReplayError, match="found no speech"):
        speaker_turns.main(
            [
                str(wav),
                str(tmp_path / "none.json"),
                "--nemo",
                str(files["nemo"]),
                "--encoder",
                str(files["encoder"]),
                "--head",
                str(files["head"]),
            ]
        )


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        body = self.rfile.read(length)
        self.send_response(200 if self.path == "/ok" else 500)
        self.end_headers()
        self.wfile.write(body[:4] if self.path == "/ok" else b"broken")

    def log_message(self, *_: object) -> None:
        return


def test_post_reads_the_answer_and_names_a_refusal_and_ready_waits_for_health() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", speaker_turns.free_port()), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert speaker_turns.post(f"{base}/ok", b"abcdef") == b"abcd"
        with pytest.raises(ReplayError, match="answered 500"):
            speaker_turns.post(f"{base}/bad", b"x")
        speaker_turns.ready(base, FakeServer(["nemo"]))
    finally:
        server.shutdown()


def test_ready_stops_when_the_server_exits_or_never_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gone = FakeServer(["nemo"])
    gone.returncode = 1
    with pytest.raises(ReplayError, match=r"exited \(1\)"):
        speaker_turns.ready("http://127.0.0.1:9", gone)
    monkeypatch.setattr(speaker_turns, "READY_SECONDS", -1.0)
    with pytest.raises(ReplayError, match="never became ready"):
        speaker_turns.ready(f"http://127.0.0.1:{speaker_turns.free_port()}", FakeServer(["nemo"]))
