import Foundation
import Testing

@testable import TranscriptCore

struct VideoOrderTests {
    private static func video(_ path: String, broadcast: String?) -> VideoTranscript {
        VideoTranscript(
            title: path, movieURL: URL(fileURLWithPath: path),
            transcriptURL: URL(fileURLWithPath: "\(path).srt"), cues: [],
            broadcastStartJST: broadcast)
    }

    private static let videos = [
        video("/v/b.mp4", broadcast: "2026-11-01_10-00-00"),
        video("/v/c.mp4", broadcast: nil),
        video("/v/a.mp4", broadcast: "2026-11-01_10-00-00"),
        video("/v/d.mp4", broadcast: "2026-11-08_21-59-42"),
    ]

    @Test func broadcastNewestFirstListsUndatedLastAndEqualDatesByPath() {
        let sorted = VideoOrder.sorted(Self.videos, by: .broadcast, newestFirst: true, created: [:])
        #expect(sorted.map(\.title) == ["/v/d.mp4", "/v/a.mp4", "/v/b.mp4", "/v/c.mp4"])
    }

    @Test func broadcastOldestFirstStillListsUndatedLast() {
        let sorted = VideoOrder.sorted(
            Self.videos, by: .broadcast, newestFirst: false, created: [:])
        #expect(sorted.map(\.title) == ["/v/a.mp4", "/v/b.mp4", "/v/d.mp4", "/v/c.mp4"])
    }

    @Test func fileCreationOrdersByTheReadDatesBothWays() {
        let created = [
            URL(fileURLWithPath: "/v/a.mp4"): Date(timeIntervalSince1970: 1_793_000_000),
            URL(fileURLWithPath: "/v/b.mp4"): Date(timeIntervalSince1970: 1_792_000_000),
            URL(fileURLWithPath: "/v/d.mp4"): Date(timeIntervalSince1970: 1_792_000_000),
        ]
        let newest = VideoOrder.sorted(
            Self.videos, by: .fileCreation, newestFirst: true, created: created)
        let oldest = VideoOrder.sorted(
            Self.videos, by: .fileCreation, newestFirst: false, created: created)
        #expect(newest.map(\.title) == ["/v/a.mp4", "/v/b.mp4", "/v/d.mp4", "/v/c.mp4"])
        #expect(oldest.map(\.title) == ["/v/b.mp4", "/v/d.mp4", "/v/a.mp4", "/v/c.mp4"])
    }

    @Test func creationDatesComeFromTheMovieFilesAndSkipMissingOnes() throws {
        let root = try transcriptTestWorkRoot().appending(path: "video-order-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        let movie = root.appending(path: "movie.mp4")
        try Data().write(to: movie)
        try FileManager.default.setAttributes(
            [.creationDate: Date(timeIntervalSince1970: 1_792_500_000)], ofItemAtPath: movie.path)
        let missing = root.appending(path: "offloaded.mp4")
        let dates = VideoOrder.creationDates(of: [
            VideoTranscript(
                title: "kept", movieURL: movie, transcriptURL: root.appending(path: "movie.srt"),
                cues: []),
            VideoTranscript(
                title: "offloaded", movieURL: missing,
                transcriptURL: root.appending(path: "offloaded.srt"), cues: []),
        ])
        #expect(dates == [movie: Date(timeIntervalSince1970: 1_792_500_000)])
    }
}
