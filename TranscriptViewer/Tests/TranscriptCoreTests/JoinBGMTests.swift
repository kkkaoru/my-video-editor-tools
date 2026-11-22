import AVFoundation
import Foundation
import Testing
import TranscriptCore

@testable import TranscriptViewer

/// The delivery's BGM through a group whose clip area belongs to another movie: the picture
/// switches, the music must not move (user, 2026-11-21). Machine check for
/// `scripts/verify-tasks.sh`, which fails when the BGM follows the other movie's playhead again.
@MainActor
struct JoinBGMTests {
    @Test func aGroupsOtherMovieClipAreaCarriesTheBGMOnWithoutAMove() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        // A 3 min timed track: long enough that a move to the other movie's playhead shows up as
        // a jump in the player's own clock.
        let folder = try fixture.add(id: "1yurUKp2TIE-midi") {
            $0["url"] = "https://www.youtube.com/watch?v=1yurUKp2TIE"
            $0["source"] = "1yurUKp2TIE"
            $0["audio"] = "bgm.wav"
            $0["timed"] = true
        }
        let format = try #require(AVAudioFormat(standardFormatWithSampleRate: 8000, channels: 1))
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 1_440_000))
        buffer.frameLength = 1_440_000
        try AVAudioFile(forWriting: folder.appending(path: "bgm.wav"), settings: format.settings)
            .write(from: buffer)
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "1yurUKp2TIE-midi")
        let model = VideoBGMModel(library: library, settings: [:])
        model.loadLevels = { _ in nil }
        let session = PlaybackSession(videoBGM: model)
        defer {
            session.player.pause()
            session.stopObserving()
            model.player.replaceCurrentItem(with: nil)
        }
        let delivery = fixture.root.appending(path: "delivery.mp4")
        let other = fixture.root.appending(path: "other.mp4")
        for movie in [delivery, other] { try Data("movie".utf8).write(to: movie) }
        session.videos = [delivery, other].map {
            VideoTranscript(
                title: $0.deletingPathExtension().lastPathComponent, movieURL: $0,
                transcriptURL: $0, cues: [])
        }
        session.selectedVideoID = delivery
        session.openSelection()
        model.videoPlaybackChanged(true)
        try await Self.waitUntil { model.player.currentItem != nil }
        // The link row's play button: this delivery's group, then the other movie's clip area.
        session.playJoin([
            ExportJoin.Piece(
                movie: delivery, ranges: [ExportRange(start: 1, end: 3)], transition: nil,
                fadeSeconds: 0),
            ExportJoin.Piece(
                movie: other, ranges: [ExportRange(start: 60, end: 62)], transition: nil,
                fadeSeconds: 0),
        ])
        #expect(session.videoBGM.sequence)
        try await Self.waitUntil { model.player.currentTime().seconds > 1.2 }
        // The first piece ends and the group's next piece is the other movie's clip area.
        session.updateCue(at: 3.1)
        try await Self.waitUntil { session.joinPlaying?.piece == 1 }
        #expect(session.videoBGM.sequence)
        let carried = model.player.currentTime().seconds
        // The player now reports the other movie's own time, 60 s.
        session.updateCue(at: 60)
        try await Task.sleep(for: .milliseconds(300))
        let now = model.player.currentTime().seconds
        #expect(abs(now - carried) < 1, "the BGM jumped from \(carried) s to \(now) s")
    }

    static func waitUntil(_ done: () -> Bool) async throws {
        for _ in 0..<1000 where !done() { try await Task.sleep(for: .milliseconds(10)) }
    }
}
