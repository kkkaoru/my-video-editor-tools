import argparse
import hashlib
import json
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from replay import caption_revision
from replay import multi_speaker_config as settings
from replay import multi_speaker_still as still
from replay.caption_revision import VoiceMap
from replay.core import ReplayError
from replay.speaker_subtitles import SpeakerCue

LEFT = {"id": "left", "name": "左の人", "face": [50, 30, 20, 20], "enroll": [[1, 2]]}
RIGHT = {"id": "right", "name": "右の人", "face": [90, 30, 20, 20], "enroll": [[3, 4.5]],
         "color": "#aabbcc"}  # fmt: skip
CAPTIONS = {"fontSize": 52, "wrap": 9, "iconSize": 200, "iconTop": 48, "gap": 24,
            "unassignedTop": 700}  # fmt: skip
CONFIG = {"version": 1, "still": {"at": 10, "crop": [40, 20, 80, 60]},
          "speakers": [LEFT, RIGHT], "captions": CAPTIONS}  # fmt: skip


def config(**changes: object) -> settings.Config:
    return settings.validated({**CONFIG, **changes})


def write_wav(path: Path, samples: np.ndarray, rate: int = 100) -> None:
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(np.repeat(samples.astype(np.int16), 2).tobytes())


def test_the_config_is_read_with_its_columns() -> None:
    found = config()
    assert found.crop == (40, 20, 80, 60)
    assert found.speakers[1] == settings.Speaker("right", "右の人", (90, 30, 20, 20), ((3.0, 4.5),),
                                              "#AABBCC")  # fmt: skip
    assert still.caption_top(found) == 272
    assert still.panel_height(found) == 810
    assert still.geometry(found).lanes == {"left": -270.0, "right": 270.0}
    assert still.speaker_table(found) == {
        "speakers": [
            {"id": "left", "name": "左の人"},
            {"id": "right", "name": "右の人", "color": "#AABBCC"},
        ]
    }


def test_a_config_with_an_unknown_key_is_refused() -> None:
    with pytest.raises(ReplayError, match="version 1, still, speakers and captions"):
        settings.validated({**CONFIG, "extra": 1})


def test_speakers_out_of_column_order_are_refused() -> None:
    with pytest.raises(ReplayError, match="left, \\(middle,\\) right, in that order"):
        config(speakers=[RIGHT, LEFT])


def test_three_speakers_read_left_middle_right() -> None:
    middle = {"id": "middle", "name": "中の人", "face": [70, 30, 20, 20], "enroll": [[5, 6]]}
    found = config(speakers=[LEFT, middle, RIGHT])
    assert [item.id for item in found.speakers] == ["left", "middle", "right"]


def test_three_speakers_out_of_column_order_are_refused() -> None:
    middle = {"id": "middle", "name": "中の人", "face": [70, 30, 20, 20], "enroll": [[5, 6]]}
    with pytest.raises(ReplayError, match="in that order"):
        config(speakers=[LEFT, RIGHT, middle])


def test_an_enrolment_ending_before_it_starts_is_refused() -> None:
    person = {"id": "left", "name": "a", "face": [0, 0, 2, 2], "enroll": [[5, 4]]}
    with pytest.raises(ReplayError, match="end after they start"):
        settings.speaker(person)


def test_a_malformed_face_box_is_refused() -> None:
    person = {"id": "left", "name": "a", "face": [0, 0, 1, 2], "enroll": [[1, 2]]}
    with pytest.raises(ReplayError, match="face is"):
        settings.speaker(person)


def test_a_bad_colour_is_refused() -> None:
    person = {"id": "left", "name": "a", "face": [0, 0, 2, 2], "enroll": [[1, 2]], "color": "red"}
    with pytest.raises(ReplayError, match="#RRGGBB"):
        settings.speaker(person)


def test_a_blank_name_is_refused() -> None:
    with pytest.raises(ReplayError, match="non-empty"):
        settings.speaker({"id": "left", "name": " ", "face": [0, 0, 2, 2], "enroll": [[1, 2]]})


def test_a_negative_number_is_refused() -> None:
    with pytest.raises(ReplayError, match="out of range"):
        config(still={"at": -1, "crop": [0, 0, 2, 2]})


def test_a_text_number_is_refused() -> None:
    with pytest.raises(ReplayError, match="is a number"):
        config(still={"at": "1", "crop": [0, 0, 2, 2]})


def test_a_zero_wrap_is_refused() -> None:
    with pytest.raises(ReplayError, match="wrap"):
        config(captions={**CAPTIONS, "wrap": 0})


def test_rows_stack_the_speakers_top_first() -> None:
    found = config(captions={**CAPTIONS, "rows": ["left", "right"]}, overlaps=True)
    assert (found.rows, found.overlaps) == (("left", "right"), True)
    # the captions' outline starts at the icon's top (48, 350) and the gap's end (-262 + rim)
    shape = still.geometry(found)
    assert (shape.font_size, shape.wrap, shape.unassigned_top, shape.left) == (52.0, 9, 700, True)
    assert {who: round(x, 4) for who, x in shape.lanes.items()} == {
        "left": -248.2709, "right": -248.2709}  # fmt: skip
    assert round(shape.top, 4) == 16.7011
    assert {who: round(y, 4) for who, y in shape.tops.items()} == {
        "left": 16.7011, "right": 318.7011}  # fmt: skip
    assert (round(still.rim(52), 4), round(still.ink_shift(52), 4)) == (7.7291, 31.2989)
    assert (still.icon_height(found), still.rows_bottom(found)) == (278, 628)
    assert still.geometry(config()).tops == {}


def test_rows_must_list_every_speaker() -> None:
    with pytest.raises(ReplayError, match="captions.rows"):
        config(captions={**CAPTIONS, "rows": ["left"]})


def test_overlaps_is_a_boolean() -> None:
    with pytest.raises(ReplayError, match="overlaps, assignAll and voiceOnly are true or false"):
        config(overlaps="yes")


def test_missing_caption_keys_are_refused() -> None:
    with pytest.raises(ReplayError, match="captions has"):
        config(captions={"fontSize": 52})


def test_the_still_places_the_characters_below_the_icons() -> None:
    frame = Image.new("RGB", (160, 90), (0, 0, 255))
    frame.paste((255, 0, 0), (50, 30, 70, 50))  # the left face
    picture = still.still(frame, config())
    assert picture.size == (1080, 1920)
    assert picture.getpixel((540, 1900)) == (0, 0, 255)
    assert picture.getpixel((270, 148)) == (255, 0, 0)  # the left icon's centre
    assert picture.getpixel((270, 50)) == (255, 255, 255)  # its ring
    assert picture.getpixel((540, 300)) == (0, 0, 255)  # the backdrop


def test_panels_give_each_speaker_a_window_side_by_side() -> None:
    found = config(panels={"sourceWidth": 30, "canvasWidth": 580})
    assert (found.panels, still.panel_height(found)) == ((30, 580), 1160)
    frame = Image.new("RGB", (160, 90), (0, 0, 255))
    frame.paste((255, 0, 0), (0, 0, 80, 90))
    picture = still.still(frame, found)
    assert picture.getpixel((100, 1900)) == (255, 0, 0)  # the left speaker's window
    assert picture.getpixel((1000, 1900)) == (0, 0, 255)  # the right one's
    assert picture.getpixel((505, 1900)) == (238, 0, 17)  # fading in over the overlap


def test_the_feather_mask_fades_in_its_top_rows() -> None:
    mask = still.feather_mask(4, 200)
    assert mask.getpixel((0, 0)) == 1
    assert mask.getpixel((0, 199)) == 255


def test_panel_masks_fade_the_later_panel_in_over_the_overlap() -> None:
    masks = still.panel_masks(config(panels={"sourceWidth": 30, "canvasWidth": 580}))
    assert [(at, mask.size) for at, mask in masks] == [(0, (580, 1160)), (500, (580, 1160))]
    assert masks[0][1].getpixel((0, 1159)) == 255
    assert masks[1][1].getpixel((0, 1159)) == 1
    assert masks[1][1].getpixel((79, 1159)) == 253
    assert masks[1][1].getpixel((80, 1159)) == 255
    assert masks[1][1].getpixel((300, 0)) == 1


