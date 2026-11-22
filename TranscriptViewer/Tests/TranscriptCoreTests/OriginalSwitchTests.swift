import AVFoundation
import Foundation
import SwiftUI
import Synchronization
import Testing
import ViewInspector

@testable import TranscriptCore
@testable import TranscriptViewer

struct OriginalSourceCatalogTests {
    @Test func aDeliveryKnowsItsReachableOriginalFromItsProbeOrConfig() throws {
        let root = try transcriptTestWorkRoot().appending(
            path: "original-source-\(UUID().uuidString)", directoryHint: .isDirectory)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        let library = root.appending(path: "library", directoryHint: .isDirectory)
        let originals = root.appending(path: "originals", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: originals, withIntermediateDirectories: true)
        let subtitle = Data("1\n00:00:00,000 --> 00:00:01,000\nsynthetic\n".utf8)
        func delivery(_ id: String, record: String, json: String) throws {
            let folder = library.appending(path: "youtube-\(id)", directoryHint: .isDirectory)
            let movies = folder.appending(path: "delivery", directoryHint: .isDirectory)
            try FileManager.default.createDirectory(
                at: folder.appending(path: "evidence"), withIntermediateDirectories: true)
            try FileManager.default.createDirectory(at: movies, withIntermediateDirectories: true)
            let stem = "2026-09-28_21-58-42_JST_youtube-\(id)-review"
            try Data().write(to: movies.appending(path: "\(stem).mp4"))
            try subtitle.write(to: movies.appending(path: "\(stem).srt"))
            try Data(json.utf8).write(to: folder.appending(path: record))
        }
        let probed = originals.appending(path: "probed.mp4")
        let configured = originals.appending(path: "configured.MOV")
        try Data().write(to: probed)
        try Data().write(to: configured)
        try Data().write(to: originals.appending(path: "source.mkv"))
        let path = originals.path(percentEncoded: false)
        try delivery(
            "aaaaaaaaaaa", record: "evidence/source-probe.json",
            json: #"{"format":{"filename":"\#(path)/probed.mp4"}}"#)
        try delivery(
            "bbbbbbbbbbb", record: "edit-config.json",
            json: #"{"source":"\#(path)/configured.MOV"}"#)
        try delivery(
            "ccccccccccc", record: "evidence/source-probe.json",
            json: #"{"format":{"filename":"\#(path)/missing.mp4"}}"#)
        try delivery(
            "ddddddddddd", record: "edit-config.json", json: #"{"source":"downloads/probed.mp4"}"#)
        try delivery(
            "eeeeeeeeeee", record: "edit-config.json", json: #"{"source":"\#(path)/source.mkv"}"#)

        try delivery(
            "fffffffffff", record: "evidence/source-probe.json",
            json: #"{"format":{"filename":"\#(path)/probed.mp4"}}"#)
        try Data(#"{"version":1,"movie":"\#(path)/configured.MOV","kept":[[0,1]]}"#.utf8).write(
            to: library.appending(
                path: "youtube-fffffffffff/delivery/"
                    + "2026-09-28_21-58-42_JST_youtube-fffffffffff-review.source.json"))
        // A variant delivery (`-columns`) carries its own source map beside the movie.
        try delivery(
            "ggggggggggg", record: "evidence/source-probe.json",
            json: #"{"format":{"filename":"\#(path)/probed.mp4"}}"#)
        try Data(#"{"version":1,"movie":"\#(path)/configured.MOV","kept":[[0,1]]}"#.utf8).write(
            to: library.appending(
                path: "youtube-ggggggggggg/delivery/"
                    + "2026-09-28_21-58-42_JST_youtube-ggggggggggg-review.source.json"))

        let scan = try TranscriptCatalog.scan(in: library)

        #expect(
            scan.videos.map { $0.originalMovieURL?.lastPathComponent } == [
                "probed.mp4", "configured.MOV", nil, nil, nil, "configured.MOV", "configured.MOV",
            ])
        #expect(scan.videos.allSatisfy { !$0.isOriginalOnly })
    }
}

@MainActor
struct OriginalSwitchSessionTests {
    private static func video(_ fixture: SummaryFixture, original: URL?) -> VideoTranscript {
        VideoTranscript(
            title: "synthetic", movieURL: fixture.video.movieURL,
            transcriptURL: fixture.video.transcriptURL, cues: fixture.video.cues,
            broadcastStartJST: "2026-09-28 21:58:42 JST", originalMovieURL: original)
    }

    @Test func theOriginalPlaysWithoutTheDeliveryCaptionsAndTheChoiceIsSaved() throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let name = "OriginalSwitchTests-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let original = fixture.root.appending(path: "original.mp4")
        try Data().write(to: original)
        let delivery = Self.video(fixture, original: original)
        var scans = 0
        let session = PlaybackSession(
            scanCatalog: { _, completion in
                scans += 1
                var scan = CatalogScan()
                scan.videos = [delivery]
                completion(.success(scan))
            }, positionDefaults: defaults)
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.load(root: fixture.root)
        #expect(!session.showsOriginal)
        #expect(session.selectedVideo == delivery)
        #expect(session.utterances.count == 1)

        session.showsOriginal = true

        let shown = try #require(session.selectedVideo)
        #expect(shown.movieURL == original)
        #expect(shown.title == "synthetic [元動画]")
        #expect(shown.isOriginalOnly)
        #expect(shown.cues.isEmpty)
        #expect(session.selectedEntry == delivery)
        #expect(session.utterances.isEmpty)
        #expect((session.player.currentItem?.asset as? AVURLAsset)?.url == original)
        #expect(
            defaults.stringArray(forKey: PlaybackSession.originalsKey) == [
                PlaybackResume.key(for: delivery.movieURL)
            ])
        // A refresh keeps the original open instead of reopening the delivery.
        let item = session.player.currentItem
        session.refreshLibrary()
        #expect(scans == 2)
        #expect(session.player.currentItem === item)

        let reopened = PlaybackSession(positionDefaults: defaults)
        defer { reopened.stopObserving() }
        reopened.videos = [delivery]
        reopened.selectedVideoID = delivery.id
        #expect(reopened.showsOriginal)

        session.showsOriginal = false
        #expect(session.selectedVideo == delivery)
        #expect(session.utterances.count == 1)
        #expect((session.player.currentItem?.asset as? AVURLAsset)?.url == delivery.movieURL)
        #expect(defaults.stringArray(forKey: PlaybackSession.originalsKey) == [])
    }

    @Test func aDeliveryWithoutAnOriginalCannotSwitch() throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let session = PlaybackSession()
        defer { session.stopObserving() }
        session.showsOriginal = true
        #expect(!session.showsOriginal)
        session.videos = [fixture.video]
        session.selectedVideoID = fixture.video.id
        session.showsOriginal = true

        #expect(!session.showsOriginal)
        #expect(session.selectedVideo == fixture.video)
        #expect(session.originalShown.isEmpty)
        #expect(throws: (any Error).self) {
            try TranscriptRootView(session: session).inspect()
                .find(viewWithAccessibilityLabel: "表示する動画")
        }
    }

    @Test func theSwitchCopiesTheOriginalPathAndItsPlaybackTime() throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let original = fixture.root.appending(path: "original.mp4")
        try Data().write(to: original)
        let delivery = Self.video(fixture, original: original)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.videos = [delivery]
        session.selectedVideoID = delivery.id
        session.openSelection()
        var copiedPath: String?
        var root = TranscriptRootView(session: session)
        root.copyPath = { copiedPath = $0 }
        #expect(throws: (any Error).self) {
            try root.movieChoice.inspect().find(button: "Copy Path")
        }

        try root.inspect().find(viewWithAccessibilityLabel: "表示する動画").picker().select(
            value: true)

        #expect(session.showsOriginal)
        try root.movieChoice.inspect().find(button: "Copy Path").tap()
        #expect(copiedPath == original.path)
        #expect(throws: Never.self) {
            try root.inspect().find(viewWithAccessibilityIdentifier: "original-only-note")
        }
        session.updateCue(at: 0.25)
        let copied = Mutex<[String]>([])
        try PlaybackTimeReadout(
            session: session, copy: { text in copied.withLock { $0.append(text) } }
        )
        .inspect().find(viewWithAccessibilityIdentifier: "playback-time").button().tap()
        #expect(copied.withLock { $0 } == ["00:00.250"])
    }
}

