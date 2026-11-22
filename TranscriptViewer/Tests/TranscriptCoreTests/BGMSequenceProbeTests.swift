import AVFoundation
import Foundation
import Testing
import TranscriptCore

@testable import TranscriptViewer

/// Debug driver, not a suite member: with `TV_BGM_PROBE` set to the movie the panel has open, it
/// plays that movie's saved BGM through the sequence path the export panel's 順に再生 uses and
/// prints what the BGM player does, so a report that the BGM is inaudible there can be measured.
/// Unset (every normal run) it is skipped and nothing is written.
@MainActor
struct BGMSequenceProbeTests {
    static var checkout: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["TV_BGM_PROBE"] != nil))
    func theOpenMoviesBGMThroughAGroupPreview() async throws {
        let movie = URL(
            fileURLWithPath: try #require(ProcessInfo.processInfo.environment["TV_BGM_PROBE"]))
        let app = Self.checkout.appending(path: "TranscriptViewer/dist/TranscriptViewer.app")
        let prefs = Bundle(url: app)?.bundleIdentifier.flatMap { UserDefaults(suiteName: $0) }
        let settings = VideoBGMModel.saved(prefs ?? .standard)
        let defaultID = prefs?.string(forKey: BGMLibraryModel.defaultKey)
        let library = BGMLibraryModel(
            root: BGMLibrary.root(near: app), volume: 1, defaultID: defaultID)
        library.reload()
        let model = VideoBGMModel(library: library, settings: settings)
        let video = VideoTranscript(title: "A", movieURL: movie, transcriptURL: movie, cues: [])
        model.open(video)
        print(
            "open key \(model.key ?? "nil") track \(model.track?.id ?? "nil")"
                + " timed \(model.track?.timed ?? false) mode \(model.setting.mode.rawValue)"
                + " settingVolume \(model.setting.volume) offset \(model.setting.offsetDB)"
                + " stopped \(model.stopped) libraryTracks \(library.tracks.count)")
        // The panel's 順に再生, clicked while the movie plays: seek, then the sequence starts.
        model.videoPlaybackChanged(true)
        try await Self.waitUntil { model.player.currentItem != nil }
        model.beginSequence()
        model.update(at: 13_121.5)
        try await Task.sleep(for: .milliseconds(600))
        Self.report(model, "playing-then-preview")
        // The same click while the movie is paused, which is when the panel is usually used.
        model.endSequence()
        model.videoPlaybackChanged(false)
        try await Task.sleep(for: .milliseconds(200))
        model.beginSequence()
        model.videoPlaybackChanged(true)
        model.update(at: 13_121.5)
        try await Task.sleep(for: .milliseconds(600))
        Self.report(model, "paused-then-preview")
        // Back to following the movie's playhead, as a plain seek does.
        model.endSequence()
        model.update(at: 13_121.5)
        try await Task.sleep(for: .milliseconds(600))
        Self.report(model, "after-preview")
        model.videoPlaybackChanged(false)
        model.player.replaceCurrentItem(with: nil)
    }

    static func report(_ model: VideoBGMModel, _ label: String) {
        let player = model.player
        let seconds = player.currentTime().seconds
        print(
            "\(label): sequence \(model.sequence) item \(player.currentItem != nil)"
                + " rate \(player.rate) status \(player.timeControlStatus.rawValue)"
                + " volume \(player.volume) at \(seconds.isFinite ? seconds : -1)"
                + " videoPlaying \(model.videoPlaying) modelVolume \(model.volume)")
    }

    static func waitUntil(_ done: () -> Bool) async throws {
        for _ in 0..<1000 where !done() { try await Task.sleep(for: .milliseconds(10)) }
    }
}