def test_panels_must_fill_the_canvas_and_fit_the_crop() -> None:
    with pytest.raises(ReplayError, match="fill the canvas"):
        still.panel_masks(config(panels={"sourceWidth": 30, "canvasWidth": 500}))
    with pytest.raises(ReplayError, match="no panels"):
        still.panel_masks(config())
    with pytest.raises(ReplayError, match="panels is"):
        config(panels={"sourceWidth": 30})
    with pytest.raises(ReplayError, match="wider than still.crop"):
        config(panels={"sourceWidth": 100, "canvasWidth": 580})


def test_a_crop_outside_the_frame_is_refused() -> None:
    with pytest.raises(ReplayError, match="outside the frame"):
        still.still(Image.new("RGB", (100, 50)), config())


def test_characters_too_tall_for_the_captions_are_refused() -> None:
    tall = config(still={"at": 0, "crop": [0, 0, 40, 80]})
    with pytest.raises(ReplayError, match="no room"):
        still.still(Image.new("RGB", (160, 90)), tall)


def test_block_levels_floor_silence() -> None:
    levels = still.block_levels(np.array([0.0, 0.0, 0.5, 0.5, 0.1], np.float32), 4)
    assert levels.round(2).tolist() == [-120.0, -6.02, -23.01]


def test_runs_and_joins() -> None:
    assert still.runs([True, True, False, True]) == [(0, 2), (3, 4)]
    assert still.joined([(0, 2), (3, 4), (9, 10)], 1) == [(0, 4), (9, 10)]


def test_a_tempered_note_is_tonal_and_noise_or_quiet_is_not() -> None:
    rate = 8000
    time = np.arange(2 * rate) / rate
    note = 0.1 * np.sin(2 * np.pi * 440 * time)
    detuned = 0.1 * np.sin(2 * np.pi * 452 * time)  # 47 cents sharp
    noise = np.random.default_rng(1).normal(0, 0.1, 2 * rate)
    residual = np.concatenate([note, detuned, noise, note * 0.0001]).astype(np.float32)
    assert still.tonal(residual, rate) == [True, False, False, False]


def test_lasting_tonal_windows_are_music() -> None:
    flags = [True] * 6 + [False] * 3 + [True] * 5 + [False] * 10 + [True] * 9
    assert still.music_spans(flags) == [(0.0, 28.0)]


def test_the_music_is_where_the_separated_voice_vanished() -> None:
    rate = 8000
    rng = np.random.default_rng(2)
    voice = rng.normal(0, 0.1, 8 * rate).astype(np.float32)
    mix = voice.copy()
    mix[2 * rate : 4 * rate] += rng.normal(0, 0.3, 2 * rate).astype(np.float32)
    assert still.removed_spans(mix, voice, rate) == [(2.0, 4.0)]
    assert still.removed_spans(mix, mix, rate) == []  # nothing removed: nothing to splice


def test_the_chat_threshold_is_the_videos_own_rate() -> None:
    offsets = [5.0] * 6 + [70.0] * 2
    assert still.chat_threshold(offsets, 180.0) == pytest.approx(5.2 / 60)


def test_the_chat_reacts_only_inside_the_lagged_window() -> None:
    assert still.chat_reacts((10.0, 20.0), [11.0, 25.0, 40.0], 0.0) is False
    assert still.chat_reacts((10.0, 20.0), [12.0, 34.0], 0.0) is True


def test_quiet_gaps_are_cut_unless_the_chat_reacts() -> None:
    levels = np.full(60, -80.0)
    levels[:4] = -20.0  # sound
    levels[30:34] = -20.0
    labels = [settings.Label(20.0, 21.0, "あ")]  # speech in the quiet
    kept, gaps = still.kept_spans(levels, labels, [], 30.0)
    assert kept == [(0.0, 2.3), (14.7, 17.3), (19.7, 21.3)]
    assert gaps == [
        {"start": 2.3, "end": 14.7, "cut": True, "reason": "quiet"},
        {"start": 17.3, "end": 19.7, "cut": True, "reason": "quiet"},
        {"start": 21.3, "end": 30.0, "cut": True, "reason": "quiet"},
    ]
    kept, gaps = still.kept_spans(levels, labels, [4.0, 5.0, 6.0], 30.0)
    assert kept == [(0.0, 17.3), (19.7, 21.3)]
    assert gaps[0] == {"start": 2.3, "end": 14.7, "cut": False, "reason": "chat"}


def test_a_quiet_start_and_end_are_cut_to_the_edges() -> None:
    levels = np.full(20, -80.0)
    levels[8:12] = -20.0
    kept, _ = still.kept_spans(levels, [], [], 10.0)
    assert kept == [(3.7, 6.3)]


def test_source_times_map_onto_the_delivery_clock() -> None:
    kept = [(0.0, 2.0), (5.0, 8.0)]
    assert still.to_delivery(6.0, kept) == 3.0
    assert still.to_delivery(3.0, kept) is None


def test_turns_split_at_speaker_changes_and_pauses() -> None:
    label = settings.Label
    labels = [label(1.2, 2, "b"), label(0, 1, "a"), label(3, 4, "c"), label(4.1, 5, "d")]
    assert still.turns(labels, ["left", "left", "left", "right"]) == [
        ("left", [label(0, 1, "a"), label(1.2, 2, "b")]),
        ("left", [label(3, 4, "c")]),
        ("right", [label(4.1, 5, "d")]),
    ]


def test_turns_of_two_voices_at_once_stay_whole() -> None:
    label = settings.Label
    labels = [label(0, 1, "a"), label(0.5, 1.2, "x"), label(1.1, 2, "b"), label(1.3, 2.2, "y")]
    assert still.turns(labels, ["left", "right", "left", "right"]) == [
        ("left", [label(0, 1, "a"), label(1.1, 2, "b")]),
        ("right", [label(0.5, 1.2, "x"), label(1.3, 2.2, "y")]),
    ]


def test_spliced_words_are_read_as_labels() -> None:
    assert still.words_of([[1, 2.5, "や"]]) == [settings.Label(1.0, 2.5, "や")]
    with pytest.raises(ReplayError, match="start, end, text"):
        still.words_of([[1, 2, 3]])
    with pytest.raises(ReplayError, match="start, end, text"):
        still.words_of({})


def test_pieces_end_at_a_phrase_boundary_in_their_second_half() -> None:
    label = settings.Label
    group = [label(0, 1, "あい、"), label(1, 2, "うえ"), label(2, 3, "お"), label(3, 4, " かき")]
    assert still.pieces(group, 5) == [
        [label(0, 1, "あい、"), label(1, 2, "うえ")],
        [label(2, 3, "お"), label(3, 4, " かき")],
    ]
    assert still.pieces([label(0, 1, "あいう"), label(1, 2, "えおか")], 4) == [
        [label(0, 1, "あいう")], [label(1, 2, "えおか")]
    ]  # fmt: skip


def test_cues_keep_each_turns_speaker_on_the_delivery_clock() -> None:
    label = settings.Label
    grouped = [("left", [label(0, 1, "あいう"), label(1, 2, "えお"), label(2, 3, "かき")]),
               ("right", [label(1.5, 2.5, "さ")]), ("left", [label(3.5, 4, "た")])]  # fmt: skip
    found = still.cues(grouped, [(0.0, 3.0), (3.6, 9.0)], 5)
    assert found == [
        SpeakerCue(0.0, 2.0, "left", "あいうえお"),
        SpeakerCue(1.5, 2.5, "right", "さ"),
        SpeakerCue(2.0, 3.0, "left", "かき"),
    ]


