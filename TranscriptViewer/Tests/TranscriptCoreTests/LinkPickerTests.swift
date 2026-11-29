import Foundation
import SwiftUI
import Testing

@testable import TranscriptCore
@testable import TranscriptViewer

/// The "他の動画のグループをリンク…" picker: its window has to be big enough to use, and every saved
/// group of the chosen movie has to be reachable and linkable, however many there are
/// (user, 2026-11-23).
@MainActor
struct LinkPickerTests {
    struct Fixture {
        let root: URL
        let open: URL
        let target: URL

        init() throws {
            root = try transcriptTestWorkRoot().appending(path: "link-picker-\(UUID().uuidString)")
            try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
            open = root.appending(path: "a-review.mp4")
            target = root.appending(path: "b-review.mp4")
            for url in [open, target] { try Data().write(to: url) }
        }

        /// The target movie with `count` saved groups, each holding one range.
        @MainActor
        func saveGroups(_ count: Int) throws {
            let writer = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
            writer.open(target)
            writer.ranges = [ExportRange(start: 1, end: 2)]
            for _ in 1..<count {
                writer.addGroup()
                writer.ranges = [ExportRange(start: 3, end: 4)]
            }
            writer.saveGroups()
        }

        func remove() throws { try FileManager.default.removeItem(at: root) }
    }

    private func picker(_ fixture: Fixture) -> ExportPanel {
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(fixture.open)
        let session = PlaybackSession(export: model)
        session.videos = [
            VideoTranscript(
                title: "a", movieURL: fixture.open,
                transcriptURL: URL(fileURLWithPath: "/dev/null"), cues: []),
            VideoTranscript(
                title: "b", movieURL: fixture.target,
                transcriptURL: URL(fileURLWithPath: "/dev/null"), cues: [],
                broadcastStartJST: "2026-11-21 11:16:14 JST"),
        ]
        return ExportPanel(session: session)
    }

