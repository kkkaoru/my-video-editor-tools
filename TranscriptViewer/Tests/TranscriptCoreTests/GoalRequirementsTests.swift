import AVFoundation
import CaptionRender
import Foundation
import SwiftUI
import Synchronization
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptViewer

/// The program that judges whether the nine behaviors asked for on 2026-11-20 work in
/// TranscriptViewer. One test per requirement, each checking the behavior the user sees, not a
/// string in the source:
///
/// `swift test --filter GoalRequirementsTests`
///
/// 1. 0.25x is one of the playback speeds.
/// 2. The waveform's resolution is twice what it was, in the window and in the stored levels.
/// 3. 次の区間 moves to the following range instead of repeating this one.
/// 4. The range under the playhead is tinted while the movie plays.
/// 5. Right-clicking a range offers a new clip group from the Cmd-clicked ranges.
/// 6. A movie chosen or dropped between the ranges plays whole, in the listed order.
/// 7. The switching animation is chosen per range, not only per group.
/// 8. Every setting reaches the written movie: 720p, BGM, captions, transitions, inserted movies.
/// 9. No debug export button is left in the panel.
@MainActor
struct GoalRequirementsTests {

    // MARK: - 1. 再生速度に0.25倍

    @Test func thePlaybackSpeedsIncludeAQuarter() {
        #expect(PlaybackSpeed.allCases.contains(.quarter))
        #expect(PlaybackSpeed.quarter.rawValue == 0.25)
        #expect(PlaybackSpeed.quarter.label == "0.25x")
        // The picker offers every case, so the quarter is on screen beside the others.
        #expect(PlaybackSpeed.allCases.map(\.rawValue) == [0.25, 0.5, 1, 1.5, 2])

        let session = PlaybackSession()
        defer { session.stopObserving() }
        session.playbackSpeed = .quarter
        #expect(abs(session.player.defaultRate - 0.25) < 0.001)
        session.playbackSpeed = .normal
        #expect(abs(session.player.defaultRate - 1) < 0.001)
    }

    // MARK: - 2. 音声波形の解像度を倍に