def test_a_speakers_overlapping_captions_are_trimmed_or_dropped() -> None:
    found = still.lane_cues([
        SpeakerCue(0.0, 3.0, "left", "a"), SpeakerCue(2.0, 4.0, "left", "b"),
        SpeakerCue(2.0, 2.5, "left", "c"),
    ])  # fmt: skip
    assert found == [SpeakerCue(0.0, 2.0, "left", "a"), SpeakerCue(2.0, 2.5, "left", "c")]


def test_the_srt_tags_each_identified_speaker() -> None:
    text = still.srt([SpeakerCue(3661.5, 3662.25, "unassigned", "うん"),
                      SpeakerCue(1.0, 2.0, "left", "やあ")])  # fmt: skip
    assert text == (
        "1\n00:00:01,000 --> 00:00:02,000\n[left] やあ\n\n2\n01:01:01,500 --> 01:01:02,250\nうん\n"
    )


def test_labels_and_wavs_are_read(tmp_path: Path) -> None:
    path = tmp_path / "labels.json"
    path.write_text(json.dumps({"labels": [{"start": 1, "end": 2, "text": "や"}]}), "utf-8")
    assert settings.read_labels(path) == [settings.Label(1.0, 2.0, "や")]
    path.write_text(json.dumps({"labels": {}}), "utf-8")
    with pytest.raises(ReplayError, match="not a list"):
        settings.read_labels(path)
    write_wav(tmp_path / "a.wav", np.array([16384, -16384]))
    samples, rate = settings.read_mono(tmp_path / "a.wav")
    assert (samples.tolist(), rate) == ([0.5, -0.5], 100)


def test_an_8_bit_wav_is_refused(tmp_path: Path) -> None:
    with wave.open(str(tmp_path / "a.wav"), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(1)
        stream.setframerate(100)
        stream.writeframes(b"\x80")
    with pytest.raises(ReplayError, match="16-bit"):
        settings.read_mono(tmp_path / "a.wav")


def test_the_delivered_audio_replaces_music_and_cuts(tmp_path: Path) -> None:
    write_wav(tmp_path / "mix.wav", np.full(1000, 1000))
    write_wav(tmp_path / "voice.wav", np.full(1000, 10))
    still.delivered_audio(tmp_path / "mix.wav", tmp_path / "voice.wav", [(1.0, 2.0)],
                          [(0.5, 1.5), (8.0, 9.0)], tmp_path / "out.wav")  # fmt: skip
    samples, _ = settings.read_mono(tmp_path / "out.wav")
    assert len(samples) == 200
    assert (samples * settings.SAMPLE_PEAK).round().tolist()[45:55] == [1000.0] * 5 + [10.0] * 5
    assert samples[0] == 0.0


def test_audio_of_two_formats_is_refused(tmp_path: Path) -> None:
    write_wav(tmp_path / "mix.wav", np.zeros(10), 100)
    write_wav(tmp_path / "voice.wav", np.zeros(10), 200)
    with pytest.raises(ReplayError, match="differ in format"):
        still.delivered_audio(tmp_path / "mix.wav", tmp_path / "voice.wav", [], [],
                              tmp_path / "out.wav")  # fmt: skip


def edit_arguments(tmp_path: Path, owners: object) -> argparse.Namespace:
    (tmp_path / "config.json").write_text(json.dumps(CONFIG), "utf-8")
    mix = np.zeros(1000)
    mix[100:300] = 8000
    mix[700:900] = 8000
    write_wav(tmp_path / "mix.wav", mix)
    write_wav(tmp_path / "voice.wav", mix)
    labels = [
        {"start": 1.2, "end": 2.0, "text": "やあ"},
        {"start": 7.2, "end": 8.0, "text": "うん"},
    ]
    (tmp_path / "labels.json").write_text(json.dumps({"labels": labels}), "utf-8")
    (tmp_path / "speakers.json").write_text(json.dumps({"labels": owners}), "utf-8")
    (tmp_path / "chat.json").write_text("", "utf-8")
    return argparse.Namespace(
        config=tmp_path / "config.json", mix=tmp_path / "mix.wav", vocals=tmp_path / "voice.wav",
        labels=tmp_path / "labels.json", speakers=tmp_path / "speakers.json",
        chat=tmp_path / "chat.json", work=tmp_path / "work",
    )  # fmt: skip


def test_edit_writes_the_cuts_and_cues(tmp_path: Path) -> None:
    arguments = edit_arguments(tmp_path, ["left", "right"])
    summary = still.edit(arguments)
    assert summary == {"sourceSeconds": 10.0, "deliverySeconds": 6.6, "cuts": 1, "chatKept": 0,
                       "music": 0, "cues": 2}  # fmt: skip
    document = json.loads((tmp_path / "work" / "edit.json").read_text("utf-8"))
    assert document["cues"] == [[1.2, 2.0, "left", "やあ"], [3.8, 4.6, "right", "うん"]]
    assert (tmp_path / "work" / "delivered.wav").is_file()
    assert (tmp_path / "work" / "filter.txt").read_text("utf-8") == (
        "select='between(t,0.000,3.300)+between(t,6.700,10.000)'\n"
    )


def test_edit_delivers_the_voice_throughout_when_voice_only(tmp_path: Path) -> None:
    arguments = edit_arguments(tmp_path, ["left", "right"])
    (tmp_path / "config.json").write_text(json.dumps({**CONFIG, "voiceOnly": True}), "utf-8")
    voice = np.zeros(1000)
    voice[100:300] = 4000
    voice[700:900] = 4000
    write_wav(tmp_path / "voice.wav", voice)
    summary = still.edit(arguments)
    assert summary["music"] == 1
    assert json.loads((tmp_path / "work" / "edit.json").read_text("utf-8"))["music"] == [
        [0.0, 10.0]
    ]
    samples, _ = settings.read_mono(tmp_path / "work" / "delivered.wav")
    assert round(float(samples.max()) * settings.SAMPLE_PEAK) == 4000


def test_edit_reads_the_spliced_words_of_an_overlap(tmp_path: Path) -> None:
    arguments = edit_arguments(tmp_path, ["left", "right"])
    words = [[1.2, 2.0, "やあ"], [1.4, 2.0, "うん"]]
    document = {"labels": ["left", "right"], "words": words}
    (tmp_path / "speakers.json").write_text(json.dumps(document), "utf-8")
    still.edit(arguments)
    document = json.loads((tmp_path / "work" / "edit.json").read_text("utf-8"))
    assert document["cues"] == [[1.2, 2.0, "left", "やあ"], [1.4, 2.0, "right", "うん"]]


def test_edit_refuses_an_assignment_of_other_labels(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="not of these labels"):
        still.edit(edit_arguments(tmp_path, ["left"]))


def test_edit_refuses_audio_of_two_rates(tmp_path: Path) -> None:
    arguments = edit_arguments(tmp_path, ["left", "right"])
    write_wav(tmp_path / "voice.wav", np.zeros(10), 200)
    with pytest.raises(ReplayError, match="differ in rate"):
        still.edit(arguments)


def test_the_render_command_loops_the_still() -> None:
    command = still.render_command(Path("s.png"), Path("a.wav"), Path("m.mp4"), "ff", 2.5)
    assert command[:9] == ["ff", "-v", "error", "-nostdin", "-loop", "1", "-framerate", "30", "-i"]
    assert command[16:18] == ["-t", "2.500000"]
    assert "-shortest" not in command
    assert command[-3:] == ["-movflags", "+faststart", "m.mp4"]


def test_render_writes_the_movie_srt_and_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "config.json").write_text(json.dumps(CONFIG), "utf-8")
    work = tmp_path / "work"
    work.mkdir()
    cues = [[0.0, 1.0, "left", "やあ"], [0.5, 1.5, "right", "うん"]]
    (work / "edit.json").write_text(json.dumps({"cues": cues}), "utf-8")
    write_wav(work / "delivered.wav", np.zeros(400), 200)
    video = {"width": 1080, "height": 1920, "r_frame_rate": "30/1", "nb_frames": "60",
             "start_time": "0.000000"}  # fmt: skip

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[0] == "ff":
            assert command[16:18] == ["-t", "2.000000"]
            Path(command[-1]).write_bytes(b"movie")
        return subprocess.CompletedProcess(command, 0, json.dumps({"streams": [video]}), "")

    monkeypatch.setattr(subprocess, "run", run)
    movie = tmp_path / "out" / "m.mp4"
    arguments = argparse.Namespace(config=tmp_path / "config.json", work=work,
                                   still=tmp_path / "s.png", movie=movie, ffmpeg="ff",
                                   ffprobe="probe", reuse=None, floor=None,
                                   source=None)  # fmt: skip
    written = still.render(arguments)
    assert [path.name for path in written] == ["m.mp4", "m.srt", "m.captions.json",
                                               "m.srt.speakers.json"]  # fmt: skip
    plan = json.loads((tmp_path / "out" / "m.captions.json").read_text("utf-8"))
    assert [title["x"] for title in plan["titles"]] == [-270.0, 270.0]
    with pytest.raises(ReplayError, match="exists already"):
        still.render(arguments)
    monkeypatch.setattr(still, "stream_seconds", lambda _movie, _probe: {"audio": 2.0})
    (work / "edit.json").write_text(json.dumps({"cues": cues, "kept": [[3.0, 4.0], [6.0, 7.0]]}),
                                    "utf-8")  # fmt: skip
    again = vars(arguments) | {"movie": tmp_path / "again" / "m.mp4", "reuse": movie,
                               "source": tmp_path / "source.mp4"}  # fmt: skip
    assert still.render(argparse.Namespace(**again))[-1].name == "m.source.json"
    assert (tmp_path / "again" / "m.mp4").stat().st_ino == movie.stat().st_ino
    assert json.loads((tmp_path / "again" / "m.source.json").read_text("utf-8")) == {
        "version": 1,
        "movie": str(tmp_path / "source.mp4"),
        "kept": [[3.0, 4.0], [6.0, 7.0]],
    }
    monkeypatch.setattr(still, "stream_seconds", lambda _movie, _probe: {"audio": 3.0})
    other = vars(arguments) | {"movie": tmp_path / "other" / "m.mp4", "reuse": movie}
    with pytest.raises(ReplayError, match="is not as long as"):
        still.render(argparse.Namespace(**other))


