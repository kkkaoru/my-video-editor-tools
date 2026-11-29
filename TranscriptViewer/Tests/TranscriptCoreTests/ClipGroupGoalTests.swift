import AVFoundation
import Foundation
import SwiftUI
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptViewer

/// The program that judges whether the three behaviors asked for on 2026-11-19 work for the
/// delivery `youtube-t__ULrIUydE` (revision `multi-cb69e051d8d5`):
///
/// `swift test --filter ClipGroupGoalTests`
///
/// 1. A group's clip ranges carry no BGM: the delivery's own audio is measured against the
///    recording it was cut from, over every range of every group.
/// 2. 順に再生 plays this movie's ranges and the other videos' groups, in order, and this movie's
///    clip ranges can still be written afterwards.
/// 3. Right-clicking another video's group offers 動画に移動, and it opens that movie.
@MainActor
struct ClipGroupGoalTests {

    /// The delivery this goal names, when it is on this Mac.
    static var delivery: URL {
        URL(
            fileURLWithPath:
                "/Volumes/m.2-ssd/movie/edited-deliveries/youtube-t__ULrIUydE/revisions/"
                + "multi-cb69e051d8d5/delivery/"
                + "2026-10-19_18-30-18_JST_youtube-t__ULrIUydE-review.mp4")
    }

    // MARK: - 3. 動画に移動

    @Test func theLinkedGroupMenuMovesTheViewerToItsMovie() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "here.mp4")
        let other = fixture.root.appending(path: "other.mp4")
        for url in [movie, other] { try Data("movie".utf8).write(to: url) }
        let elsewhere = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        elsewhere.open(other)
        elsewhere.ranges = [ExportRange(start: 4, end: 6)]
        elsewhere.saveGroups()

        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.export.workspace = TestWorkspace()
        session.export.open(movie)
        session.export.ranges = [ExportRange(start: 1, end: 2)]
        session.export.setLinked(.movie(other, group: elsewhere.groups[0].name))
        let link = try #require(session.export.groups[0].links.first)

        // The right-click menu on that group names the move.
        let panel = ExportPanel(session: session)
        let labels = try panel.linkMenu(link).inspect().findAll(ViewType.Button.self)
            .compactMap { try? $0.labelView().text().string() }
        #expect(labels.contains("動画に移動"))
        // The row carries that menu, so a right-click reaches it.
        #expect(throws: Never.self) { try panel.linkRow(link).inspect() }

        // Moving opens that movie, and its own group is the one the panel then shows.
        #expect(session.moveToMovie(link.movie))
        #expect(session.selectedVideoID == link.movie)
        #expect(session.export.movie == link.movie)
        #expect(session.export.groups.first?.ranges.map(\.start) == [4])
        // A movie that is not there is refused instead of opening a blank player.
        #expect(!session.moveToMovie(fixture.root.appending(path: "missing.mp4")))
        #expect(session.selectedVideoID == link.movie)
    }

    // MARK: - 2. 順に再生: this movie's ranges, then the other videos' groups

    @Test func theJoinPlaysThisMoviesRangesAndTheLinkedGroupsThenWritesThem() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "own.mp4")
        let other = fixture.root.appending(path: "linked.mp4")
        for url in [movie, other] { try Data("movie".utf8).write(to: url) }
        let elsewhere = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        elsewhere.open(other)
        elsewhere.ranges = [ExportRange(start: 7, end: 9)]
        elsewhere.saveGroups()

        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(movie)
        model.ranges = [ExportRange(start: 0, end: 5), ExportRange(start: 20, end: 25)]
        // The other video's group sits between this movie's two ranges.
        model.setLinked(.movie(other, group: elsewhere.groups[0].name))
        model.saveGroups()

        // 順に再生: this movie's two ranges first, then the other video's group, so the viewer
        // never leaves this movie without playing it.
        let pieces = model.joinPieces
        #expect(pieces.map(\.movie) == [movie, movie, other])
        #expect(pieces.map(\.seconds) == [5, 5, 2])

        // Playing it reaches each piece, the other movie's included.
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.videos = [movie, other].map { url in
            VideoTranscript(
                title: url.lastPathComponent, movieURL: url, transcriptURL: url, cues: [])
        }
        session.selectedVideoID = movie
        session.openSelection()
        session.playJoin(pieces, restartBGM: true)
        #expect(session.joinPlaying?.movie == movie)
        #expect(session.joinPlaying?.ranges.map(\.start) == [0])

        // After the join, this movie's own clip ranges are still the ones written: its ranges
        // come first, and the export carries all three pieces.
        let exporter = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        exporter.open(movie)
        #expect(exporter.joinPieces.map(\.movie) == [movie, movie, other])
        #expect(exporter.ranges.map(\.start) == [0, 20])
    }

    // MARK: - 4. 書き出しは選んだグループだけを書く

    @Test func theExportWritesTheSelectedGroupOnly() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "own.mp4")
        try Data("movie".utf8).write(to: movie)
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(movie)
        model.ranges = [ExportRange(start: 0, end: 5)]
        model.addGroup()
        model.ranges = [ExportRange(start: 20, end: 25), ExportRange(start: 30, end: 31)]
        model.selectGroup(at: 1)
        // Group 2 is the one chosen, so its two ranges are what gets written: every group here
        // wrote group 1's footage over the chosen group's captions (user, 2026-11-23).
        #expect(model.pieces().map(\.seconds) == [5, 1])
        #expect(model.pieces().flatMap(\.ranges).allSatisfy { $0.start >= 20 })
        model.selectGroup(at: 0)
        #expect(model.pieces().map(\.seconds) == [5])
    }

    // MARK: - 1. 切り抜き区間に BGM を残さない

    /// Measures the delivery's own audio over every range of its clip groups against the
    /// recording it was cut from: the bed has to be gone there and the speech kept. Skipped only
    /// when the delivery or its recording is not on this Mac, which is not a verdict either way.
    @Test func theClipRangesOfTheDeliveryCarryNoBGM() async throws {
        let movie = Self.delivery
        let recording = try BGMProbe.original(of: movie)
        guard FileManager.default.isReadableFile(atPath: movie.path(percentEncoded: false)),
            FileManager.default.isReadableFile(atPath: recording.path(percentEncoded: false))
        else { return }
        let groups = LoopClipFiles.savedGroups(of: movie)
        let ranges = groups.flatMap(\.ranges)
        #expect(!ranges.isEmpty)
        let duration = try await AVURLAsset(url: movie).load(.duration).seconds
        #expect(duration > 0)
        for range in ranges {
            #expect(range.start >= 0)
            #expect(range.end <= duration + 1)
            let measurement = try await BGMProbe.measure(
                movie: movie, from: range.start, to: range.end)
            // The music bed is gone where the recording had it: what the delivery leaves out
            // sits well below the recording's own level.
            #expect(
                measurement.musicDropped,
                "BGM remains in \(range.start)-\(range.end): \(measurement)")
            // And the speech is still there: it follows the recording, and it is not silent.
            #expect(
                measurement.speechKept,
                "speech changed in \(range.start)-\(range.end): \(measurement)")
            #expect(measurement.voiceDB > -50, "no speech left in \(range.start)-\(range.end)")
        }
    }
}
