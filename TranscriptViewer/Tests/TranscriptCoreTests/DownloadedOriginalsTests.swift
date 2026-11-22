import Foundation
import Testing

@testable import TranscriptCore
@testable import TranscriptViewer

/// A fetched video is in the list before any pipeline publishes a delivery for it.
@MainActor
struct DownloadedOriginalsTests {
    static func makeRoot(_ name: String) throws -> URL {
        let root = try transcriptTestWorkRoot().appending(
            path: "\(name)-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        return root
    }

    @Test func downloadedOriginalsAreListedPlayableOnlyAndNothingElseIsRead() throws {
        let downloads = try Self.makeRoot("downloads")
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: downloads) } }
        let post = downloads.appending(
            path: "2026-11-16_09-12-00_JST_replay-7000000000000000001.mp4")
        let other = downloads.appending(
            path: "2026-11-15_08-00-00_JST_replay-7000000000000000002.mov")
        for file in [post, other] {
            try Data("movie".utf8).write(to: file)
        }
        // Neither a partial download nor a folder that only looks like one is listed.
        try Data("part".utf8).write(to: downloads.appending(path: "post.part"))
        try FileManager.default.createDirectory(
            at: downloads.appending(path: "2026-11-14_07-00-00_JST_replay-7000000000000000003.mp4"),
            withIntermediateDirectories: true)
        try FileManager.default.createDirectory(
            at: downloads.appending(path: "nested"), withIntermediateDirectories: true)
        try Data("movie".utf8).write(
            to: downloads.appending(
                path: "nested/2026-11-13_06-00-00_JST_replay-7000000000000000004.mp4"))

        let listed = TranscriptCatalog.downloadedOriginals(in: downloads)
        #expect(
            listed.map { TranscriptCatalog.originalReplayRecording($0.movieURL) } == [
                "replay-7000000000000000001", "replay-7000000000000000002",
            ])
        #expect(listed.allSatisfy { $0.isOriginalOnly })
        #expect(listed.first?.broadcastStartJST == "2026-11-16 09:12:00 JST")
        #expect(listed.first?.movieURL == post)
        #expect(
            TranscriptCatalog.downloadedOriginals(in: downloads.appending(path: "absent")).isEmpty)
    }

    @Test func theNewestBroadcastIsWhatTheListOpensOn() async throws {
        let checkout = try Self.makeRoot("checkout")
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: checkout) } }
        let library = checkout.appending(path: "edits", directoryHint: .isDirectory)
        let downloads = checkout.appending(path: "downloads", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: library, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: downloads, withIntermediateDirectories: true)
        for stamp in ["2026-11-13_18-30-58", "2026-11-16_09-12-00"] {
            try Data("movie".utf8).write(
                to: downloads.appending(path: "\(stamp)_JST_replay-7707586074763250484.mp4"))
        }
        // The older one is added last: the list must still open on the newest broadcast.
        let newest = downloads.appending(
            path: "2026-11-16_09-12-00_JST_replay-7707586074763250484.mp4")

        let session = PlaybackSession(
            videoBGM: VideoBGMModel(
                library: BGMLibraryModel(root: nil, volume: 1, defaultID: nil), settings: [:]),
            launchArguments: [], positionDefaults: nil)
        session.load(root: library)
        try await Self.waitUntil { !session.videos.isEmpty }
        #expect(session.selectedVideoID == newest)
        #expect(
            PlaybackSession.newest(in: session.videos)?.broadcastStartJST
                == "2026-11-16 09:12:00 JST")
    }

    @Test func aDownloadedVideoIsInTheListAndItsDeliveryReplacesIt() async throws {
        let checkout = try Self.makeRoot("checkout")
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: checkout) } }
        let library = checkout.appending(path: "edits", directoryHint: .isDirectory)
        let downloads = checkout.appending(path: "downloads", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: library, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: downloads, withIntermediateDirectories: true)
        let movie = downloads.appending(
            path: "2026-11-16_09-12-00_JST_replay-7000000000000000001.mp4")
        try Data("movie".utf8).write(to: movie)

        let session = PlaybackSession(
            videoBGM: VideoBGMModel(
                library: BGMLibraryModel(root: nil, volume: 1, defaultID: nil), settings: [:]),
            launchArguments: [], positionDefaults: nil)
        session.load(root: library)
        #expect(session.downloadedOriginalsRoot != nil)
        #expect(
            session.downloadedOriginalsRoot?.standardizedFileURL.path
                == downloads.standardizedFileURL.path)
        try await Self.waitUntil { !session.videos.isEmpty }
        #expect(
            session.videos.map { TranscriptCatalog.originalReplayRecording($0.movieURL) }
                == ["replay-7000000000000000001"])
        #expect(session.videos.first?.isOriginalOnly == true)

        // Once the library holds that recording, its own entry is the only one listed.
        let inLibrary = library.appending(
            path: "2026-11-16_09-12-00_JST_replay-7000000000000000001.mp4")
        try Data("movie".utf8).write(to: inLibrary)
        session.refreshLibrary()
        try await Self.waitUntil { session.videos.first?.movieURL == inLibrary }
        #expect(session.videos.count == 1)
        #expect(session.videos.first?.movieURL == inLibrary)
    }

    static func waitUntil(_ done: () -> Bool) async throws {
        for _ in 0..<1000 where !done() { try await Task.sleep(for: .milliseconds(10)) }
    }
}