def test_render_refuses_an_edit_without_cues(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text(json.dumps(CONFIG), "utf-8")
    (tmp_path / "edit.json").write_text(json.dumps({"cues": {}}), "utf-8")
    arguments = argparse.Namespace(config=tmp_path / "config.json", work=tmp_path,
                                   movie=tmp_path / "m.mp4")  # fmt: skip
    with pytest.raises(ReplayError, match="no cues"):
        still.render(arguments)


def test_the_still_cli_writes_the_picture(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text(json.dumps(CONFIG), "utf-8")
    Image.new("RGB", (160, 90)).save(tmp_path / "frame.png")
    assert still.main(["still", str(tmp_path / "config.json"), str(tmp_path / "frame.png"),
                       str(tmp_path / "out.png")]) == 0  # fmt: skip
    assert Image.open(tmp_path / "out.png").size == (1080, 1920)


def test_the_still_cli_cuts_the_icons_from_another_image(tmp_path: Path) -> None:
    rows = {**CONFIG, "captions": {**CAPTIONS, "rows": ["left", "right"]}}
    (tmp_path / "config.json").write_text(json.dumps(rows), "utf-8")
    Image.new("RGB", (160, 90), (0, 0, 255)).save(tmp_path / "frame.png")
    Image.new("RGB", (160, 90), (255, 0, 0)).save(tmp_path / "thumb.png")
    assert (
        still.main(
            [
                "still",
                str(tmp_path / "config.json"),
                str(tmp_path / "frame.png"),
                str(tmp_path / "out.png"),
                "--icons",
                str(tmp_path / "thumb.png"),
            ]
        )
        == 0
    )
    icon = Image.open(tmp_path / "out.speaker-left.png").convert("RGB")
    assert icon.getpixel((100, 100)) == (255, 0, 0)


def test_the_edit_and_render_clis_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(still, "edit", lambda arguments: {"cues": 0})
    monkeypatch.setattr(still, "render", lambda arguments: [Path("m.mp4")])
    assert still.main(["edit", *["x"] * 7]) == 0
    assert still.main(["render", *["x"] * 4]) == 0


def check_run(streams: list[dict[str, str]]) -> object:
    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, json.dumps({"streams": streams}), "")

    return run


def rendered_delivery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "config.json").write_text(json.dumps(CONFIG), "utf-8")
    work = tmp_path / "work"
    work.mkdir()
    (work / "edit.json").write_text(
        json.dumps({"cues": [[0.0, 1.0, "left", "やあ"], [0.5, 1.5, "right", "うん"]]}), "utf-8"
    )
    write_wav(work / "delivered.wav", np.zeros(400), 200)
    video = {"width": 1080, "height": 1920, "r_frame_rate": "30/1", "nb_frames": "60",
             "start_time": "0.000000"}  # fmt: skip

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[0] == "ff":
            Path(command[-1]).write_bytes(b"movie")
        return subprocess.CompletedProcess(command, 0, json.dumps({"streams": [video]}), "")

    monkeypatch.setattr(subprocess, "run", run)
    movie = tmp_path / "m.mp4"
    still.render(argparse.Namespace(config=tmp_path / "config.json", work=work,
                                    still=tmp_path / "s.png", movie=movie, ffmpeg="ff",
                                    ffprobe="probe", reuse=None, floor=None,
                                    source=None))  # fmt: skip
    return movie


def test_check_passes_a_movie_whose_picture_ends_with_its_sound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = rendered_delivery(tmp_path, monkeypatch)
    streams = [{"codec_type": "video", "duration": "2.000000"},
               {"codec_type": "audio", "duration": "1.990000"}]  # fmt: skip
    monkeypatch.setattr(subprocess, "run", check_run(streams))
    assert still.main(["check", str(movie)]) == 0
    assert still.check(movie, "ff", "probe") == {
        "movie": str(movie), "seconds": {"video": 2.0, "audio": 1.99}, "decoded": True, "titles": 2
    }  # fmt: skip


def test_check_refuses_a_picture_longer_than_its_sound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = rendered_delivery(tmp_path, monkeypatch)
    streams = [{"codec_type": "video", "duration": "4.0"},
               {"codec_type": "audio", "duration": "2.0"}]  # fmt: skip
    monkeypatch.setattr(subprocess, "run", check_run(streams))
    with pytest.raises(ReplayError, match="differ in length"):
        still.check(movie, "ff", "probe")


def test_check_refuses_speakers_that_differ_from_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = rendered_delivery(tmp_path, monkeypatch)
    (tmp_path / "m.srt.speakers.json").write_text('{"speakers": {}}', "utf-8")
    streams = [{"codec_type": "video", "duration": "2.0"},
               {"codec_type": "audio", "duration": "2.0"}]  # fmt: skip
    monkeypatch.setattr(subprocess, "run", check_run(streams))
    with pytest.raises(ReplayError, match="does not match"):
        still.check(movie, "ff", "probe")


def test_stream_seconds_needs_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", lambda command, **_: subprocess.CompletedProcess(
        command, 0, '{"streams": {}}', ""))  # fmt: skip
    with pytest.raises(ReplayError, match="has no streams"):
        still.stream_seconds(Path("m.mp4"), "probe")


def test_a_rows_still_leaves_the_icons_to_the_viewers() -> None:
    frame = Image.new("RGB", (160, 90), (0, 0, 255))
    frame.paste((255, 0, 0), (50, 30, 70, 50))
    picture = still.still(frame, config(captions={**CAPTIONS, "rows": ["left", "right"]}))
    assert picture.getpixel((124, 148)) == (0, 0, 255)  # no icon baked at the left