    @Test func everySavedGroupOfTheChosenMovieCanBeLinked() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.saveGroups(3)
        let panel = picker(fixture)
        #expect(panel.linkCandidates.map(\.movieURL) == [fixture.target])
        let groups = LoopClipFiles.savedGroups(of: fixture.target)
        #expect(groups.count == 3)
        for group in groups {
            panel.model.addLink(LinkedGroup(movie: fixture.target, group: group.name))
        }
        #expect(panel.model.items.compactMap(\.link).map(\.group) == groups.map(\.name))
    }

    @Test func theSearchNarrowsTheMoviesWithoutLosingTheirGroups() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.saveGroups(2)
        let videos = [
            VideoTranscript(
                title: "a", movieURL: fixture.open,
                transcriptURL: URL(fileURLWithPath: "/dev/null"), cues: []),
            VideoTranscript(
                title: "b", movieURL: fixture.target,
                transcriptURL: URL(fileURLWithPath: "/dev/null"), cues: []),
        ]
        #expect(
            ExportPanel.linkCandidates(in: videos, openMovie: fixture.open, search: "")
                .map(\.movieURL) == [fixture.target])
        #expect(
            ExportPanel.linkCandidates(in: videos, openMovie: fixture.open, search: " b ")
                .map(\.movieURL) == [fixture.target])
        #expect(
            ExportPanel.linkCandidates(in: videos, openMovie: fixture.open, search: "zzz").isEmpty)
        // The open movie is never offered as a link to itself, whatever is typed.
        #expect(
            ExportPanel.linkCandidates(in: videos, openMovie: fixture.open, search: "a").isEmpty)
        #expect(LoopClipFiles.savedGroups(of: fixture.target).count == 2)
    }

    /// The search matches what the sidebar shows of a video — its recording, its broadcast time,
    /// its channel — not only its title, and the open recording's own videos come first
    /// (user, 2026-11-25: filtering other videos' groups by title alone was unusable).
    @Test func theSearchFindsAVideoByItsRecordingItsTimeAndItsChannel() {
        let root = URL(fileURLWithPath: "/library")
        let open = root.appending(
            path: "2026-10-20_21-59-25_JST_replay-7698733815817341702-review.mp4")
        let sibling = root.appending(
            path: "2026-10-19_20-00-00_JST_replay-7698733815817341702-review.mp4")
        let other = root.appending(
            path: "2026-10-22_00-00-20_JST_youtube-FeR-drWHf4c-review.mp4")
        let videos = [
            VideoTranscript(
                title: "replay-7698733815817341702", movieURL: open, transcriptURL: open, cues: [],
                broadcastStartJST: "2026-10-20 21:59:25 JST"),
            VideoTranscript(
                title: "replay-7698733815817341702", movieURL: sibling, transcriptURL: sibling,
                cues: [], broadcastStartJST: "2026-10-19 20:00:00 JST"),
            VideoTranscript(
                title: "youtube-FeR-drWHf4c", movieURL: other, transcriptURL: other, cues: [],
                broadcastStartJST: "2026-10-22 00:00:20 JST"),
        ]
        let channel: (VideoTranscript) -> String? = { $0.movieURL == other ? "みらいチャンネル" : nil }
        func found(_ search: String) -> [URL] {
            ExportPanel.linkCandidates(
                in: videos, openMovie: open, search: search, channel: channel
            ).map(\.movieURL)
        }
        #expect(found("7698733815817341702") == [sibling])
        #expect(found("2026-10-22") == [other])
        #expect(found("2026101920") == [sibling])
        #expect(found("みらい") == [other])
        #expect(found("zzz").isEmpty)
        // The recording's own video is offered first, so a group's sibling is one click away.
        #expect(
            ExportPanel.siblingsFirst(
                found("").compactMap { url in videos.first { $0.movieURL == url } }, openMovie: open
            )
            .map(\.movieURL) == [sibling, other])
    }

    /// The kind filter separates the deliveries from the unedited originals, and この録画のみ keeps
    /// the open recording alone, so a group's siblings can be listed without the rest of the
    /// library (user, 2026-11-25).
    @Test func theKindAndTheRecordingNarrowTheList() {
        let root = URL(fileURLWithPath: "/library")
        let open = root.appending(
            path: "2026-10-20_21-59-25_JST_replay-7698733815817341702-review.mp4")
        let sibling = root.appending(
            path: "2026-10-19_20-00-00_JST_replay-7698733815817341702-review.mp4")
        let other = root.appending(
            path: "2026-10-22_00-00-20_JST_youtube-FeR-drWHf4c-review.mp4")
        let original = root.appending(
            path: "2026-10-23_10-00-00_JST_replay-7698733815817341702.mp4")
        let videos = [
            VideoTranscript(title: "a", movieURL: open, transcriptURL: open, cues: []),
            VideoTranscript(title: "b", movieURL: sibling, transcriptURL: sibling, cues: []),
            VideoTranscript(title: "c", movieURL: other, transcriptURL: other, cues: []),
            VideoTranscript(
                title: "d", movieURL: original, transcriptURL: original, cues: [],
                isOriginalOnly: true),
        ]
        #expect(
            ExportPanel.linkCandidates(in: videos, openMovie: open, search: "", kind: .delivery)
                .map(\.movieURL) == [sibling, other])
        #expect(
            ExportPanel.linkCandidates(in: videos, openMovie: open, search: "", kind: .original)
                .map(\.movieURL) == [original])
        #expect(
            ExportPanel.linkCandidates(
                in: videos, openMovie: open, search: "", sameRecordingOnly: true
            ).map(\.movieURL) == [sibling])
    }

    /// The window's own size: it used to size itself to its content, so a movie with several
    /// groups pushed rows past its edge and they could not be clicked.
    @Test func thePickerFitsBothListsWithoutPushingRowsOutside() {
        #expect(ExportPanel.linkPickerWidth >= 420)
        #expect(ExportPanel.linkPickerHeight >= 420)
        #expect(ExportPanel.linkPickerMovieListHeight >= 120)
        #expect(ExportPanel.linkPickerGroupListHeight >= 140)
        // Headers, the search field and the padding still fit beside both lists.
        let chrome =
            ExportPanel.linkPickerHeight - ExportPanel.linkPickerMovieListHeight
            - ExportPanel.linkPickerGroupListHeight
        #expect(chrome >= 150)
    }
}
