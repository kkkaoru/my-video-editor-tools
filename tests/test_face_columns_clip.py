"""A face-columns movie shows both characters side by side, each window keeping her face clear,
and its captions in two slots with their speakers' icons."""

import json
import subprocess
import threading
from pathlib import Path

import numpy as np
import pytest

from replay import face_columns_clip as clip
from replay import face_columns_remote as remote
from replay import gpu_lease
from replay.caption_plan import sha256
from replay.core import ReplayError

STYLE: dict[str, object] = json.loads(
    Path(__file__)
    .with_name("fixtures")
    .joinpath("caption-plan-v2.json")
    .read_text(encoding="utf-8")
)["style"]
DELIVERY_NAME = "2026-11-12_21-59-42_JST_rec-review.mp4"


@pytest.fixture(autouse=True)
def leases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every lease in the test's folder, never the checkout's."""
    directory = tmp_path / "work" / "gpu-leases"
    monkeypatch.setattr(gpu_lease, "root", lambda: directory)
    return directory


def titles() -> list[dict[str, object]]:
    return [
        {"text": "まえ", "startFrame": 90, "endFrame": 100, "x": -262.0, "y": 823.0,
         "graphemeFrames": [90, 95], "speaker": "left", "alignment": "left"},
        {"text": "しないとねそう\nやっぱ", "startFrame": 100, "endFrame": 140, "x": -262.0,
         "y": 823.0, "graphemeFrames": [100, 102, 104, 106, 108, 120, 122, 124, 126, 128, 130],
         "speaker": "left", "alignment": "left"},
        {"text": "ことを", "startFrame": 140, "endFrame": 190, "x": -262.0, "y": 399.0,
         "graphemeFrames": [140, 150, 160], "speaker": "right", "alignment": "left",
         "style": {**STYLE, "keyline": 2.5}},
        {"text": "あと", "startFrame": 200, "endFrame": 260, "x": -262.0, "y": 399.0,
         "graphemeFrames": [200, 210], "speaker": "right"},
    ]  # fmt: skip


def plan() -> dict[str, object]:
    return {
        "version": 2, "clock": "delivery", "movie": DELIVERY_NAME, "burned": False,
        "width": 1080, "height": 1920, "rate": 30, "frames": 400, "style": STYLE,
        "nameplate": None, "safeLeft": 81, "safeRight": 81,
        "speakers": [
            {"id": "left", "name": "ひだり", "colorTop": "#E2C6FF", "colorBottom": "#C48CFF",
             "laneX": -262.0, "icon": "rec.speaker-left.png", "iconSha256": "0" * 64,
             "iconBox": [81, 50, 160, 224]},
            {"id": "right", "name": "みぎ", "colorTop": "#B6EAFF", "colorBottom": "#6CD4FF",
             "laneX": -262.0, "icon": "rec.speaker-right.png", "iconSha256": "1" * 64,
             "iconBox": [81, 474, 160, 224]},
        ],
        "titles": titles(),
    }  # fmt: skip


def config_data(tmp_path: Path) -> dict[str, object]:
    delivery = tmp_path / "rec" / "delivery" / DELIVERY_NAME
    return {
        "version": 2, "delivery": str(delivery), "source": str(tmp_path / "source.mp4"),
        "faces": str(tmp_path / "faces.json"), "plan": str(delivery.with_suffix(".captions.json")),
        "planClock": "delivery", "sound": str(tmp_path / "delivered.wav"),
        "soundClock": "delivery", "ranges": [[100, 150], [180, 250]], "sideSplit": 1300,
        "captionBottom": 1870, "splits": [{"frame": 120, "at": "そう", "speaker": "right"}],
        "cards": [], "root": str(tmp_path / "deliveries"), "folder": "rec-clip-columns",
    }  # fmt: skip


def written(tmp_path: Path, data: dict[str, object]) -> Path:
    path = tmp_path / "face-columns.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def config(tmp_path: Path) -> clip.Config:
    return clip.load(written(tmp_path, config_data(tmp_path)))


def test_a_config_names_its_clip_and_frames(tmp_path: Path) -> None:
    loaded = config(tmp_path)
    assert loaded.frames == 120
    assert loaded.ranges == ((100, 150), (180, 250))
    assert loaded.splits == (clip.Split(120, "そう", "right"),)
    assert loaded.cards == ()
    assert loaded.movie == (
        tmp_path / "deliveries/rec-clip-columns/delivery"
        / "2026-11-12_21-59-42_JST_rec-clip-columns-review.mp4"
    )  # fmt: skip


def test_a_card_is_read_with_its_fade_and_frames(tmp_path: Path) -> None:
    card = {"image": "/c.png", "first": 0, "until": 120, "top": 170, "width": 1040, "fade": 12}
    loaded = clip.load(written(tmp_path, {**config_data(tmp_path), "cards": [card]}))
    assert loaded.cards == (clip.Card(Path("/c.png"), 0, 120, 170, 1040, 12),)
    with pytest.raises(ReplayError, match="fades out inside"):
        clip.load(written(tmp_path, {**config_data(tmp_path), "cards": [{**card, "fade": 0}]}))
    with pytest.raises(ReplayError, match="A card has exactly"):
        clip.load(written(tmp_path, {**config_data(tmp_path), "cards": [{"image": "/c.png"}]}))
    with pytest.raises(ReplayError, match="top is on the canvas"):  # off the canvas
        clip.load(written(tmp_path, {**config_data(tmp_path), "cards": [{**card, "top": 1920}]}))
    with pytest.raises(ReplayError, match="do not overlap"):  # two cards at once
        clip.load(
            written(
                tmp_path,
                {**config_data(tmp_path), "cards": [card, {**card, "first": 60, "until": 180}]},
            )
        )
    before = {key: value for key, value in config_data(tmp_path).items() if key != "cards"}
    legacy = clip.load(written(tmp_path, {**before, "card": card}))
    assert legacy.cards == (clip.Card(Path("/c.png"), 0, 120, 170, 1040, 12),)


def test_a_bad_config_is_refused(tmp_path: Path) -> None:
    good = config_data(tmp_path)
    with pytest.raises(ReplayError, match="version 2 with"):
        clip.load(written(tmp_path, {**good, "extra": 1}))
    with pytest.raises(ReplayError, match="ranges is a list"):
        clip.load(written(tmp_path, {**good, "ranges": []}))
    with pytest.raises(ReplayError, match="A range is"):
        clip.load(written(tmp_path, {**good, "ranges": [[1]]}))
    with pytest.raises(ReplayError, match="runs forward"):
        clip.load(written(tmp_path, {**good, "ranges": [[5, 5]]}))
    with pytest.raises(ReplayError, match="whole number"):
        clip.load(written(tmp_path, {**good, "ranges": [[1.5, 5]]}))
    with pytest.raises(ReplayError, match="one ASCII folder"):
        clip.load(written(tmp_path, {**good, "folder": "a/b"}))
    with pytest.raises(ReplayError, match="absolute path"):
        clip.load(written(tmp_path, {**good, "source": "source.mp4"}))
    with pytest.raises(ReplayError, match="sideSplit is a number"):
        clip.load(written(tmp_path, {**good, "sideSplit": True}))
    with pytest.raises(ReplayError, match="delivery is text"):
        clip.load(written(tmp_path, {**good, "delivery": ""}))
    with pytest.raises(ReplayError, match="planClock is delivery or clip"):
        clip.load(written(tmp_path, {**good, "planClock": "source"}))
    with pytest.raises(ReplayError, match="A split has exactly"):
        clip.load(written(tmp_path, {**good, "splits": [{"frame": 1}]}))
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    with pytest.raises(ReplayError, match="Unreadable config"):
        clip.load(tmp_path / "broken.json")


def test_the_clip_needs_a_stamped_delivery(tmp_path: Path) -> None:
    loaded = clip.load(written(tmp_path, {**config_data(tmp_path), "delivery": "/d/plain.mp4"}))
    with pytest.raises(ReplayError, match="_JST_"):
        _ = loaded.movie


def test_kept_spans_become_source_frames(tmp_path: Path) -> None:
    delivery = tmp_path / "d.mp4"
    delivery.with_suffix(".source.json").write_text(
        json.dumps({"kept": [[53.7, 637.8], [700.0, 700.01], [642.2, 2699.3]]}), encoding="utf-8"
    )
    assert clip.kept_spans(delivery) == [(1611, 17523), (19266, 61713)]
    delivery.with_suffix(".source.json").write_text('{"kept": [[1]]}', encoding="utf-8")
    with pytest.raises(ReplayError, match="A kept span is"):
        clip.kept_spans(delivery)
    delivery.with_suffix(".source.json").write_text('{"kept": 1}', encoding="utf-8")
    with pytest.raises(ReplayError, match="keeps a list of spans"):
        clip.kept_spans(delivery)


def test_ranges_split_where_a_kept_span_ends() -> None:
    spans = [(1000, 100), (5000, 50)]
    assert clip.source_segments([(10, 20), (90, 120)], spans) == [
        (1010, 10), (1090, 10), (5000, 20),
    ]  # fmt: skip
    with pytest.raises(ReplayError, match=r"runs past the delivery's 150 frames"):
        clip.source_segments([(140, 160)], spans)


def test_a_split_gives_the_rest_of_a_title_to_the_other_speaker() -> None:
    title = titles()[1]
    assert clip.split_title(title, clip.Split(120, "そう", "right"), {"fontSize": 85}) == [
        {"text": "しないとね", "startFrame": 100, "endFrame": 120, "x": -262.0, "y": 823.0,
         "graphemeFrames": [100, 102, 104, 106, 108], "speaker": "left", "alignment": "left"},
        {"text": "そうやっぱ", "startFrame": 120, "endFrame": 140, "x": -262.0, "y": 823.0,
         "graphemeFrames": [120, 122, 126, 128, 130], "speaker": "right", "alignment": "left",
         "style": {"fontSize": 85}},
    ]  # fmt: skip
    with pytest.raises(ReplayError, match="does not follow other text"):
        clip.split_title(title, clip.Split(120, "しない", "right"), None)
    with pytest.raises(ReplayError, match="does not follow other text"):
        clip.split_title(title, clip.Split(120, "ない！", "right"), None)


def test_the_ranges_take_titles_starting_in_them_on_the_clips_clock(tmp_path: Path) -> None:
    chosen = clip.chosen_titles(plan(), config(tmp_path))
    assert [(t["text"], t["speaker"], t["startFrame"], t["endFrame"], t["graphemeFrames"])
            for t in chosen] == [
        ("しないとね", "left", 0, 20, [0, 2, 4, 6, 8]),
        ("そうやっぱ", "right", 20, 40, [20, 22, 26, 28, 30]),
        ("ことを", "right", 40, 50, [40, 49, 49]),
        ("あと", "right", 70, 120, [70, 80]),
    ]  # fmt: skip
    assert chosen[1]["style"] == {**STYLE, "keyline": 2.5}
    missing = clip.load(written(tmp_path, {**config_data(tmp_path), "splits": [
        {"frame": 300, "at": "そう", "speaker": "right"}]}))  # fmt: skip
    with pytest.raises(ReplayError, match="holds the split at frame 300"):
        clip.chosen_titles(plan(), missing)
    with pytest.raises(ReplayError, match="titles is a list"):
        clip.chosen_titles({"titles": None}, config(tmp_path))


def test_a_plan_on_the_clips_clock_is_kept_and_cut_at_its_end(tmp_path: Path) -> None:
    own = clip.load(written(tmp_path, {**config_data(tmp_path), "planClock": "clip",
                                       "splits": []}))  # fmt: skip
    chosen = clip.chosen_titles({"titles": titles()}, own)
    assert [(t["text"], t["startFrame"], t["endFrame"]) for t in chosen] == [
        ("まえ", 90, 100), ("しないとねそう\nやっぱ", 100, 120),
    ]  # fmt: skip


def test_a_split_speaker_without_titles_takes_the_plans_style(tmp_path: Path) -> None:
    other = clip.load(written(tmp_path, {**config_data(tmp_path), "splits": [
        {"frame": 120, "at": "そう", "speaker": "middle"}]}))  # fmt: skip
    assert "style" not in clip.chosen_titles(plan(), other)[1]


def test_a_lone_title_takes_the_lower_slot_and_met_ones_keep_row_order() -> None:
    boxes = {"left": [81, 50, 160, 224], "right": [81, 474, 160, 224]}
    placed = clip.slotted([
        {"text": "ひとり", "startFrame": 0, "endFrame": 10, "y": 823.0, "speaker": "left"},
        {"text": "かさなり", "startFrame": 10, "endFrame": 30, "y": 823.0, "speaker": "left"},
        {"text": "みぎ", "startFrame": 20, "endFrame": 40, "y": 399.0, "speaker": "right"},
        {"text": "みぎだけ", "startFrame": 40, "endFrame": 50, "y": 399.0, "speaker": "right"},
        {"text": "わけた", "startFrame": 50, "endFrame": 60, "y": 823.0, "speaker": "right"},
    ], boxes, STYLE, [], 1870)  # fmt: skip
    assert [(t["y"], t["icon"]) for t in placed] == [
        (-773.0, [81, 1646, 160, 224]),
        (-533.0, [81, 1406, 160, 224]),
        (-773.0, [81, 1646, 160, 224]),
        (-773.0, [81, 1646, 160, 224]),
        (-773.0, [81, 1646, 160, 224]),
    ]
    with pytest.raises(ReplayError, match="has no speaker with an icon"):
        clip.slotted([{"text": "x", "startFrame": 0, "endFrame": 1, "y": 0.0}], boxes, STYLE, [],
                     1870)  # fmt: skip


def test_a_title_over_the_faces_moves_above_them_where_there_is_room() -> None:
    boxes = {"left": [81, 50, 160, 224], "right": [81, 474, 160, 224]}
    lone = [{"text": "ひとり", "startFrame": 0, "endFrame": 2, "y": 823.0, "speaker": "left"}]
    assert clip.slotted(lone, boxes, STYLE, [(1500.0, 1800.0), None], 1870)[0]["icon"] == [
        81, 1260, 160, 224]  # fmt: skip
    assert clip.slotted(lone, boxes, STYLE, [(100.0, 1800.0), None], 1870)[0]["icon"] == [
        81, 1646, 160, 224]  # fmt: skip
    assert clip.slotted(lone, boxes, STYLE, [(100.0, 1200.0), None], 1870)[0]["icon"] == [
        81, 1646, 160, 224]  # fmt: skip


def test_face_bands_cover_both_characters_large_faces() -> None:
    samples: dict[int, object] = {
        10: {"faces": [[100, 270, 200, 200], [1500, 300, 200, 240], [1, 1, 60, 60]]},
        12: {"faces": []},
    }
    assert clip.face_bands([(10, 2), (12, 1)], samples) == [(480.0, 960.0), None, None]


def test_a_rows_shape_grows_with_its_lines() -> None:
    one: dict[str, object] = {"text": "ひとつ"}
    three: dict[str, object] = {"text": "い\nろ\nは"}
    assert clip.row_shape(one, STYLE, -20.0, 224) == (0.0, 224.0)
    above, below = clip.row_shape(three, STYLE, -200.0, 224)
    assert above == 0.0
    assert below == pytest.approx(436.1677, abs=1e-4)


def test_the_clip_plan_moves_icons_onto_the_titles(tmp_path: Path) -> None:
    made = clip.clip_plan(plan(), config(tmp_path), [])
    assert made["movie"] == "2026-11-12_21-59-42_JST_rec-clip-columns-review.mp4"
    assert made["frames"] == 120
    assert made["speakers"] == [
        {"id": "left", "name": "ひだり", "colorTop": "#E2C6FF", "colorBottom": "#C48CFF",
         "laneX": -262.0,
         "icon": "2026-11-12_21-59-42_JST_rec-clip-columns-review.speaker-left.png",
         "iconSha256": "0" * 64, "faceLaneX": -250.0},
        {"id": "right", "name": "みぎ", "colorTop": "#B6EAFF", "colorBottom": "#6CD4FF",
         "laneX": -262.0,
         "icon": "2026-11-12_21-59-42_JST_rec-clip-columns-review.speaker-right.png",
         "iconSha256": "1" * 64, "faceLaneX": 250.0},
    ]  # fmt: skip
    placed = made["titles"]
    assert isinstance(placed, list)
    assert placed[-1] == {
        "text": "あと", "startFrame": 70, "endFrame": 120, "x": -262.0, "y": -773.0,
        "graphemeFrames": [70, 80], "speaker": "right",
    }  # fmt: skip
    assert made["iconSpans"] == [
        {"speaker": "left", "box": [81, 1646, 160, 224], "startFrame": 0, "endFrame": 20},
        {"speaker": "right", "box": [81, 1646, 160, 224], "startFrame": 20, "endFrame": 50},
        {"speaker": "right", "box": [81, 1646, 160, 224], "startFrame": 70, "endFrame": 120},
    ]
    with pytest.raises(ReplayError, match="has speakers"):
        clip.clip_plan({**plan(), "speakers": None}, config(tmp_path), [])
    bare = [{"id": "left", "name": "ひだり", "colorTop": "#E2C6FF", "colorBottom": "#C48CFF",
             "laneX": -262.0}]  # fmt: skip
    with pytest.raises(ReplayError, match="has no icon box"):
        clip.clip_plan({**plan(), "speakers": bare}, config(tmp_path), [])


def test_each_side_takes_its_own_large_face() -> None:
    sample = {"frame": 0, "faces": [[1500, 400, 200, 200], [900, 500, 210, 210], [1, 1, 60, 60]]}
    assert clip.side_box(sample, "left", 1300) == (900.0, 500.0, 210.0, 210.0)
    assert clip.side_box(sample, "right", 1300) == (1500.0, 400.0, 200.0, 200.0)
    assert clip.side_box({"faces": [[900, 500, 210, 210]]}, "right", 1300) is None
    with pytest.raises(ReplayError, match="holds a face list"):
        clip.side_box({"frame": 0}, "left", 1300)


def test_a_window_keeps_the_face_in_its_clear_part_through_gaps() -> None:
    boxes: list[clip.Box | None] = [
        (1500.0, 400.0, 200.0, 200.0), None, None, (1530.0, 400.0, 200.0, 200.0)
    ]  # fmt: skip
    assert clip.window_path(boxes, "right", 1920.0) == [1430, 1430, 1430, 1430]
    assert clip.window_path([(10.0, 0.0, 100.0, 100.0)], "left", 1920.0) == [0]
    assert clip.window_path([(1800.0, 0.0, 200.0, 200.0)], "right", 1920.0) == [1594]
    assert clip.window_path([None], "left", 1920.0) is None


def test_a_faceless_segment_keeps_its_neighbours_window(tmp_path: Path) -> None:
    samples: dict[int, object] = {
        10: {"frame": 10, "faces": [[900, 500, 210, 210]]},
        31: {"frame": 31, "faces": [[900, 500, 210, 210]]},
    }  # fmt: skip
    paths, boxes = clip.side_paths([(0, 2), (10, 2), (30, 2)], samples, "left", config(tmp_path))
    assert paths == [864, 864, 864, 864, 864, 864]
    assert boxes == [None, None, (900.0, 500.0, 210.0, 210.0), None, None,
                     (900.0, 500.0, 210.0, 210.0)]  # fmt: skip
    with pytest.raises(ReplayError, match="No right face in the ranges"):
        clip.side_paths([(0, 2)], samples, "right", config(tmp_path))


def test_the_face_check_counts_faces_outside_the_clear_part() -> None:
    report = clip.face_check(
        {"left": [800, 800], "right": [1400, 1400]},
        {"left": [(900.0, 0.0, 100.0, 100.0), (700.0, 0.0, 100.0, 100.0)],
         "right": [None, (1500.0, 0.0, 100.0, 100.0)]},
    )  # fmt: skip
    assert report == {"left": {"faces": 2, "inside": 1, "worstPx": 100.0},
                      "right": {"faces": 1, "inside": 1, "worstPx": 0.0}}  # fmt: skip


def test_the_sr_job_seeks_each_segment_half_a_frame_early(tmp_path: Path) -> None:
    paths = {"left": [700, 701], "right": [1400, 1402]}
    assert clip.sr_job([(0, 1), (1843, 1)], config(tmp_path), paths, Path("/repo")) == {
        "source": str(tmp_path / "source.mp4"), "segments": [[0.0, 1], [61.4167, 1]],
        "sourceSize": [1920, 1080], "column": 326, "panel": [580, 1920], "canvasWidth": 1080,
        "model": "/repo/edits/models/realesr-animevideov3/realesr-animevideov3.pth",
        "windows": {"left": [700, 701], "right": [1400, 1402]},
    }  # fmt: skip


def test_the_transcript_has_one_cue_per_title() -> None:
    assert clip.srt([
        {"text": "しないと\nね", "startFrame": 0, "endFrame": 45, "speaker": "left"},
        {"text": "そう", "startFrame": 45, "endFrame": 108030, "speaker": "right"},
    ]) == (
        "1\n00:00:00,000 --> 00:00:01,500\n[left] しないとね\n\n"
        "2\n00:00:01,500 --> 01:00:01,000\n[right] そう\n\n"
    )  # fmt: skip


def test_the_movie_is_cut_into_parts_across_segments() -> None:
    paths = {"left": list(range(7)), "right": list(range(10, 17))}
    assert clip.chunked([(100, 4), (200, 3)], paths, 3) == [
        (0, [(100, 3)], {"left": [0, 1, 2], "right": [10, 11, 12]}),
        (3, [(103, 1), (200, 2)], {"left": [3, 4, 5], "right": [13, 14, 15]}),
        (6, [(202, 1)], {"left": [6], "right": [16]}),
    ]


def test_a_part_is_encoded_without_sound(tmp_path: Path) -> None:
    command = clip.part_command(config(tmp_path), 9000, 120, Path("/p.mp4"))
    assert command == [
        "ffmpeg", "-v", "error", "-n", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "1080x1920",
        "-r", "30", "-i", "pipe:0", "-filter_complex", "[0:v]setsar=1,format=yuv420p[v]",
        "-map", "[v]", "-frames:v", "120", "-c:v", "libx264", "-profile:v", "high",
        "-crf", "16", "-preset", "medium", "/p.mp4",
    ]  # fmt: skip


def test_a_part_lays_its_cards_fitted_over_their_frames(tmp_path: Path) -> None:
    card = {"image": "/c.png", "first": 0, "until": 60, "top": 170, "width": 1040, "fade": 12}
    later = {"image": "/d.png", "first": 300, "until": 360, "top": 0, "width": 1080, "fade": 15}
    loaded = clip.load(written(tmp_path, {**config_data(tmp_path), "cards": [card, later]}))
    command = clip.part_command(loaded, 0, 120, Path("/p.mp4"))
    assert command[14:22] == ["-loop", "1", "-framerate", "30", "-t", "3.000", "-i", "/c.png"]
    assert command[command.index("-filter_complex") + 1] == (
        "[1:v]scale=1040:1750:force_original_aspect_ratio=decrease:flags=lanczos,format=rgba,"
        "fade=t=out:start_frame=48:nb_frames=12:alpha=1[c1];"
        "[0:v][c1]overlay=x=(W-w)/2:y=170:enable='between(n,0,59)':eof_action=pass[o1];"
        "[o1]setsar=1,format=yuv420p[v]"
    )
    second = clip.part_command(loaded, 240, 120, Path("/q.mp4"))  # the later card, its own part
    assert second[14:22] == ["-loop", "1", "-framerate", "30", "-t", "5.000", "-i", "/d.png"]
    assert second[second.index("-filter_complex") + 1] == (
        "[1:v]scale=1080:1920:force_original_aspect_ratio=decrease:flags=lanczos,format=rgba,"
        "fade=t=out:start_frame=45:nb_frames=15:alpha=1[c1];"
        "[0:v][c1]overlay=x=(W-w)/2:y=0:enable='between(n,60,119)':eof_action=pass[o1];"
        "[o1]setsar=1,format=yuv420p[v]"
    )
    assert "-loop" not in clip.part_command(loaded, 600, 120, Path("/r.mp4"))  # no card here


def test_the_parts_are_joined_with_the_ranges_sound(tmp_path: Path) -> None:
    command = clip.mux_command(config(tmp_path), Path("/parts.txt"), Path("/o.mp4"))
    assert command[:14] == [
        "ffmpeg", "-v", "error", "-n", "-f", "concat", "-safe", "0", "-i", "/parts.txt",
        "-i", str(tmp_path / "delivered.wav"), "-filter_complex",
        "[1:a]atrim=3.333333:5.000000,asetpts=PTS-STARTPTS[a0];"
        "[1:a]atrim=6.000000:8.333333,asetpts=PTS-STARTPTS[a1];"
        "[a0][a1]concat=n=2:v=0:a=1,afade=t=in:d=0.03,afade=t=out:st=3.970:d=0.03[s]",
    ]  # fmt: skip
    own = clip.load(written(tmp_path, {**config_data(tmp_path), "soundClock": "clip"}))
    assert clip.sound_graph(own) == (
        "[1:a]atrim=0:4.000000,afade=t=in:d=0.03,afade=t=out:st=3.970:d=0.03[s]"
    )


class Upscaler:
    def __init__(self, returncode: int) -> None:
        self.stdout = "FRAMES"
        self.returncode = returncode

    def __enter__(self) -> "Upscaler":
        return self

    def __exit__(self, *_: object) -> None:
        return None


def test_encode_pipes_the_upscaler_into_the_encoder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    upscalers: list[tuple[list[str], dict[str, str]]] = []
    encoders: list[tuple[str, str, bool]] = []
    codes = {"upscaler": 0, "encoder": 0}

    def popen(command: list[str], *, stdout: int, env: dict[str, str], stdin: int) -> Upscaler:
        upscalers.append((command, env))
        return Upscaler(codes["upscaler"])

    def run(command: list[str], *, stdin: str, check: bool) -> subprocess.CompletedProcess[bytes]:
        encoders.append((command[-1], stdin, check))
        return subprocess.CompletedProcess(command, codes["encoder"])

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", run)
    clip.encode(config(tmp_path), Path("/w/job.json"), Path("/o.mp4"), first=0, frames=5)
    command, environment = upscalers[0]
    assert command == [str(tmp_path.resolve() / "edits/.venv-face-sr/bin/python"), "-B", "-m",
                       "replay.face_columns_sr", "/w/job.json"]  # fmt: skip
    assert environment["PYTHONPATH"] == str(tmp_path.resolve() / "src")
    assert encoders == [("/o.mp4", "FRAMES", False)]
    codes["upscaler"] = 1
    with pytest.raises(ReplayError, match=r"Upscaling \(1\) or encoding \(0\) failed"):
        clip.encode(config(tmp_path), Path("/w/job.json"), Path("/o.mp4"), first=0, frames=5)


def kept(loaded: clip.Config) -> None:
    loaded.delivery.parent.mkdir(parents=True, exist_ok=True)
    loaded.delivery.with_suffix(".source.json").write_text(
        json.dumps({"kept": [[10.0, 20.0]]}), encoding="utf-8"
    )


def test_faces_are_sampled_in_each_segment_and_at_its_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = config(tmp_path)
    kept(loaded)
    with pytest.raises(ReplayError, match="Find the faces first"):
        clip.face_lookup(loaded)
    loaded.faces.write_text("{}", encoding="utf-8")
    with pytest.raises(ReplayError, match="a list of samples"):
        clip.face_lookup(loaded)
    asked: list[list[float]] = []

    def detect(source: Path, native: str, times: list[float], work: Path) -> list[object]:
        asked.append(times)
        assert (source, native, work) == (tmp_path / "source.mp4", "NATIVE", tmp_path)
        return [{"t": at, "faces": []} for at in times]

    monkeypatch.setattr(clip, "detect", detect)
    assert clip.find_faces(loaded, "NATIVE") == loaded.faces
    assert asked[0][:3] == [13.35, 13.55, 13.75]
    assert sorted(clip.face_lookup(loaded))[:3] == [400, 406, 412]
    assert len(asked[0]) == 23


def test_detect_asks_the_native_tool_in_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = iter([
        [{"faces": [{"x": 1.04, "y": 2, "width": 3, "height": 4}]}] * 8,
        [{"faces": []}],
    ])  # fmt: skip

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, json.dumps(next(answers)))

    monkeypatch.setattr(subprocess, "run", run)
    found = clip.detect(tmp_path / "s.mp4", "NATIVE", [k / 10 for k in range(9)], tmp_path)
    assert found[0] == {"t": 0.0, "faces": [[1.0, 2.0, 3.0, 4.0]]}
    assert found[8] == {"t": 0.8, "faces": []}
    assert not (tmp_path / "faces-request.json").exists()
    monkeypatch.setattr(subprocess, "run", lambda command, **_: subprocess.CompletedProcess(
        command, 0, "[]"))  # fmt: skip
    with pytest.raises(ReplayError, match="different number of frames"):
        clip.detect(tmp_path / "s.mp4", "NATIVE", [0.0], tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda command, **_: subprocess.CompletedProcess(
        command, 0, "[{}]"))  # fmt: skip
    with pytest.raises(ReplayError, match="no face list"):
        clip.detect(tmp_path / "s.mp4", "NATIVE", [0.0], tmp_path)


def prepared(tmp_path: Path) -> clip.Config:
    loaded = config(tmp_path)
    kept(loaded)
    faces = [[1000, 500, 200, 200], [1500, 400, 200, 200]]
    loaded.faces.write_text(
        json.dumps([{"frame": frame, "faces": faces} for frame in range(400, 700, 6)]),
        encoding="utf-8",
    )
    loaded.plan.write_text(json.dumps(plan()), encoding="utf-8")
    loaded.delivery.with_suffix(".srt.speakers.json").write_text('{"speakers": {}}\n',
                                                                 encoding="utf-8")  # fmt: skip
    for side in ("left", "right"):
        loaded.delivery.with_name(f"rec.speaker-{side}.png").write_bytes(side.encode())
    return loaded


def test_picture_makes_parts_joins_them_and_reuses_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = prepared(tmp_path)
    monkeypatch.delenv(remote.ENV, raising=False)
    monkeypatch.setattr(clip, "CHUNK_FRAMES", 100)
    ran: list[tuple[str, int, int]] = []
    jobs: dict[str, str] = {}
    joined: list[str] = []

    def encode(loaded: clip.Config, job: Path, output: Path, *, first: int, frames: int) -> None:
        ran.append((output.name, first, frames))
        jobs[job.name] = job.read_text(encoding="utf-8")
        output.write_bytes(b"part")

    def run(command: list[str], *, check: bool, stdin: int) -> None:
        joined.append(Path(command[9]).read_text(encoding="utf-8"))
        Path(command[-1]).write_bytes(b"movie")

    monkeypatch.setattr(clip, "encode", encode)
    monkeypatch.setattr(subprocess, "run", run)
    movie = clip.picture(loaded, replace=False)
    folder = movie.with_name(f"parts-{movie.stem}")
    assert movie.read_bytes() == b"movie"
    assert ran == [("partial-part-0000.mp4", 0, 100), ("partial-part-0001.mp4", 100, 20)]
    assert joined == [f"file '{folder}/part-0000.mp4'\nfile '{folder}/part-0001.mp4'\n"]
    assert not folder.exists()
    check = json.loads((tmp_path / "face-columns.face-check.json").read_text(encoding="utf-8"))
    assert check["left"] == {"faces": 20, "inside": 20, "worstPx": 0.0}
    with pytest.raises(ReplayError, match="pass --replace"):
        clip.picture(loaded, replace=False)
    folder.mkdir()
    (folder / "part-0000.mp4").write_bytes(b"part")
    (folder / "part-0000.sr-job.json").write_text(jobs["part-0000.sr-job.json"], encoding="utf-8")
    ran.clear()
    assert clip.picture(loaded, replace=True) == movie
    assert ran == [("partial-part-0001.mp4", 100, 20)]


def test_the_card_must_show_inside_the_first_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    card = {"image": "/c.png", "first": 100, "until": 600, "top": 170, "width": 1040, "fade": 12}
    loaded = prepared(tmp_path)
    shown = clip.load(written(tmp_path, {**config_data(tmp_path), "cards": [card]}))
    assert loaded.cards == ()
    with pytest.raises(ReplayError, match="inside the clip"):  # past the movie's end
        clip.picture(shown, replace=False)


def test_the_plan_is_written_beside_the_movie_with_its_icons(tmp_path: Path) -> None:
    loaded = prepared(tmp_path)
    path = clip.write_plan(loaded)
    stem = loaded.movie.with_suffix("")
    assert path == stem.with_suffix(".captions.json")
    assert json.loads(path.read_text(encoding="utf-8"))["frames"] == 120
    assert loaded.movie.with_name(f"{stem.name}.speaker-right.png").read_bytes() == b"right"
    assert (
        stem.with_suffix(".srt")
        .read_text(encoding="utf-8")
        .startswith("1\n00:00:00,000 --> 00:00:00,667\n[left] しないとね\n\n")
    )
    assert (
        stem.with_suffix(".srt.speakers.json").read_text(encoding="utf-8") == '{"speakers": {}}\n'
    )
    # The ranges play back to back from the delivery's kept span, so the viewer can open the
    # original at the movie's time and switch between the two.
    assert json.loads(stem.with_suffix(".source.json").read_text(encoding="utf-8")) == {
        "version": 1, "movie": str(loaded.source.resolve()),
        "kept": [[13.333333, 15.0], [16.0, 18.333333]]}  # fmt: skip
    faces = json.loads(stem.with_suffix(".faces.json").read_text(encoding="utf-8"))
    assert faces["source"] == {"model": "Apple Vision VNDetectFaceRectanglesRequest",
                               "modelSha256": "", "file": "faces.json",
                               "sha256": sha256(loaded.faces)}  # fmt: skip
    assert [sample["frame"] for sample in faces["samples"]][:3] == [0, 6, 12]
    # The left face's window is at source x 959, the right column starts at canvas x 500.
    assert faces["samples"][0] == {"frame": 0, "boxes": [
        {"x": 72.89, "y": 888.89, "w": 355.56, "h": 355.56, "score": 1.0},
        {"x": 652.89, "y": 711.11, "w": 355.56, "h": 355.56, "score": 1.0}]}  # fmt: skip
    edits = loaded.movie.with_name(f"{stem.name}.caption-edits.json")
    assert json.loads(edits.read_text(encoding="utf-8"))["typeOn"] is False
    edits.write_text('{"kept": true}', encoding="utf-8")
    clip.write_plan(loaded)
    assert edits.read_text(encoding="utf-8") == '{"kept": true}'
    with pytest.raises(ReplayError, match="a list of records"):
        clip.record_list(None)


def test_main_finds_faces_and_makes_the_picture_and_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = written(tmp_path, config_data(tmp_path))
    calls: list[str] = []

    def find_faces(loaded: clip.Config, native: str) -> Path:
        calls.append(native)
        return path

    def picture(loaded: clip.Config, *, replace: bool) -> Path:
        calls.append(f"picture {replace}")
        return path

    def write_plan(loaded: clip.Config) -> Path:
        calls.append("plan")
        return path

    monkeypatch.setattr(clip, "find_faces", find_faces)
    monkeypatch.setattr(clip, "picture", picture)
    monkeypatch.setattr(clip, "write_plan", write_plan)

    def help_remotely(loaded: clip.Config) -> int:
        calls.append("remote")
        return 3

    monkeypatch.setattr(clip, "help_remotely", help_remotely)
    assert clip.main(["faces", str(path), "NATIVE"]) == 0
    assert clip.main(["picture", str(path), "--replace"]) == 0
    assert clip.main(["plan", str(path)]) == 0
    assert clip.main(["remote", str(path)]) == 0
    assert calls == ["NATIVE", "picture True", "plan", "remote"]


def parts_in(tmp_path: Path) -> list[clip.Part]:
    folder = tmp_path / "parts"
    folder.mkdir()
    return [clip.Part(0, 0, 100, "job0\n", folder / "part-0000.mp4"),
            clip.Part(1, 100, 100, "job1\n", folder / "part-0001.mp4"),
            clip.Part(2, 200, 100, "job2\n", folder / "part-0002.mp4"),
            clip.Part(3, 300, 20, "job3\n", folder / "part-0003.mp4")]  # fmt: skip


def test_a_part_is_made_when_its_movie_has_the_same_job(tmp_path: Path) -> None:
    part = parts_in(tmp_path)[1]
    assert part.made is False
    part.part.write_bytes(b"part")
    part.job.write_text("other\n", encoding="utf-8")
    assert part.made is False
    part.job.write_text("job1\n", encoding="utf-8")
    assert part.made is True
    assert (part.partial.name, part.claim.name) == ("partial-part-0001.mp4", "part-0001.remote")


def test_the_host_takes_parts_from_the_back_after_the_local_front(tmp_path: Path) -> None:
    parts = parts_in(tmp_path)
    found = clip.next_remote(parts)
    assert found is not None
    assert found.index == 3
    parts[3].claim.touch()
    found = clip.next_remote(parts)
    assert found is not None
    assert found.index == 2
    parts[2].partial.touch()
    assert clip.next_remote(parts) is None


def test_a_remote_part_lands_unless_this_machine_made_it_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = config(tmp_path)
    part = parts_in(tmp_path)[3]
    asked: list[tuple[str, int, str]] = []

    def make(host: str, *, name: str, job: Path, sender: list[str], encoder: list[str],
             frames: int, size: tuple[int, int], download: Path) -> None:  # fmt: skip
        asked.append((name, frames, sender[-1]))
        assert part.claim.exists()
        download.write_bytes(b"remote")

    monkeypatch.setattr(remote, "make", make)
    part.claim.touch()
    clip.make_remote(loaded, part, "my-win")
    assert asked == [("part-0003", 20, "--send-windows")]
    assert part.part.read_bytes() == b"remote"
    assert part.made is True
    assert not part.claim.exists()
    part.part.write_bytes(b"here")
    part.claim.touch()
    clip.make_remote(loaded, part, "my-win")
    assert part.part.read_bytes() == b"here"
    assert not part.part.with_name("remote-part-0003.mp4").exists()


def test_a_refused_remote_part_is_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    part = parts_in(tmp_path)[3]

    def refused(host: str, *, download: Path, **details: object) -> None:
        download.write_bytes(b"short")
        raise ReplayError("differs")

    monkeypatch.setattr(remote, "make", refused)
    part.claim.touch()
    with pytest.raises(ReplayError, match="differs"):
        clip.make_remote(config(tmp_path), part, "my-win")
    assert sorted(path.name for path in part.part.parent.iterdir()) == ["part-0003.sr-job.json"]


def test_a_claim_is_written_with_the_part_it_takes(tmp_path: Path) -> None:
    parts = parts_in(tmp_path)
    lock = threading.Lock()
    taken = clip.claimed(parts, lock)
    assert taken is not None
    assert (taken.index, taken.claim.exists()) == (3, True)
    parts[2].partial.touch()
    assert clip.claimed(parts, lock) is None


def test_two_streams_make_every_remote_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts = parts_in(tmp_path)
    made: list[int] = []

    def make(given: clip.Config, part: clip.Part, host: str) -> None:
        made.append(part.index)
        part.part.write_bytes(b"remote")
        part.job.write_text(part.wanted, encoding="utf-8")
        part.claim.unlink()

    monkeypatch.setattr(subprocess, "run", lambda command, **options: None)
    monkeypatch.setattr(remote, "push", lambda host, checkout, tensors: None)
    monkeypatch.setattr(clip, "make_remote", make)
    clip.remote_parts(config(tmp_path), parts, "my-win")
    assert sorted(made) == [1, 2, 3]


def test_each_part_holds_a_gpu_lease_here_and_on_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leases: Path
) -> None:
    loaded = config(tmp_path)
    parts = parts_in(tmp_path)

    def encode(loaded: clip.Config, job: Path, output: Path, *, first: int, frames: int) -> None:
        assert len(list(leases.glob("slot-*.lock"))) == 1
        output.write_bytes(b"part")

    def make(given: clip.Config, part: clip.Part, host: str) -> None:
        part.part.write_bytes(b"remote")
        part.job.write_text(part.wanted, encoding="utf-8")
        part.claim.unlink()

    monkeypatch.setattr(clip, "encode", encode)
    monkeypatch.setattr(subprocess, "run", lambda command, **options: None)
    monkeypatch.setattr(remote, "push", lambda host, checkout, tensors: None)
    monkeypatch.setattr(clip, "make_remote", make)
    clip.make_here(loaded, parts[0])
    clip.remote_parts(loaded, parts, "my-win")
    here = [json.loads(line) for line in (leases / "holders.jsonl").read_text().splitlines()]
    host = (tmp_path / "work" / "remote-my-win" / "holders.jsonl").read_text().splitlines()
    assert [(row["event"], row["recording"], row["step"]) for row in here] == [
        ("acquire", tmp_path.name, "face-columns part-0000.mp4"),
        ("release", tmp_path.name, "face-columns part-0000.mp4"),
    ]
    assert [json.loads(line)["event"] for line in host] == ["acquire", "release"] * 4
    assert [part.made for part in parts] == [True, True, True, True]


def test_the_host_stops_waiting_for_its_lease_when_nothing_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts = parts_in(tmp_path)
    parts[3].partial.touch()  # this machine is on the last part
    monkeypatch.setattr(subprocess, "run", lambda command, **options: None)
    monkeypatch.setattr(remote, "push", lambda host, checkout, tensors: None)
    with gpu_lease.lease(remote.leases("my-win"), "cleanup", step="cleanup chunk-0001"):
        clip.remote_parts(config(tmp_path), parts, "my-win")
    assert [part.made for part in parts] == [False, False, False, False]
    assert not parts[3].claim.exists()


def test_the_host_stops_at_its_first_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    loaded = config(tmp_path)
    parts = parts_in(tmp_path)
    ran: list[list[str]] = []
    pushed: list[bool] = []

    def run(command: list[str], **options: object) -> None:
        ran.append(command[-3:])
        Path(command[-1]).write_bytes(b"tensors")

    def failing(given: clip.Config, part: clip.Part, host: str) -> None:
        part.part.write_bytes(b"remote")
        part.job.write_text(part.wanted, encoding="utf-8")
        if part.index == 2:
            raise ReplayError("host gone")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(remote, "push", lambda host, checkout, tensors: pushed.append(
        tensors.exists()))  # fmt: skip
    monkeypatch.setattr(clip, "make_remote", failing)
    monkeypatch.setattr(remote, "STREAMS", 1)
    clip.remote_parts(loaded, parts, "my-win")
    assert pushed == [True]
    assert ran[0][1:] == ["--tensors", str(parts[0].part.with_name("tensors.npz"))]
    assert [part.made for part in parts] == [False, False, True, True]
    assert not parts[0].part.with_name("tensors.npz").exists()
    assert capsys.readouterr().err == "remote: a stream stopped, its part is made here: host gone\n"

    def unreachable(host: str, checkout: Path, tensors: Path) -> None:
        raise OSError("no route")

    monkeypatch.setattr(remote, "push", unreachable)
    clip.remote_parts(loaded, parts, "my-win")
    assert capsys.readouterr().err == "remote: stopped, the rest is made here: no route\n"


def test_the_helper_starts_only_for_a_ready_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    loaded = config(tmp_path)
    parts = parts_in(tmp_path)
    monkeypatch.delenv(remote.ENV, raising=False)
    assert clip.helper(loaded, parts) is None
    monkeypatch.setenv(remote.ENV, "my-win")
    assert clip.helper(loaded, parts[:1]) is None
    monkeypatch.setattr(remote, "ready", lambda host: False)
    assert clip.helper(loaded, parts) is None
    assert "my-win does not answer" in capsys.readouterr().err
    started: list[str] = []
    monkeypatch.setattr(remote, "ready", lambda host: True)
    monkeypatch.setattr(clip, "remote_parts", lambda given, found, host: started.append(host))
    thread = clip.helper(loaded, parts)
    assert isinstance(thread, threading.Thread)
    thread.join()
    assert started == ["my-win"]


def test_picture_leaves_claimed_parts_to_the_host_and_makes_its_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = prepared(tmp_path)
    monkeypatch.setattr(clip, "CHUNK_FRAMES", 50)
    made: list[str] = []

    def encode(loaded: clip.Config, job: Path, output: Path, *, first: int, frames: int) -> None:
        made.append(output.name)
        output.write_bytes(b"part")

    def host(given: clip.Config, parts: list[clip.Part]) -> threading.Thread:
        parts[2].claim.touch()  # the host fails its part 1 after this machine passed it

        def fail() -> None:
            parts[1].claim.touch()
            parts[2].claim.unlink()

        thread = threading.Thread(target=fail)
        thread.start()
        return thread

    monkeypatch.setattr(clip, "encode", encode)
    monkeypatch.setattr(clip, "helper", host)
    monkeypatch.setattr(subprocess, "run", lambda command, **options: Path(command[-1]).write_bytes(
        b"movie"))  # fmt: skip
    clip.picture(loaded, replace=False)
    assert sorted(made) == ["partial-part-0000.mp4", "partial-part-0001.mp4",
                            "partial-part-0002.mp4"]  # fmt: skip


def test_help_remotely_needs_a_ready_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    loaded = prepared(tmp_path)
    monkeypatch.delenv(remote.ENV, raising=False)
    with pytest.raises(ReplayError, match="Set REPLAY_REMOTE_SSH"):
        clip.help_remotely(loaded)
    monkeypatch.setenv(remote.ENV, "my-win")
    monkeypatch.setattr(remote, "ready", lambda host: True)
    hosts: list[str] = []
    monkeypatch.setattr(clip, "remote_parts", lambda given, parts, host: hosts.append(host))
    assert clip.help_remotely(loaded) == 0
    assert hosts == ["my-win"]


def test_a_short_movie_still_comes_in_parts_to_share() -> None:
    assert clip.part_size(214041) == 9000
    assert clip.part_size(7054) == 1764
    assert clip.part_size(330) == 900


def test_a_card_is_the_frames_wide_colourless_sheet() -> None:
    frame = np.full((180, 320, 3), 40, np.uint8)
    frame[10:170, 20:150] = 250  # a card on the left
    frame[10:60, 160:168] = 250  # a short white edge: not a card
    assert clip.sheet_box(frame) == (20, 10, 150, 170)
    assert clip.sheet_box(np.full((180, 320, 3), 40, np.uint8)) is None


def test_a_card_spans_the_samples_that_show_it() -> None:
    box = (20, 10, 150, 170)
    assert clip.card_spans([box, box, None, box], 600) == [(0, 30), (45, 60)]
    assert clip.card_spans([box, box, box], 40) == [(0, 40)]  # still up at the clip's end
    assert clip.card_spans([None, box], 600) == [(15, 30)]
    assert clip.card_spans([], 600) == []


def test_the_cards_it_fits_are_printed_for_the_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = clip.load(written(tmp_path, config_data(tmp_path)))
    box = (20, 10, 150, 170)
    monkeypatch.setattr(clip, "card_boxes", lambda config: [box, box, None, box])
    monkeypatch.setattr(clip, "full_box", lambda config, frame: box)
    monkeypatch.setattr(
        clip, "card_image", lambda config, frame, box: config.path.with_name(f"c{frame}.png")
    )
    assert json.loads(clip.fit_cards(loaded)) == [
        {"image": str(tmp_path / "c0.png"), "first": 0, "until": 30, "top": 0,
         "width": 1080, "fade": 15},
        {"image": str(tmp_path / "c45.png"), "first": 45, "until": 60, "top": 0,
         "width": 1080, "fade": 15},
    ]  # fmt: skip
    monkeypatch.setattr(clip, "card_boxes", lambda config: [None])
    with pytest.raises(ReplayError, match="shows no card"):
        clip.fit_cards(loaded)


def test_the_srt_leaves_out_a_caption_deleted_in_the_viewer() -> None:
    """The subtitles beside the clip say what it draws: a title the viewer deleted is not in
    them, and the ones it kept are (user, 2026-11-24)."""
    plan: dict[str, object] = {
        "speakers": [{"id": "left", "laneX": -262.0}],
        "titles": [
            {"text": "けす", "startFrame": 90, "endFrame": 100, "speaker": "left", "x": -262.0,
             "y": 823.0},
            {"text": "のこす", "startFrame": 100, "endFrame": 130, "speaker": "left",
             "x": -262.0, "y": 823.0},
        ],
    }  # fmt: skip
    edits: dict[str, object] = {
        "titles": [{"startFrame": 90, "speaker": "left", "text": "けす", "removed": True}]
    }
    written = clip.subtitles(plan, edits)
    assert "けす" not in written
    assert "のこす" in written
    assert "00:00:03,333 --> 00:00:04,333" in written