def test_rows_icons_ring_the_face_in_the_speakers_colour(tmp_path: Path) -> None:
    found = config(captions={**CAPTIONS, "rows": ["left", "right"]})
    frame = Image.new("RGB", (160, 90), (0, 0, 255))
    frame.paste((255, 0, 0), (90, 30, 110, 50))  # the right face
    written = still.write_icons(frame, found, tmp_path / "s.png")
    assert [path.name for path in written] == ["s.speaker-left.png", "s.speaker-right.png"]
    right = Image.open(written[1])
    assert right.size == (200, 200)  # the name is drawn by the viewers, below it in its box
    assert right.getpixel((100, 100)) == (255, 0, 0, 255)  # the face
    assert right.getpixel((100, 2)) == (170, 187, 204, 255)  # the ring in its colour
    assert right.getpixel((0, 0)) == (0, 0, 0, 0)  # outside the disc
    assert Image.open(written[0]).getpixel((100, 2)) == (255, 255, 255, 255)  # no colour: white
    assert still.speaker_table(found, tmp_path / "s.png")["speakers"] == [
        {"id": "left", "name": "左の人", "icon": str((tmp_path / "s.speaker-left.png").resolve()),
         "iconSha256": hashlib.sha256(written[0].read_bytes()).hexdigest(),
         "iconBox": [60, 48, 200, 278]},
        {"id": "right", "name": "右の人", "color": "#AABBCC",
         "icon": str((tmp_path / "s.speaker-right.png").resolve()),
         "iconSha256": hashlib.sha256(written[1].read_bytes()).hexdigest(),
         "iconBox": [60, 350, 200, 278]},
    ]  # fmt: skip


def test_the_still_cli_writes_the_rows_icons(tmp_path: Path) -> None:
    rows = {**CONFIG, "captions": {**CAPTIONS, "rows": ["left", "right"]}}
    (tmp_path / "config.json").write_text(json.dumps(rows), "utf-8")
    Image.new("RGB", (160, 90)).save(tmp_path / "frame.png")
    arguments = ["still", str(tmp_path / "config.json"), str(tmp_path / "frame.png"),
                 str(tmp_path / "out.png")]  # fmt: skip
    assert still.main(arguments) == 0
    assert Image.open(tmp_path / "out.speaker-right.png").size == (200, 200)


BANNER = {"text": "お泊り", "fontSize": 104, "colorTop": "#5a1f7a", "colorBottom": "#3B145A"}


def test_a_text_logo_is_drawn_by_the_viewers_and_the_rows_start_below_it(tmp_path: Path) -> None:
    rows = {**CAPTIONS, "rows": ["left", "right"], "banner": BANNER, "safeLeftPercent": 10,
            "safeRightPercent": 2.5}  # fmt: skip
    found = config(captions=rows)
    assert found.banner == settings.Banner("お泊り", 104.0, "#5A1F7A", "#3B145A")
    assert still.safe_margins(found) == (108, 27)
    assert round(still.row_width(found), 4) == 693.5418  # 721 less the name gap twice, the
    # outline twice (the rows' ink keeps ``NAME_GAP`` clear of the margins)
    style = still.banner_style(found)
    assert [style["fontSize"], style["gradientTop"], style["gradientBottom"]] == [
        104.0, "#5A1F7A", "#3B145A"]  # fmt: skip
    # bolder by 3% of the size, one white outline of 6%, an outer one of no width, no shadow
    assert [style["faceGrow"], style["keyline"], style["whiteBorder"], style["rim"]] == [
        3.12, 3.12, 9.36, 9.36]  # fmt: skip
    assert [style["whiteBorderColor"], style["rimColor"], style["shadowOpacity"]] == [
        "#FFFFFF", "#000000", 0.0]  # fmt: skip
    assert still.banner_height(found) == 170
    assert still.row_tops(found) == {"left": 242, "right": 544}
    assert still.row_tops(found, 1077) == {"left": 357, "right": 659}  # halfway below the logo
    assert still.row_tops(found, 830) == {"left": 242, "right": 544}  # under 2 gaps free
    assert {who: round(x, 4) for who, x in still.geometry(found).lanes.items()} == {
        "left": -194.2709, "right": -194.2709}  # fmt: skip
    frame = Image.new("RGB", (160, 90), (200, 230, 250))
    assert still.still(frame, found).getpixel((540, 98)) == (200, 230, 250)  # never in the picture
    movie = tmp_path / "m.mp4"
    assert still.write_edits(found, movie) == [tmp_path / "m.caption-edits.json"]
    edits = json.loads((tmp_path / "m.caption-edits.json").read_text("utf-8"))
    assert edits == {
        "version": 1, "titles": [], "offsetX": 0, "offsetY": 0, "spacing": 0, "icons": {},
        "label": {"share": 0.18}, "typeOn": False,
        "banner": {"text": "お泊り", "x": 0, "top": 48, "style": style},
        "safeLeftPercent": 10, "safeRightPercent": 2.5,
    }  # fmt: skip
    with pytest.raises(ReplayError, match="exists already"):
        still.write_edits(found, movie)
    assert still.write_edits(config(), tmp_path / "n.mp4") == [tmp_path / "n.caption-edits.json"]


def test_the_rows_sit_halfway_between_the_logo_and_the_measured_scene() -> None:
    picture = Image.new("RGB", (1080, 1920), (190, 230, 250))
    assert still.scene_top(picture) == 1920  # a plain backdrop has no scene
    picture.paste((250, 250, 250), (500, 1200, 560, 1920))  # a character's top at 1200
    picture.paste((150, 190, 210), (0, 1100, 10, 1110))  # too few pixels to be the scene
    assert still.scene_top(picture) == 1200
    found = config(captions={**CAPTIONS, "rows": ["left", "right"]})
    assert still.row_box(found) == 278
    assert still.row_tops(found, 1920) == {"left": 670, "right": 972}  # halfway: top to scene
    assert still.row_tops(found, 1200) == {"left": 310, "right": 612}
    assert still.row_tops(found, 500) == {"left": 48, "right": 350}  # never above iconTop
    assert {who: round(y, 4) for who, y in still.geometry(found, 1200).tops.items()} == {
        "left": 278.7011, "right": 580.7011}  # fmt: skip
    assert still.speaker_table(found, None, 1200) == {
        "speakers": [{"id": "left", "name": "左の人"},
                     {"id": "right", "name": "右の人", "color": "#AABBCC"}]}  # fmt: skip


