import Foundation
import Testing

@testable import TranscriptViewer

/// A section can play without the speaker's own audio: the movie's sound goes off under the
/// playhead while its bed and placed effects stay (user, 2026-12-03).
@MainActor
struct SpeakerMuteTests {
    /// A scratch folder inside the repository's ignored work area, holding a stand-in movie.
    struct Fixture {
        let root: URL
        let movie: URL

        init() throws {
            root = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
                .appending(path: "edits/work/tv-state/speaker-mute-\(UUID().uuidString)")
            try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
            movie = root.appending(path: "a-review.mp4")
            try Data().write(to: movie)
        }

        func remove() throws { try FileManager.default.removeItem(at: root) }
    }

    /// The job must write the group's own intervals: the panel keeps the mute on the group's
    /// items, and writing from the movie's ranges instead dropped it, so a delivered section
    /// played the speaker as before (user, 2026-12-03).
    @Test func theJobWritesTheGroupsOwnIntervals() {
        let plain = [ExportRange(start: 0, end: 1)]
        let muted = ExportRange(start: 0, end: 1, speakerMuted: true)
        let movie = URL(fileURLWithPath: "/a.mp4")
        let piece = ExportJoin.Piece(
            movie: movie, ranges: [muted], transition: nil, fadeSeconds: 0.5)
        #expect(
            ExportModel.jobRanges(plain, pieces: [piece], movie: movie).map(\.speakerMuted) == [true])
        // A group with no items writes the movie's ranges, as before.
        #expect(ExportModel.jobRanges(plain, pieces: [], movie: movie).map(\.speakerMuted) == [false])
    }

    /// A linked group's seconds belong to its own movie: handing them to the open movie made the
    /// write refuse the range as outside it, which is how group 2's export failed (2026-12-04).
    @Test func aLinkedGroupsSecondsStayWithItsOwnMovie() {
        let movie = URL(fileURLWithPath: "/open.mp4")
        let other = URL(fileURLWithPath: "/other.mp4")
        let own = [ExportRange(start: 4, end: 6)]
        let pieces = [
            ExportJoin.Piece(
                movie: movie, ranges: own, transition: nil, fadeSeconds: 0.5),
            ExportJoin.Piece(
                movie: other, ranges: [ExportRange(start: 15166, end: 15170)], transition: nil,
                fadeSeconds: 0.5),
        ]
        #expect(ExportModel.jobRanges([], pieces: pieces, movie: movie).map(\.start) == [4])
    }

    /// The panel's per-section state is what both the viewer and the export read: a section with
    /// its bed paused and its speaker off (Section 7) plays that way, and the next section
    /// (Section 8) plays its bed and its voice again (user, 2026-12-03).
    @Test func thePanelStateDrivesPlaybackAndExport() {
        let censored = ExportRange(
            start: 1317.266, end: 1318.527, bgmMuted: true, speakerMuted: true)
        let normal = ExportRange(start: 1319.074, end: 1320.472)
        let group = ExportGroup(name: "1", ranges: [censored, normal])
        #expect(group.bgmFactor(at: 1317.5) == 0)
        #expect(group.speakerMuted(at: 1317.5))
        #expect(group.bgmFactor(at: 1319.8) > 0.5)
        #expect(!group.speakerMuted(at: 1319.8))
        #expect(ExportModel.bgmSegments(group).map(\.muted) == [true, false])
    }

    @Test func theSpeakerIsOffOnlyInsideTheMarkedSection() {
        let ranges = [
            ExportRange(start: 0, end: 6, speakerMuted: true),
            ExportRange(start: 6, end: 12),
        ]
        #expect(ExportGroup.speakerMuted(ranges: ranges, at: 0))
        #expect(ExportGroup.speakerMuted(ranges: ranges, at: 5.99))
        // The next section's first frame brings the speaker back.
        #expect(!ExportGroup.speakerMuted(ranges: ranges, at: 6))
        #expect(!ExportGroup.speakerMuted(ranges: ranges, at: 20))
        #expect(!ExportGroup.speakerMuted(ranges: [], at: 1))
        let group = ExportGroup(name: "1", ranges: ranges)
        #expect(group.speakerMuted(at: 2))
        #expect(!group.speakerMuted(at: 8))
    }

    /// A sidecar written before speaker mutes existed has no such key, and every group saved in
    /// it still has to load: decoding once demanded the key and no movie's groups opened
    /// (user, 2026-12-03).
    @Test func anOlderSidecarStillLoadsItsGroups() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let old = """
            {"version": 11, "groups": [{"name": "1", "ranges": [{"start": 0, "end": 6},
            {"start": 6, "end": 12}], "items": [{"start": 0, "end": 6},
            {"start": 6, "end": 12}]}]}
            """
        try Data(old.utf8).write(to: LoopClipFiles.groupsURL(of: fixture.movie))
        let groups = LoopClipFiles.savedGroups(of: fixture.movie)
        #expect(groups.count == 1)
        #expect(groups.first?.ranges.count == 2)
        #expect(groups.first?.ranges.allSatisfy { !$0.speakerMuted } == true)
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(fixture.movie)
        #expect(model.ranges.count == 2)
    }

    @Test func theSpeakerMuteSurvivesReopeningTheMovie() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 0, end: 6), ExportRange(start: 6, end: 12)]
        model.setSpeakerMuted(true, for: model.ranges[0])
        #expect(model.ranges[0].speakerMuted)
        #expect(!model.ranges[1].speakerMuted)
        model.saveGroups()

        // The saved group's own ranges carry it too: the export's pieces are built from them, and
        // a mark kept only on the items left the written movie unmuted (user, 2026-12-03).
        let saved = LoopClipFiles.savedGroups(of: fixture.movie)
        #expect(saved.first?.ranges.first?.speakerMuted == true)
        #expect(saved.first?.ranges.last?.speakerMuted == false)
        #expect(saved.first?.items.first?.range?.speakerMuted == true)

        let reopened = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        reopened.open(fixture.movie)
        #expect(reopened.ranges.count == 2)
        #expect(reopened.ranges[0].speakerMuted)
        #expect(!reopened.ranges[1].speakerMuted)
        // Cleared again, the section is written without the mark rather than with it off.
        reopened.setSpeakerMuted(false, for: reopened.ranges[0])
        let cleared = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        cleared.open(fixture.movie)
        #expect(!cleared.ranges[0].speakerMuted)
    }

    /// The ranges sidecar records the same mark; reading it back kept only start and end, so the
    /// mark vanished whenever the sidecar was the source (user, 2026-12-03).
    @Test func theRangesSidecarKeepsTheMark() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let saved = """
            {"ranges": [{"start": 0, "end": 6, "speakerMuted": true}, {"start": 6, "end": 12}]}
            """
        try Data(saved.utf8).write(to: LoopClipFiles.rangesURL(of: fixture.movie))
        let ranges = LoopClipFiles.savedRanges(of: fixture.movie)
        #expect(ranges.count == 2)
        #expect(ranges[0].speakerMuted)
        #expect(!ranges[1].speakerMuted)
    }
}