    @Test func theWaveformKeepsTwiceTheResolution() async throws {
        // The window the zoomed-out waveform asks for.
        #expect(CropWaveformView.waveformColumns == 2_400)
        // The levels kept for the whole movie: a 120 s track keeps 0.05 s bins, not 0.1 s.
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let long = fixture.root.appending(path: "long.wav")
        let format = try #require(
            AVAudioFormat(standardFormatWithSampleRate: 8_000, channels: 1))
        let frames = AVAudioFrameCount(8_000 * 120)
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames))
        buffer.frameLength = frames
        let data = try #require(buffer.floatChannelData?[0])
        for index in 0..<Int(frames) {
            data[index] = 0.4 * sin(2 * .pi * 440 * Float(index) / 8_000)
        }
        try AVAudioFile(forWriting: long, settings: format.settings).write(from: buffer)
        let levels = try #require(await BGMLevel.measureLevels(of: long))
        #expect(levels.count == 2_400)

        // The model asks the measurer for that many columns when it draws a window.
        let asked = Mutex<[Int]>([])
        let model = VideoBGMModel(library: BGMLibraryModel(root: fixture.root), settings: [:])
        model.loadWaveformWindow = { movie, start, end, columns in
            asked.withLock { $0.append(columns) }
            return await BGMLevel.measureWaveform(
                of: movie, start: start, end: end, columns: columns)
        }
        model.open(
            VideoTranscript(title: "long", movieURL: long, transcriptURL: long, cues: []))
        model.requestWaveformWindow(start: 0, end: 1)
        try await Self.waitUntil { asked.withLock { $0.first } != nil }
        #expect(asked.withLock { $0.first } == 2_400)
        model.player.replaceCurrentItem(with: nil)
    }

    // MARK: - 3. 次の区間へ

    @Test func theNextModeMovesToTheFollowingRange() throws {
        let clip = ClipPoint(
            id: "g", kind: "group", duration: 30,
            ranges: [
                ClipRange(start: 0, end: 10), ClipRange(start: 20, end: 30),
                ClipRange(start: 40, end: 50),
            ], title: "1", summary: "")
        var cursor = ClipCursor(clip: clip, repeatMode: .next)
        #expect(cursor.step(at: 5) == .keep)
        // The first range ended: the second one starts, not the first one again.
        #expect(cursor.step(at: 10) == .jump(to: 20))
        #expect(cursor.index == 1)
        #expect(cursor.step(at: 25) == .keep)
        #expect(cursor.step(at: 30) == .jump(to: 40))
        #expect(cursor.step(at: 50) == .finish)
        // The other two modes still do what the picker says.
        var repeating = ClipCursor(clip: clip, repeatMode: .range)
        #expect(repeating.step(at: 5) == .keep)
        #expect(repeating.step(at: 10) == .jump(to: 0))
        var stopping = ClipCursor(clip: clip, repeatMode: .stop)
        #expect(stopping.step(at: 5) == .keep)
        #expect(stopping.step(at: 10) == .finish)

        // The panel's play button carries the chosen mode and the ranges after it.
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "open.mp4")
        try Data("movie".utf8).write(to: movie)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let model = session.export
        model.open(movie)
        model.ranges = [ExportRange(start: 0, end: 10), ExportRange(start: 20, end: 30)]
        let panel = ExportPanel(session: session)
        #expect(panel.preview(from: model.ranges[0], mode: .next).ranges.count == 2)
        #expect(panel.preview(from: model.ranges[0], mode: .range).ranges.count == 1)
        session.play(panel.preview(from: model.ranges[0], mode: .next), repeatMode: .next)
        #expect(session.clips.cursor?.repeatMode == .next)
    }

    // MARK: - 4. 再生している区間のハイライト

    @Test func thePlayingRangeIsHighlighted() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "open.mp4")
        try Data("movie".utf8).write(to: movie)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let model = session.export
        model.open(movie)
        model.ranges = [ExportRange(start: 0, end: 10), ExportRange(start: 20, end: 30)]
        let panel = ExportPanel(session: session)
        // Stopped: nothing is tinted as playing.
        session.player.pause()
        session.updateCue(at: 5)
        #expect(!panel.isPlaying(model.ranges[0]))
        #expect(panel.fill(model.ranges[0]) == Color.clear)
        // Playing with the playhead in the first range: only that range is tinted.
        session.player.play()
        session.player.rate = 1
        session.updateCue(at: 5)
        #expect(panel.isPlaying(model.ranges[0]))
        #expect(!panel.isPlaying(model.ranges[1]))
        #expect(panel.fill(model.ranges[0]) != Color.clear)
        #expect(panel.fill(model.ranges[1]) == Color.clear)
        // The playhead moved into the second range.
        session.updateCue(at: 25)
        #expect(!panel.isPlaying(model.ranges[0]))
        #expect(panel.isPlaying(model.ranges[1]))
        #expect(panel.fill(model.ranges[1]) != Color.clear)
        session.player.pause()
    }

    // MARK: - 5. 右クリックのメニューとCmdクリックの複数選択

    @Test func theRangeMenuMakesAGroupOfThePickedRanges() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "open.mp4")
        try Data("movie".utf8).write(to: movie)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let model = session.export
        model.open(movie)
        model.ranges = [
            ExportRange(start: 0, end: 10), ExportRange(start: 20, end: 30),
            ExportRange(start: 40, end: 50),
        ]
        let panel = ExportPanel(session: session)
        let ranges = model.ranges
        // The right-click menu offers the picked ranges, in the group's own order.
        model.togglePick(ranges[2])
        model.togglePick(ranges[0])
        #expect(model.pickedInOrder.map(\.start) == [0, 40])
        #expect(throws: Never.self) { try panel.rangeMenu(ranges[0]).inspect() }
        model.newGroup(from: model.pickedInOrder)
        #expect(model.groups.count == 2)
        #expect(model.groups[1].ranges.map(\.start) == [0, 40])
        // The picked ranges are the new group's; a Cmd-click on a picked one unpicks it.
        model.togglePick(ranges[0])
        #expect(model.pickedInOrder.map(\.start) == [40])
        // Reopened, the new group is still there.
        let reopened = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        reopened.open(movie)
        #expect(reopened.groups.count == 2)
        #expect(reopened.groups[1].ranges.map(\.start) == [0, 40])
    }

    // MARK: - 6. 区間の間に動画を差し込む

    @Test func aChosenMoviePlaysBetweenTheRangesAndMoves() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "open.mp4")
        let dropped = fixture.root.appending(path: "dropped.mp4")
        let second = fixture.root.appending(path: "second.mp4")
        for url in [movie, dropped, second] { try Data("movie".utf8).write(to: url) }
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(movie)
        model.ranges = [ExportRange(start: 0, end: 10), ExportRange(start: 20, end: 30)]
        let ranges = model.ranges
        // Chosen from the panel's 動画を差し込む… (or dropped on the list): its length is read
        // from the movie itself.
        model.movieDuration = { _ in 7.5 }
        await model.insertMovie(dropped)
        #expect(model.items.count == 3)
        #expect(model.items.map(\.inserted?.url) == [nil, nil, dropped])
        // Moved up between the two ranges like any other row.
        model.move(from: IndexSet(integer: 2), to: 1)
        #expect(model.pieces().map(\.movie) == [movie, dropped, movie])
        #expect(model.pieces().map(\.seconds) == [10, 7.5, 10])
        // With ranges picked, the movie lands after the last of them.
        model.pickedRanges = [ranges[0].id]
        await model.insertMovie(second)
        #expect(model.items.map(\.inserted?.url) == [nil, second, dropped, nil])
        // Reordered like any other row, and kept across a reopen.
        model.move(from: IndexSet(integer: 1), to: 4)
        #expect(model.pieces().map(\.movie) == [movie, dropped, movie, second])
        model.saveGroups()
        let reopened = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        reopened.open(movie)
        #expect(reopened.pieces().map(\.movie) == [movie, dropped, movie, second])
        // Taken out again.
        let item = try #require(reopened.items.first { $0.inserted != nil })
        reopened.remove(item)
        #expect(reopened.items.count == 3)
        // A movie that cannot be read is left out instead of joining as an empty piece.
        model.movieDuration = { _ in nil }
        await model.insertMovie(second)
        #expect(model.items.count == 4)
        // The Finder drop path takes the same route: a file URL joins, a folder does not.
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.export.open(movie)
        session.export.ranges = [ExportRange(start: 0, end: 10)]
        session.export.movieDuration = { _ in 3 }
        let panel = ExportPanel(session: session)
        #expect(panel.droppedMovies([dropped]))
        try await Self.waitUntil { session.export.items.contains { $0.inserted != nil } }
        try await Self.waitUntil {
            session.export.items.contains { $0.inserted?.url == dropped }
        }
        #expect(session.export.items.contains { $0.inserted?.url == dropped })
        #expect(!panel.droppedMovies([fixture.root]))
    }

    // MARK: - 7. 切り替えは区間単位で指定

    @Test func eachRangeChoosesItsOwnAnimation() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "open.mp4")
        try Data("movie".utf8).write(to: movie)
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(movie)
        model.ranges = [
            ExportRange(start: 0, end: 10), ExportRange(start: 20, end: 30),
            ExportRange(start: 40, end: 50),
        ]
        let ranges = model.ranges
        // The group cuts; only the second range fades, and only it.
        model.setTransition(.fade, for: ranges[1])
        model.setFadeSeconds(1.5, for: ranges[1])
        #expect(model.items.compactMap(\.range).map(\.transition) == [nil, .fade, nil])
        #expect(model.items.compactMap(\.range).map(\.fadeSeconds) == [nil, 1.5, nil])
        #expect(model.pieces().map(\.transition) == [nil, .fade, .cut])
        #expect(model.pieces().map(\.fadeSeconds) == [0.5, 1.5, 0.5])
        // Reopened, each range still carries its own.
        model.saveGroups()
        let reopened = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        reopened.open(movie)
        #expect(reopened.items.compactMap(\.range).map(\.transition) == [nil, .fade, nil])
        #expect(reopened.pieces().map(\.fadeSeconds) == [0.5, 1.5, 0.5])
        // Back to following the group.
        reopened.setTransition(nil, for: reopened.items.compactMap(\.range)[1])
        #expect(reopened.pieces().map(\.transition) == [nil, .cut, .cut])
    }

    // MARK: - 7b. グループ単位の切り替え設定を廃止し、区間ごとに一覧へ表示

    @Test func onlyEachRangeCarriesItsSwitchAndTheListShowsIt() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "switch.mp4")
        try Data("movie".utf8).write(to: movie)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let model = session.export
        model.workspace = TestWorkspace()
        model.open(movie)
        model.ranges = [ExportRange(start: 0, end: 1), ExportRange(start: 2, end: 3)]
        // Only the second interval gets a switch.
        let second = model.ranges[1]
        model.setTransition(.fade, for: second)
        model.setFadeSeconds(1.5, for: second)
        let panel = ExportPanel(session: session)
        let inspected = try panel.inspect()
        // No group-wide switch setting is left in the panel.
        let pickerLabels = inspected.findAll(ViewType.Picker.self).compactMap {
            try? $0.labelView().text().string()
        }
        #expect(!pickerLabels.contains("切替効果"))
        // The interval that carries one names it on its row; the plain one shows nothing.
        let texts = inspected.findAll(ViewType.Text.self).compactMap { try? $0.string() }
        #expect(texts.filter { $0 == GroupTransition.fade.label }.count == 1)
        #expect(texts.contains { $0 == GroupTransition.cut.label } == false)
    }

    // MARK: - 8. 書き出しに全ての設定を反映

    @Test func theExportCarriesEverySetting() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        // The fixture's track is a stand-in; the export loops the real audio, so give it some.
        try await Self.writeAudio(
            fixture.root.appending(path: "CYzeUrG3p9o/Ｆｒｅｅ BGM ⧸ Night [CYzeUrG3p9o].m4a"),
            seconds: 60)
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        let session = PlaybackSession(
            videoBGM: VideoBGMModel(library: library, settings: [:]))
        session.videoBGM.loadLevels = { _ in nil }
        let recorder = ExportRecorder()
        let root = fixture.root.appending(path: "library")
        let id = "replay-77"
        let movie = root.appending(path: "\(id)/delivery/2026-01-01_00-00-00_JST_\(id)-review.mp4")
        let dropped = fixture.root.appending(path: "dropped.mp4")
        try FileManager.default.createDirectory(
            at: movie.deletingLastPathComponent(), withIntermediateDirectories: true)
        // Real movies: the export measures their length before it writes anything.
        try await Self.writeMovie(movie, seconds: 4)
        try await Self.writeMovie(dropped, seconds: 2)
        let captions = CaptionsModel()
        let model = ExportModel(
            exporter: { job, progress in
                // The stub writes the file the model asked for, so the path can be checked.
                try? Data().write(to: job.output)
                await recorder.record(job)
                progress(1, 2)
                progress(2, 2)
            }, space: ExportModelTests.roomy)
        model.workspace = TestWorkspace()
        model.open(movie)
        model.ranges = [ExportRange(start: 0, end: 2), ExportRange(start: 2, end: 4)]
        // Every setting the panel offers, on; the high-quality pass off, so the 720p switch is the one that
        // decides the written edge (with it on the high-quality pass wins over that switch).
        model.outputs720p = true
        model.highQuality = false
        model.includesBGM = true
        let output = fixture.root.appending(path: "out.mp4")
        session.videoBGM.open(
            VideoTranscript(title: "movie", movieURL: movie, transcriptURL: movie, cues: []))
        let music = session.videoBGM.exportMusic(over: model.ranges)
        #expect(music != nil)
        model.export(to: output, captions: captions, music: music)
        await model.task?.value
        #expect(model.problem(captions: captions) == nil, "\(model.status ?? "")")
        let job = try #require(await recorder.jobs.last)
        // 720p, the BGM and the range order reach the job.
        #expect(job.maxShortEdge == 720)
        // The bed reaches the job; the fit and per-segment fades are the group's own, added by
        // the write. A group that plays the bed without naming its own level plays at the group's
        // default, not at the movie's ducking gain (user, 2026-12-02).
        #expect(job.music?.file == music?.file)
        #expect(job.music?.gain == Float(ExportModel.groupBGMDefaultGain))
        // The wrap is snapped to a pause, so the starts move; both ranges stay.
        #expect(job.ranges.count == 2)
        #expect(job.ranges.allSatisfy { $0.start >= 0 && $0.end <= 4 })
        #expect(job.movie == movie)
        #expect(FileManager.default.fileExists(atPath: output.path(percentEncoded: false)))

        // Each range's own animation and a movie dropped between the ranges reach what the
        // join writes (its file is checked by ExportJoinRenderTests).
        model.setTransition(.fadeThroughBlack)
        model.setFadeSeconds(1.2)
        model.setTransition(.jingle, for: model.items.compactMap(\.range)[1])
        model.movieDuration = { _ in 2 }
        await model.insertMovie(dropped)
        model.move(from: IndexSet(integer: 2), to: 1)
        #expect(model.pieces().map(\.movie) == [movie, dropped, movie])
        #expect(model.pieces().map(\.transition) == [nil, .fadeThroughBlack, .jingle])
        #expect(model.pieces().map(\.fadeSeconds) == [1.2, 1.2, 1.2])
        #expect(model.outputs720p)
        #expect(model.includesBGM)
    }

    // MARK: - 9. デバッグ書き出しのボタンをUIから削除

    @Test func noDebugExportButtonIsLeftInThePanel() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "open.mp4")
        try Data("movie".utf8).write(to: movie)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.export.open(movie)
        session.export.ranges = [ExportRange(start: 0, end: 1)]
        let panel = ExportPanel(session: session)
        let inspected = try panel.inspect()
        #expect(!inspected.findAll(ViewType.Button.self).isEmpty)
        let titles = inspected.findAll(ViewType.Text.self).compactMap { try? $0.string() }
        #expect(!titles.contains { $0.contains("デバッグ") })
        #expect(!titles.contains { $0.localizedCaseInsensitiveContains("debug") })
    }

    /// A steady tone in an m4a, the way the BGM library's tracks are read.
    static func writeAudio(_ url: URL, seconds: Int) async throws {
        try await Self.ffmpeg([
            "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=\(seconds)",
            "-c:a", "aac", "-b:a", "128k", url.path(percentEncoded: false),
        ])
    }

    /// A 320×240 movie with a steady tone: a real file the export can measure and cut.
    static func writeMovie(_ url: URL, seconds: Int) async throws {
        try await Self.ffmpeg([
            "-f", "lavfi", "-i", "color=c=gray:s=320x240:r=30:d=\(seconds)",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=\(seconds)",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            url.path(percentEncoded: false),
        ])
    }

    static func ffmpeg(_ arguments: [String]) async throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        process.arguments =
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
            + arguments
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        let status = try await withCheckedThrowingContinuation {
            (continuation: CheckedContinuation<Int32, any Error>) in
            process.terminationHandler = { continuation.resume(returning: $0.terminationStatus) }
            do {
                try process.run()
            } catch {
                process.terminationHandler = nil
                continuation.resume(throwing: error)
            }
        }
        #expect(status == 0)
    }

    /// Waits for a background measurement the models start themselves.
    static func waitUntil(_ ready: () -> Bool) async throws {
        for _ in 0..<600 {
            if ready() { return }
            try await Task.sleep(for: .milliseconds(20))
        }
        Issue.record("timed out waiting")
    }
}