def test_render_places_the_rows_above_the_scene_of_its_still(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = {**CONFIG, "captions": {**CAPTIONS, "rows": ["left", "right"]}}
    (tmp_path / "config.json").write_text(json.dumps(rows), "utf-8")
    frame = Image.new("RGB", (160, 90), (0, 0, 255))
    frame.paste((255, 255, 255), (40, 25, 120, 80))  # the characters, from crop row 5
    frame.save(tmp_path / "frame.png")
    assert still.main(["still", str(tmp_path / "config.json"), str(tmp_path / "frame.png"),
                       str(tmp_path / "s.png")]) == 0  # fmt: skip
    assert still.scene_top(Image.open(tmp_path / "s.png")) == 1173  # its resampled edge
    work = tmp_path / "work"
    work.mkdir()
    (work / "edit.json").write_text(
        json.dumps({"cues": [[0.0, 1.0, "left", "やあ"], [1.5, 2.0, "right", "うん"]]}), "utf-8"
    )
    write_wav(work / "delivered.wav", np.zeros(400), 200)
    video = {"width": 1080, "height": 1920, "r_frame_rate": "30/1", "nb_frames": "60",
             "start_time": "0.000000"}  # fmt: skip

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[0] == "ff":
            Path(command[-1]).write_bytes(b"movie")
        return subprocess.CompletedProcess(command, 0, json.dumps({"streams": [video]}), "")

    monkeypatch.setattr(subprocess, "run", run)
    heard: list[Path] = []

    def voice_map(_ffmpeg: str, movie: Path) -> VoiceMap:
        heard.append(movie)
        return VoiceMap()

    monkeypatch.setattr(caption_revision, "voice_map", voice_map)
    still.render(argparse.Namespace(config=tmp_path / "config.json", work=work,
                                    still=tmp_path / "s.png", movie=tmp_path / "out" / "m.mp4",
                                    ffmpeg="ff", ffprobe="probe", reuse=None,
                                    floor=None, source=None))  # fmt: skip
    assert heard == [tmp_path / "out" / "m.mp4"]  # the rows start on the delivered voice
    plan = json.loads((tmp_path / "out" / "m.captions.json").read_text("utf-8"))
    # Captions at the largest size whose three-line rows fit above the scene (111 px).
    assert plan["style"]["fontSize"] == 111
    assert [item["iconBox"][1] for item in plan["speakers"]] == [51, 598]
    # Motion y: each outline's top at its icon's (51, 598), not the box's
    assert [round(title["y"], 2) for title in plan["titles"]] == [795.82, 248.82]
    lower = argparse.Namespace(config=tmp_path / "config.json", work=work,
                               still=tmp_path / "s.png", movie=tmp_path / "low" / "m.mp4",
                               ffmpeg="ff", ffprobe="probe", reuse=None, floor=1500,
                               source=None)  # fmt: skip
    still.render(lower)
    plan = json.loads((tmp_path / "low" / "m.captions.json").read_text("utf-8"))
    # a floor below the scene (over the picture, above the faces) gives the rows more room
    assert (plan["style"]["fontSize"], plan["speakers"][0]["iconBox"][1]) == (116, 192)


def test_row_captions_take_the_largest_size_that_fits_three_lines() -> None:
    rows = config(captions={**CAPTIONS, "rows": ["left", "right"]})
    assert still.row_height(10) == pytest.approx(47.0419, abs=1e-4)
    assert still.fitted(rows, 1173).font_size == 111  # the height above the scene decides
    wrapped = config(captions={**CAPTIONS, "rows": ["left", "right"], "wrap": 12})
    assert still.fitted(wrapped, 1173).font_size == 88  # three lines must hold a 24-grapheme cue
    assert still.fitted(rows, 600).font_size == 52  # never below the config's size


def test_a_bad_text_logo_or_safe_zone_is_refused() -> None:
    with pytest.raises(ReplayError, match="needs captions.rows"):
        still.still(Image.new("RGB", (160, 90)), config(captions={**CAPTIONS, "banner": BANNER}))
    with pytest.raises(ReplayError, match="has no text logo"):
        still.banner_style(config())
    with pytest.raises(ReplayError, match="captions.banner is"):
        config(captions={**CAPTIONS, "banner": {**BANNER, "colorTop": "purple"}})
    with pytest.raises(ReplayError, match="captions.banner is"):
        config(captions={**CAPTIONS, "banner": {**BANNER, "text": " "}})
    with pytest.raises(ReplayError, match="is at most 40 %"):
        config(captions={**CAPTIONS, "safeLeftPercent": 41, "safeRightPercent": 0})
    with pytest.raises(ReplayError, match="safeRightPercent is a number"):
        config(captions={**CAPTIONS, "safeLeftPercent": 5})
    with pytest.raises(ReplayError, match="still has at, crop and backdrop"):
        config(still={"at": 10, "crop": [40, 20, 80, 60], "logo": [0, 0, 8, 8]})


def test_rows_are_paged_at_natural_breaks_in_three_lines_at_most() -> None:
    fixtures = Path(__file__).resolve().parent / "fixtures"
    plan = json.loads((fixtures / "caption-plan-v2.json").read_text(encoding="utf-8"))
    frames = list(range(10, 33))  # one onset per grapheme and line break
    plan["titles"][0] |= {"text": "今日はみんなで一緒に\nご飯を食べに\n行きました",
                          "graphemeFrames": frames}  # fmt: skip
    titles = still.paged(plan, 400)["titles"]
    assert isinstance(titles, list)
    left = [title for title in titles if title.get("speaker") == "left"]
    assert [title["text"] for title in left] == ["今日はみんなで\n一緒にご飯を\n食べに行きました",
                                                 "またね"]  # fmt: skip
    assert [title["y"] for title in left] == [-430.0, -430.0]  # each row keeps its top
    assert [title["text"] for title in titles if title.get("speaker") == "right"] == [
        "よろしくね"]  # fmt: skip
    assert [title["text"] for title in titles if "speaker" not in title] == [
        "わいわい", "がやがや", "おわり"]  # fmt: skip
    rows = config(captions={**CAPTIONS, "rows": ["left", "right"]})
    assert round(still.row_width(rows), 4) == 720.5418


def test_contrast_is_the_wcag_ratio_of_two_colours() -> None:
    assert still.contrast("#FFFFFF", "#000000") == pytest.approx(21.0)
    assert round(still.contrast("#FFF6AF", "#FFFFFF"), 2) == 1.1
    assert round(still.contrast("#6CD4FF", "#FFFFFF"), 2) == 1.68
    assert round(still.luminance("#808080"), 4) == 0.2159


def test_only_a_speaker_given_a_keyline_draws_one() -> None:
    fixtures = Path(__file__).resolve().parent / "fixtures"
    plan = json.loads((fixtures / "caption-plan-v2.json").read_text(encoding="utf-8"))
    plan["speakers"] = [item for item in plan["speakers"] if item["id"] != "middle"]
    plan["titles"] = [title for title in plan["titles"] if title.get("speaker") != "middle"]
    found, ratios = still.contrasted(plan, config(speakers=[LEFT, {**RIGHT, "keyline": 0.03}]))
    assert ratios == {
        "left": {"fillOnWhite": 1.53, "fillOnBlack": 8.54, "keyline": 0.66},
        "right": {"fillOnWhite": 1.3, "fillOnBlack": 12.5, "keyline": 1.2},
    }  # fmt: skip
    titles = found["titles"]
    assert isinstance(titles, list)
    assert ["style" in title for title in titles] == [False, True, False, False, False, False]
    assert titles[1]["style"] == {**plan["style"], "keyline": 1.2}  # the outline unmoved
    plan["style"]["whiteBorder"] = 1.0  # a keyline never passes the white band
    wide = config(speakers=[LEFT, {**RIGHT, "keyline": 0.2}])
    assert still.contrasted(plan, wide)[1]["right"] == {"fillOnWhite": 1.3, "fillOnBlack": 12.5,
                                                        "keyline": 1.0}  # fmt: skip


def test_a_speakers_keyline_is_a_small_share_of_the_size() -> None:
    assert config(speakers=[LEFT, {**RIGHT, "keyline": 0.03}]).speakers[1].keyline == 0.03
    assert config().speakers[1].keyline is None
    with pytest.raises(ReplayError, match="keyline is at most 0.2"):
        config(speakers=[LEFT, {**RIGHT, "keyline": 0.5}])
    with pytest.raises(ReplayError, match="keyline is a number"):
        config(speakers=[LEFT, {**RIGHT, "keyline": "thin"}])


def test_a_speakers_name_is_never_paged_apart() -> None:
    fixtures = Path(__file__).resolve().parent / "fixtures"
    plan = json.loads((fixtures / "caption-plan-v2.json").read_text(encoding="utf-8"))
    plan["titles"][0] |= {"text": "あのみらいちゃがかしすみるくんちに来た",
                          "graphemeFrames": list(range(10, 29))}  # fmt: skip
    titles = still.paged(plan, 250)["titles"]
    assert isinstance(titles, list)
    assert [t["text"] for t in titles if t.get("speaker") == "left"] == [
        "あのみらい\nちゃがか", "しすみるくん\nちに来た", "またね"]  # fmt: skip
    plan["speakers"][0]["name"], plan["speakers"][2]["name"] = "みらいちゃ", "かしすみるく"
    titles = still.paged(plan, 250)["titles"]
    assert isinstance(titles, list)
    assert [t["text"] for t in titles if t.get("speaker") == "left"] == [
        "あの\nみらいちゃが", "かしすみるく\nんちに来た", "またね"]  # fmt: skip


def test_a_clips_joined_ranges_are_never_paged_together() -> None:
    fixtures = Path(__file__).resolve().parent / "fixtures"
    plan = json.loads((fixtures / "caption-plan-v2.json").read_text(encoding="utf-8"))
    plan["titles"][6] |= {"startFrame": 60, "endFrame": 69, "graphemeFrames": [60, 63, 66]}
    whole = still.paged(plan, 400)["titles"]
    assert isinstance(whole, list)
    assert [t["text"] for t in whole if t.get("speaker") == "left"] == ["こんにちはまたね"]
    cut = still.paged(plan, 400, [60])["titles"]
    assert isinstance(cut, list)
    assert [t["text"] for t in cut if t.get("speaker") == "left"] == ["こんにちは", "またね"]
    assert still.joins({"cues": []}, 30) == []
    assert still.joins({"joins": [2.0, 4.5]}, 30) == [60, 135]
    with pytest.raises(ReplayError, match="joins are a list of seconds"):
        still.joins({"joins": [True]}, 30)
    with pytest.raises(ReplayError, match="joins are a list of seconds"):
        still.joins({"joins": 2.0}, 30)
    with pytest.raises(ReplayError, match="joins are in order"):
        still.joins({"joins": [4.5, 2.0]}, 30)


def test_a_word_said_in_pieces_goes_to_one_speaker() -> None:
    labels = [settings.Label(0.0, 0.2, "マ"), settings.Label(0.2, 0.4, "ジ"),
              settings.Label(0.4, 0.6, "で"), settings.Label(1.0, 1.2, "普"),
              settings.Label(1.2, 1.4, "通に"), settings.Label(3.0, 3.2, "マ"),
              settings.Label(3.5, 3.7, "ジ")]  # fmt: skip
    speakers = ["left", "right", "right", "right", "left", "left", "right"]
    assert still.whole_words(labels, speakers) == [
        "left", "left", "right", "left", "left", "left", "right"]  # fmt: skip


def test_a_label_too_long_for_its_graphemes_starts_late() -> None:
    assert still.spoken([settings.Label(1.0, 2.5, "やあ"), settings.Label(3.0, 3.3, "うん")]) == [
        settings.Label(1.7, 2.5, "やあ"), settings.Label(3.0, 3.3, "うん")
    ]  # fmt: skip


def test_a_cue_grows_from_each_word_said_inside_it() -> None:
    cue = SpeakerCue(1.0, 3.0, "left", "黒胡椒がいい")
    words = [
        SpeakerCue(1.0, 1.4, "left", "黒胡椒"),
        SpeakerCue(1.5, 1.8, "left", "が"),
        SpeakerCue(2.0, 2.9, "left", "いい"),
        SpeakerCue(1.5, 1.9, "right", "うん"),
    ]
    assert still.grown([cue], words) == [
        SpeakerCue(1.0, 1.5, "left", "黒胡椒"), SpeakerCue(1.5, 2.0, "left", "黒胡椒が"),
        SpeakerCue(2.0, 3.0, "left", "黒胡椒がいい"),
    ]  # fmt: skip


def test_words_said_at_one_moment_grow_the_cue_once() -> None:
    cue = SpeakerCue(1.0, 3.0, "left", "夢だったの")
    words = [
        SpeakerCue(1.0, 1.4, "left", "夢"),
        SpeakerCue(1.0, 1.3, "left", "だ"),
        SpeakerCue(2.0, 2.4, "left", "った"),
        SpeakerCue(2.0, 2.6, "left", "の"),
    ]
    assert still.grown([cue], words) == [
        SpeakerCue(1.0, 2.0, "left", "夢だ"), SpeakerCue(2.0, 3.0, "left", "夢だったの"),
    ]  # fmt: skip


def test_a_cue_without_words_stays_whole() -> None:
    assert still.grown([SpeakerCue(1.0, 3.0, "left", "やあ")], []) == [
        SpeakerCue(1.0, 3.0, "left", "やあ")
    ]


def test_each_rows_page_starts_on_its_voice_without_taking_the_other_rows() -> None:
    fixtures = Path(__file__).resolve().parent / "fixtures"
    plan = json.loads((fixtures / "caption-plan-v2.json").read_text(encoding="utf-8"))
    page = {key: plan["titles"][0][key] for key in ("x", "y")}
    plan = {**plan, "titles": [
        {**page, "speaker": "right", "text": "うんうん", "startFrame": 0, "endFrame": 60,
         "graphemeFrames": [0, 6, 12, 27]},
        {**page, "speaker": "left", "text": "やあ", "startFrame": 30, "endFrame": 45,
         "graphemeFrames": [30, 36]},
        {**page, "speaker": "left", "text": "ねえ", "startFrame": 45, "endFrame": 60,
         "graphemeFrames": [51, 54]},
    ]}  # fmt: skip
    # the left voice starts at 1.45 s, 0.2 s before "ねえ" shows; the right row's last onset
    # (0.9 s) covers the voice starting at 0.8 s, so "やあ" keeps its start
    voice = VoiceMap(gaps=[(0.7, 0.8), (1.4, 1.45), (2.5, 2.6)])
    titles = still.voiced(plan, voice)["titles"]
    assert isinstance(titles, list)
    assert [(t["text"], t["startFrame"], t["endFrame"], t["graphemeFrames"][0])
            for t in titles] == [("うんうん", 0, 60, 0), ("やあ", 30, 44, 30),
                                 ("ねえ", 44, 60, 44)]  # fmt: skip


def test_a_slice_of_a_delivery_maps_onto_its_source_spans() -> None:
    kept = [(10.0, 20.0), (30.0, 35.0), (50.0, 60.0)]
    assert still.sliced(kept, 8.0, 17.0) == [(18.0, 20.0), (30.0, 35.0), (50.0, 52.0)]
    assert still.sliced(kept, 0.0, 25.0) == kept


def test_a_source_record_is_refused_unless_valid() -> None:
    good = {"version": 1, "movie": "/m/source.mp4", "kept": [[0, 1.5], [2.0, 3.0]]}
    assert still.read_source(good) == good
    for bad, message in (
        ({**good, "version": 2}, "is version 1"),
        ({**good, "movie": "source.mp4"}, "absolute path"),
        ({**good, "kept": []}, "at least one span"),
        ({**good, "kept": [[0, "1"]]}, "are \\[start, end\\] seconds"),
        ({**good, "kept": [[0, True]]}, "are \\[start, end\\] seconds"),
        ({**good, "kept": [[2.0, 3.0], [1.0, 1.5]]}, "never overlap"),
        ({**good, "kept": [[1.0, 1.0]]}, "never overlap"),
    ):
        with pytest.raises(ReplayError, match=message):
            still.read_source(bad)
    with pytest.raises(ReplayError, match="is version 1"):
        still.read_source([])


def test_source_writes_the_record_of_an_earlier_delivery_or_its_slice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "edit.json").write_text(json.dumps({"kept": [[10.0, 20.0], [30.0, 40.0]]}), "utf-8")
    movie = tmp_path / "d" / "probe.mp4"
    movie.parent.mkdir()
    arguments = ["source", str(tmp_path), str(tmp_path / "s.mp4"), str(movie)]
    assert still.main([*arguments, "--within", "5", "15"]) == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / "d" / "probe.source.json")
    record = json.loads((tmp_path / "d" / "probe.source.json").read_text("utf-8"))
    assert record["kept"] == [[15.0, 20.0], [30.0, 35.0]]
    assert still.main(arguments) == 0
    assert json.loads((tmp_path / "d" / "probe.source.json").read_text("utf-8"))["kept"] == [
        [10.0, 20.0], [30.0, 40.0]]  # fmt: skip
    (tmp_path / "edit.json").write_text(json.dumps({"kept": 1}), "utf-8")
    with pytest.raises(ReplayError, match="no kept spans"):
        still.main(arguments)