struct SourceMapTests {
    private static func folder() throws -> URL {
        let root = try transcriptTestWorkRoot().appending(
            path: "source-map-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        try Data().write(to: root.appending(path: "original.mp4"))
        return root
    }

    private static func map(_ root: URL, _ json: String) throws -> SourceMap? {
        let delivery = root.appending(path: "x-review.mp4")
        try Data(json.utf8).write(to: root.appending(path: "x-review.source.json"))
        return SourceMap.load(beside: delivery)
    }

    @Test func keptSpansMapBothWaysAndCutsGoToTheNextSpan() throws {
        let root = try Self.folder()
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        let movie = root.appending(path: "original.mp4").path(percentEncoded: false)
        let map = try #require(
            try Self.map(root, #"{"version":1,"movie":"\#(movie)","kept":[[10,20],[30,35]]}"#))

        #expect(map.movie.path(percentEncoded: false) == movie)
        #expect(map.spans.map(\.deliveryStart) == [0, 10])
        #expect(map.sourceSeconds(atDelivery: 0) == 10)
        #expect(map.sourceSeconds(atDelivery: 9.5) == 19.5)
        #expect(map.sourceSeconds(atDelivery: 10) == 30)
        #expect(map.sourceSeconds(atDelivery: 14) == 34)
        #expect(map.sourceSeconds(atDelivery: 99) == 35)
        #expect(map.deliverySeconds(atSource: 0) == 0)
        #expect(map.deliverySeconds(atSource: 12) == 2)
        #expect(map.deliverySeconds(atSource: 20) == 10)
        #expect(map.deliverySeconds(atSource: 25) == 10)
        #expect(map.deliverySeconds(atSource: 31) == 11)
        #expect(map.deliverySeconds(atSource: 99) == 15)
    }

    @Test func explicitDeliveryStartsLeaveGapsThatMapToTheNextSpan() throws {
        let root = try Self.folder()
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        let movie = root.appending(path: "original.mp4").path(percentEncoded: false)
        let map = try #require(
            try Self.map(
                root,
                #"{"version":1,"movie":"\#(movie)","kept":[[10,20],[30,35]],"at":[2,15]}"#))

        #expect(map.sourceSeconds(atDelivery: 0) == 10)
        #expect(map.sourceSeconds(atDelivery: 12) == 30)
        #expect(map.sourceSeconds(atDelivery: 16) == 31)
        #expect(map.deliverySeconds(atSource: 5) == 2)
        #expect(map.deliverySeconds(atSource: 25) == 15)
    }

    @Test func invalidSidecarsAreRefused() throws {
        let root = try Self.folder()
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        let movie = root.appending(path: "original.mp4").path(percentEncoded: false)
        let missing = root.appending(path: "missing.mp4").path(percentEncoded: false)
        #expect(SourceMap.load(beside: root.appending(path: "none.mp4")) == nil)
        #expect(try Self.map(root, "{") == nil)
        #expect(try Self.map(root, #"{"version":2,"movie":"\#(movie)","kept":[[0,1]]}"#) == nil)
        #expect(try Self.map(root, #"{"version":1,"movie":"original.mp4","kept":[[0,1]]}"#) == nil)
        #expect(try Self.map(root, #"{"version":1,"movie":"\#(missing)","kept":[[0,1]]}"#) == nil)
        #expect(try Self.map(root, #"{"version":1,"movie":"\#(movie)","kept":[]}"#) == nil)
        #expect(try Self.map(root, #"{"version":1,"movie":"\#(movie)","kept":[[1,1]]}"#) == nil)
        #expect(try Self.map(root, #"{"version":1,"movie":"\#(movie)","kept":[[-1,1]]}"#) == nil)
        #expect(try Self.map(root, #"{"version":1,"movie":"\#(movie)","kept":[[0,1,2]]}"#) == nil)
        #expect(
            try Self.map(root, #"{"version":1,"movie":"\#(movie)","kept":[[5,9],[8,12]]}"#) == nil)
        #expect(
            try Self.map(root, #"{"version":1,"movie":"\#(movie)","kept":[[0,1]],"at":[0,1]}"#)
                == nil)
        #expect(
            try Self.map(
                root, #"{"version":1,"movie":"\#(movie)","kept":[[0,4],[5,9]],"at":[0,3]}"#)
                == nil)
    }
}

@MainActor
struct OriginalSwitchMappingTests {
    @Test(.timeLimit(.minutes(1)))
    func switchingOpensTheOtherMovieAtTheMappedMoment() async throws {
        let delivery = try SummaryFixture()
        let source = try SummaryFixture()
        defer {
            #expect(throws: Never.self) { try delivery.remove() }
            #expect(throws: Never.self) { try source.remove() }
        }
        try await writeSyntheticMovie(delivery, duration: 10)
        try await writeSyntheticMovie(source, duration: 30)
        let original = source.video.movieURL
        try Data(
            #"{"version":1,"movie":"\#(original.path(percentEncoded: false))","kept":[[4,8],[20,26]]}"#
                .utf8
        ).write(
            to: delivery.video.movieURL.deletingPathExtension().appendingPathExtension(
                "source.json"))
        let entry = VideoTranscript(
            title: "synthetic", movieURL: delivery.video.movieURL,
            transcriptURL: delivery.video.transcriptURL, cues: delivery.video.cues,
            originalMovieURL: original)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
            session.player.replaceCurrentItem(with: nil)
        }
        session.videos = [entry]
        session.selectedVideoID = entry.id
        session.openSelection()
        await session.legibleSelection?.value
        _ = await session.player.seek(
            to: CMTime(seconds: 5, preferredTimescale: 600), toleranceBefore: .zero,
            toleranceAfter: .zero)

        session.showsOriginal = true
        await session.legibleSelection?.value

        #expect((session.player.currentItem?.asset as? AVURLAsset)?.url == original)
        #expect(session.currentSeconds == 21)
        #expect(abs(session.player.currentTime().seconds - 21) < 0.2)
        _ = await session.player.seek(
            to: CMTime(seconds: 12, preferredTimescale: 600), toleranceBefore: .zero,
            toleranceAfter: .zero)

        session.showsOriginal = false
        await session.legibleSelection?.value

        #expect((session.player.currentItem?.asset as? AVURLAsset)?.url == entry.movieURL)
        #expect(session.currentSeconds == 4)
    }
}