def test_a_picture_logo_is_read_beside_the_config_and_the_rows_start_below_it(
    tmp_path: Path,
) -> None:
    Image.new("RGBA", (200, 100), (255, 0, 0, 255)).save(tmp_path / "logo.png")
    captions = {**CAPTIONS, "rows": ["left", "right"], "logo": {"image": "logo.png", "width": 400}}
    (tmp_path / "config.json").write_text(json.dumps({**CONFIG, "captions": captions}), "utf-8")
    found = settings.load(tmp_path / "config.json")
    assert found.logo == settings.Logo(tmp_path / "logo.png", 400, 200)
    assert still.header_height(found) == 200
    assert still.row_tops(found) == {"left": 272, "right": 574}
    assert still.fitted(found, 1200).font_size == 90  # 114 if the logo's height were the rows'
    edits, path = still.write_logo(found, tmp_path / "m.mp4")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert edits == {"image": f"m.logo-{digest[:12]}.png", "imageSha256": digest,
                     "box": [340, 48, 400, 200]}  # fmt: skip
    assert Image.open(path).size == (400, 200)
    written = still.write_edits(found, tmp_path / "n.mp4")
    assert [item.name for item in written] == ["n.caption-edits.json", written[1].name]
    logo = json.loads(written[0].read_text("utf-8"))["logo"]
    assert logo["box"] == [340, 48, 400, 200]
    with pytest.raises(ReplayError, match="has no picture logo"):
        still.write_logo(config(), tmp_path / "o.mp4")


def test_a_bad_picture_logo_or_latest_is_refused(tmp_path: Path) -> None:
    rows = {**CAPTIONS, "rows": ["left", "right"]}
    with pytest.raises(ReplayError, match="captions.logo is"):
        settings.validated({**CONFIG, "captions": {**rows, "logo": {"image": "x.png"}}}, tmp_path)
    with pytest.raises(ReplayError, match="is no image"):
        missing = {**rows, "logo": {"image": "x.png", "width": 4}}
        settings.validated({**CONFIG, "captions": missing}, tmp_path)
    with pytest.raises(ReplayError, match="a logo or a banner, not both"):
        config(captions={**rows, "banner": BANNER, "logo": {"image": "x.png", "width": 4}})
    with pytest.raises(ReplayError, match="captions has"):
        config(captions={**CAPTIONS, "latest": True})
    with pytest.raises(ReplayError, match="captions has"):
        config(captions={**rows, "latest": True})


def test_a_long_name_moves_the_icon_in_so_it_stays_inside_the_margin() -> None:
    long = {**LEFT, "name": "とても長い名前の人"}
    found = config(speakers=[long, RIGHT], captions={**CAPTIONS, "rows": ["left", "right"]})
    assert still.icon_inset(found) == 68  # nine graphemes at 36 px and the outline: 336 px
    assert still.icon_column(found) == 336
    assert round(still.row_width(found), 4) == 584.5418
    assert {who: round(x, 4) for who, x in still.geometry(found).lanes.items()} == {
        "left": -112.2709, "right": -112.2709}  # fmt: skip
    assert still.icon_inset(config(captions={**CAPTIONS, "rows": ["left", "right"]})) == 0


def test_a_logo_is_cut_out_of_its_plain_page(tmp_path: Path) -> None:
    page = Image.new("RGB", (40, 30), (255, 255, 255))
    page.paste((240, 80, 160), (10, 8, 30, 22))  # the logo's pink outline
    page.paste((255, 255, 255), (13, 11, 27, 19))  # white inside it stays
    page.save(tmp_path / "page.png")
    assert still.main(["logo", str(tmp_path / "page.png"), str(tmp_path / "logo.png")]) == 0
    logo = Image.open(tmp_path / "logo.png")
    assert (logo.mode, logo.size) == ("RGBA", (20, 14))
    assert logo.getpixel((0, 0)) == (240, 80, 160, 255)
    assert logo.getpixel((10, 7)) == (255, 255, 255, 255)
    with pytest.raises(ReplayError, match="all page"):
        still.logo_cutout(Image.new("RGB", (4, 4), (255, 255, 255)))


def test_render_keeps_both_speakers_when_they_talk_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = {**CONFIG, "captions": {**CAPTIONS, "rows": ["left", "right"]}}
    (tmp_path / "config.json").write_text(json.dumps(rows), "utf-8")
    frame = Image.new("RGB", (160, 90), (0, 0, 255))
    frame.paste((255, 255, 255), (40, 25, 120, 80))
    frame.save(tmp_path / "frame.png")
    assert still.main(["still", str(tmp_path / "config.json"), str(tmp_path / "frame.png"),
                       str(tmp_path / "s.png")]) == 0  # fmt: skip
    work = tmp_path / "work"
    work.mkdir()
    (work / "edit.json").write_text(
        json.dumps({"cues": [[0.0, 1.0, "left", "やあ"], [0.5, 2.0, "right", "うん"]]}), "utf-8"
    )
    write_wav(work / "delivered.wav", np.zeros(400), 200)
    video = {"width": 1080, "height": 1920, "r_frame_rate": "30/1", "nb_frames": "60",
             "start_time": "0.000000"}  # fmt: skip

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[0] == "ff":
            Path(command[-1]).write_bytes(b"movie")
        return subprocess.CompletedProcess(command, 0, json.dumps({"streams": [video]}), "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(caption_revision, "voice_map", lambda _ffmpeg, _movie: VoiceMap())
    still.render(argparse.Namespace(config=tmp_path / "config.json", work=work,
                                    still=tmp_path / "s.png", movie=tmp_path / "out" / "m.mp4",
                                    ffmpeg="ff", ffprobe="probe", reuse=None,
                                    floor=None, source=None))  # fmt: skip
    plan = json.loads((tmp_path / "out" / "m.captions.json").read_text("utf-8"))
    assert [(item["text"], item["speaker"], item["startFrame"], item["endFrame"])
            for item in plan["titles"]] == [
        ("やあ", "left", 0, 30), ("うん", "right", 15, 60)]  # fmt: skip
    assert [item["iconBox"][1] for item in plan["speakers"]] == [51, 598]
    assert "iconSpans" not in plan
    Image.new("RGB", (1080, 1920), (9, 9, 9)).save(tmp_path / "plate.png")
    drawn = {**rows, "still": {"at": 10, "crop": [40, 20, 80, 60], "backdrop": "plate.png"}}
    (tmp_path / "config.json").write_text(json.dumps(drawn), "utf-8")
    still.render(argparse.Namespace(config=tmp_path / "config.json", work=work,
                                    still=tmp_path / "s.png", movie=tmp_path / "d" / "m.mp4",
                                    ffmpeg="ff", ffprobe="probe", reuse=None,
                                    floor=None, source=None))  # fmt: skip
    plan = json.loads((tmp_path / "d" / "m.captions.json").read_text("utf-8"))
    # a drawn backdrop is not the scene: the rows sit above the characters' panel
    assert [item["iconBox"][:2] for item in plan["speakers"]] == [[60, 49], [60, 567]]


def test_a_backdrop_image_replaces_the_blurred_rows(tmp_path: Path) -> None:
    Image.new("RGB", (1080, 1920), (10, 20, 30)).save(tmp_path / "plate.png")
    still_config = {"at": 10, "crop": [40, 20, 80, 60], "backdrop": "plate.png"}
    found = settings.validated({**CONFIG, "still": still_config}, tmp_path)
    assert found.backdrop == tmp_path / "plate.png"
    picture = still.still(Image.new("RGB", (160, 90), (200, 200, 200)), found)
    assert picture.getpixel((540, 5)) == (10, 20, 30)
    Image.new("RGB", (100, 100)).save(tmp_path / "small.png")
    small = settings.validated({**CONFIG, "still": {**still_config, "backdrop": "small.png"}},
                               tmp_path)  # fmt: skip
    with pytest.raises(ReplayError, match="is not the canvas size"):
        still.still(Image.new("RGB", (160, 90)), small)
    with pytest.raises(ReplayError, match="still.backdrop is an image file name"):
        config(still={**still_config, "backdrop": 3})
