import AVFoundation
import AppKit
import Foundation
import SwiftUI
import Synchronization
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptViewer

/// A full-length waveform decode that only ends when it is cancelled, as the real one does.
actor WaveformGate {
    private(set) var started = 0
    private(set) var cancelled = 0

    func measure() async -> [Double]? {
        started += 1
        while !Task.isCancelled { try? await Task.sleep(for: .milliseconds(5)) }
        cancelled += 1
        return nil
    }
}

@MainActor
struct VideoBGMTests {
    static func video(_ name: String) -> VideoTranscript {
        let movie = URL(fileURLWithPath: "/m/\(name).mp4")
        return VideoTranscript(title: name, movieURL: movie, transcriptURL: movie, cues: [])
    }

    static func waitUntil(_ done: () -> Bool) async throws {
        for _ in 0..<1000 where !done() { try await Task.sleep(for: .milliseconds(10)) }
    }

    static func waitFor(_ done: () async -> Bool) async throws -> Bool {
        for _ in 0..<1000 {
            if await done() { return true }
            try await Task.sleep(for: .milliseconds(10))
        }
        return false
    }

    static func keyEvent(_ code: UInt16) -> NSEvent? {
        NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: [], timestamp: 0, windowNumber: 0,
            context: nil, characters: "", charactersIgnoringModifiers: "", isARepeat: false,
            keyCode: code)
    }

    @Test func anExportTakesTheBGMAtTheLevelItPlaysUnderTheRanges() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        let model = VideoBGMModel(library: library, settings: [:])
        model.store = { _ in }
        model.loadLevels = { _ in [Double](repeating: -20, count: 30) }
        #expect(model.exportMusic(over: []) == nil)
        model.open(Self.video("first"))
        try await Self.waitUntil { model.videoLevels != nil }
        let bgm = try #require(model.track)
        let ranges = [ExportRange(start: 2, end: 3), ExportRange(start: 40, end: 41)]
        let chosen = try #require(model.exportMusic(over: ranges))
        #expect(chosen.file == bgm.audioURL)
        let expected = BGMLevel.gain(
            video: -20, bgm: bgm.loudness ?? BGMLevel.typicalBGMDB,
            offsetDB: VideoBGMSetting().offsetDB)
        #expect(abs(chosen.gain - expected) < 1e-4)
        model.setting.mode = .manual
        model.setting.volume = 0.25
        #expect(model.exportMusic(over: ranges)?.gain == 0.25)
    }

    @Test func theLeadInIsSkippedInBothPlaybackAndExport() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        let model = VideoBGMModel(library: library, settings: [:])
        model.store = { _ in }
        model.loadLevels = { _ in [Double](repeating: -20, count: 30) }
        model.loadLeadIn = { _ in 1.75 }
        model.open(Self.video("first"))
        let bgm = try #require(model.track)
        // Off by default: a delivery keeps the timing it was made with.
        #expect(model.startOffset(bgm) == 0)
        #expect(model.exportMusic(over: [])?.start == 0)
        model.setting.skipLeadIn = true
        try await Self.waitUntil { model.detectedLeadIn != nil }
        #expect(model.startOffset(bgm) == 1.75)
        #expect(model.exportMusic(over: [])?.start == 1.75)
        // The user's own seconds win over the measured opening.
        model.setting.startSeconds = 0.5
        #expect(model.startOffset(bgm) == 0.5)
        #expect(model.exportMusic(over: [])?.start == 0.5)
    }

    @Test func aClipWhoseAudioHoldsItsBGMPlaysWithoutOne() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        let model = VideoBGMModel(library: library, settings: [:])
        var saved = 0
        model.store = { _ in saved += 1 }
        let movie = fixture.root.appending(path: "clip.mp4")
        let clip = VideoTranscript(title: "c", movieURL: movie, transcriptURL: movie, cues: [])
        model.open(clip)
        #expect(model.track != nil)
        try Data("{}".utf8).write(to: LoopClipFiles.bgmMark(of: movie))
        model.open(clip)
        #expect(model.track == nil)
        model.select(.libraryDefault)
        #expect(saved == 0)
    }

    @Test func aChosenLibraryTrackWinsOverTheSeparatedBedBesideTheMovie() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        try fixture.add(id: "HWsOivtPz-o", title: "Amber", channel: "Other")
        let folder = fixture.root.deletingLastPathComponent().deletingLastPathComponent()
            .appending(path: "delivery", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let movie = folder.appending(path: "a.mp4")
        try Data("movie".utf8).write(to: movie)
        try Data("bed".utf8).write(to: folder.appending(path: "a.bgm.m4a"))
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        let model = VideoBGMModel(library: library, settings: [:])
        var saved: [[String: VideoBGMSetting]] = []
        model.store = { saved.append($0) }
        model.loadLevels = { _ in nil }
        model.open(VideoTranscript(title: "a", movieURL: movie, transcriptURL: movie, cues: []))

        // The bed stands in for the default track until another one is chosen (2026-11-21).
        #expect(model.track?.id == BGMLibrary.separatedBedID)
        model.select(.track("HWsOivtPz-o"))
        #expect(model.track?.id == "HWsOivtPz-o")
        model.select(.libraryDefault)
        #expect(model.track?.id == BGMLibrary.separatedBedID)
        model.setting.separatedBed = false
        #expect(model.track?.id == "CYzeUrG3p9o")

        // The export path makes the same choice from the saved setting.
        model.setting.separatedBed = true
        let ranges = [ExportRange(start: 0, end: 10)]
        #expect(
            await VideoBGMModel.music(
                for: movie, ranges: ranges, library: fixture.root,
                settings: saved.last ?? [:], defaultID: "CYzeUrG3p9o"
            )?.file.lastPathComponent == "a.bgm.m4a")
        #expect(
            await VideoBGMModel.music(
                for: movie, ranges: ranges, library: fixture.root,
                settings: ["a.mp4": VideoBGMSetting()], defaultID: "CYzeUrG3p9o"
            )?.file.lastPathComponent == "a.bgm.m4a")
        var chosen = VideoBGMSetting()
        chosen.selection = .track("HWsOivtPz-o")
        #expect(
            await VideoBGMModel.music(
                for: movie, ranges: ranges, library: fixture.root, settings: ["a.mp4": chosen],
                defaultID: "CYzeUrG3p9o"
            )?.file.lastPathComponent.contains("Amber") == true)
        model.player.replaceCurrentItem(with: nil)
        library.player.replaceCurrentItem(with: nil)
    }

    @Test func theRecordingOwnBedKeepsTheRowUsableWithoutALibrary() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        // No library track at all: the movie's own bed is the only music there is.
        let folder = fixture.root.deletingLastPathComponent().deletingLastPathComponent()
            .appending(path: "delivery", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let movie = folder.appending(path: "a.mp4")
        try Data("movie".utf8).write(to: movie)
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: nil)
        let model = VideoBGMModel(library: library, settings: [:])
        model.loadLevels = { _ in nil }
        model.open(VideoTranscript(title: "a", movieURL: movie, transcriptURL: movie, cues: []))
        #expect(library.tracks.isEmpty)
        #expect(!model.controlsAvailable)

        try Data("bed".utf8).write(to: folder.appending(path: "a.bgm.m4a"))
        model.open(VideoTranscript(title: "a", movieURL: movie, transcriptURL: movie, cues: []))
        #expect(model.controlsAvailable)
        #expect(model.track?.id == BGMLibrary.separatedBedID)
        model.setting.separatedBed = false
        #expect(model.track == nil)
        model.player.replaceCurrentItem(with: nil)
        library.player.replaceCurrentItem(with: nil)
    }

    @Test func eachVideoKeepsItsOwnChoiceAndTheOthersFollowTheDefault() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        try fixture.add(id: "HWsOivtPz-o", title: "Amber", channel: "Other")
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        var defaults: [String?] = []
        library.storeDefault = { defaults.append($0) }
        var saved: [[String: VideoBGMSetting]] = []
        let model = VideoBGMModel(library: library, settings: [:])
        model.store = { saved.append($0) }
        model.loadLevels = { _ in nil }

        model.open(Self.video("first"))
        #expect(library.tracks.count == 2)
        #expect(model.track?.id == "CYzeUrG3p9o")
        #expect(model.playingID == nil)
        model.videoPlaybackChanged(true)
        #expect(model.playingID == "CYzeUrG3p9o")
        model.select(.track("HWsOivtPz-o"))
        #expect(model.playingID == "HWsOivtPz-o")
        #expect(saved.last?["first.mp4"]?.selection == .track("HWsOivtPz-o"))
        model.select(.track("HWsOivtPz-o"))
        #expect(saved.count == 1)

        model.open(Self.video("second"))
        #expect(model.setting == VideoBGMSetting())
        #expect(model.playingID == "CYzeUrG3p9o")
        model.select(.off)
        #expect(model.playingID == nil)
        #expect(model.player.currentItem == nil)

        model.open(Self.video("first"))
        #expect(model.setting.selection == .track("HWsOivtPz-o"))
        model.videoPlaybackChanged(false)
        #expect(model.player.rate == 0)
        model.open(Self.video("third"))
        library.toggleDefault(library.tracks[0])
        #expect(defaults == ["HWsOivtPz-o"])
        #expect(model.track?.id == "HWsOivtPz-o")
        library.toggleDefault(library.tracks[0])
        #expect(model.track == nil)
        #expect(model.defaultTrack == nil)
        model.open(nil)
        #expect(model.key == nil)
        model.player.replaceCurrentItem(with: nil)
        library.player.replaceCurrentItem(with: nil)
    }

    @Test func automaticVolumeFollowsTheVideoAroundThePlayheadAndManualIsFixed() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add { $0["loudness"] = -4.0 }
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        let model = VideoBGMModel(library: library, settings: [:])
        model.store = { _ in }
        model.loadLevels = { _ in Array(repeating: -26, count: 20) + [-80] }
        model.open(Self.video("first"))
        #expect(model.isLoading)
        #expect(library.tracks.first?.loudness == -4)
        // Until the stored levels are read, a typical video level keeps the BGM quiet.
        let assumed = BGMLevel.gain(
            video: BGMLevel.typicalVideoDB, bgm: -4, offsetDB: VideoBGMSetting().offsetDB)
        #expect(model.volume == assumed)
        #expect(assumed < 0.1)
        try await Self.waitUntil { !model.isLoading }
        #expect(model.videoLevels?.count == 21)
        #expect(
            VideoBGMControls(model: model).automaticLabel
                == "声との差 \(Int(VideoBGMSetting().offsetDB))dB")
        model.update(at: 100)
        #expect(
            abs(
                model.player.volume
                    - BGMLevel.gain(video: -26, bgm: -4, offsetDB: VideoBGMSetting().offsetDB))
                < 1e-6)
        model.setting.offsetDB = 0
        model.update(at: -5)
        #expect(model.player.volume == BGMLevel.gain(video: -26, bgm: -4, offsetDB: 0))
        // The BGM follows the video's own volume and mute.
        let video = AVPlayer()
        model.follow(video)
        video.volume = 0.5
        model.update(at: 0)
        #expect(model.player.volume == BGMLevel.gain(video: -26, bgm: -4, offsetDB: 0) * 0.5)
        video.isMuted = true
        model.update(at: 0)
        #expect(model.player.volume == 0)
        video.isMuted = false
        model.setting.mode = .manual
        model.setting.volume = 0.7
        #expect(model.player.volume == 0.35)

        // A video's stored levels are read once per launch.
        var calls = 0
        model.loadLevels = { _ in
            await MainActor.run { calls += 1 }
            return nil
        }
        model.setting.mode = .automatic
        model.open(Self.video("first"))
        #expect(!model.isLoading)
        #expect(calls == 0)
    }

    @Test func theVideoAndTheLibraryNeverPlayTwoBGMsAndAPlainTrackLoops() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        try fixture.add(id: "HWsOivtPz-o", title: "Amber", channel: "Other")
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        // The real loader and store: no levels are stored for this video, so typical ones apply.
        let model = VideoBGMModel(library: library, settings: [:])
        model.open(Self.video("first"))
        library.selectedID = "HWsOivtPz-o"
        model.videoPlaybackChanged(true)
        #expect(library.playingID == nil)
        library.selectedID = "CYzeUrG3p9o"
        #expect(model.player.rate == 0)
        NotificationCenter.default.post(
            name: AVPlayerItem.didPlayToEndTimeNotification, object: model.player.currentItem)
        #expect(model.loopRestarts == 1)
        try await Self.waitUntil { !model.isLoading }
        #expect(model.lacksLevels)
        #expect(
            model.volume
                == BGMLevel.gain(
                    video: BGMLevel.typicalVideoDB, bgm: BGMLevel.typicalBGMDB,
                    offsetDB: VideoBGMSetting().offsetDB))
        let player = AVPlayer()
        model.follow(player)
        try await Self.waitUntil { !model.videoPlaying }
        #expect(!model.videoPlaying)
        let suite = try #require(UserDefaults(suiteName: "VideoBGMTests"))
        defer { suite.removePersistentDomain(forName: "VideoBGMTests") }
        #expect(VideoBGMModel.saved(suite).isEmpty)
        var setting = VideoBGMSetting()
        setting.selection = .off
        suite.set(try JSONEncoder().encode(["k": setting]), forKey: VideoBGMModel.settingsKey)
        #expect(VideoBGMModel.saved(suite)["k"] == setting)
        model.select(.off)
        UserDefaults.standard.removeObject(forKey: VideoBGMModel.settingsKey)
        let movie = fixture.root.appending(path: "a.mp4")
        try Data("abc".utf8).write(to: movie)
        try Data("[-30]".utf8).write(
            to: fixture.root.appending(path: "levels-2e8e504c5e6b886af70f8c03cbfc31ac.json"))
        #expect(VideoBGMModel.storedLevels(movie, cache: fixture.root) == [-30])
        #expect(VideoBGMModel.storedLevels(movie, cache: nil) == nil)
        model.player.replaceCurrentItem(with: nil)
        library.player.replaceCurrentItem(with: nil)
    }

    @Test func aTimedBGMPlaysAtTheVideosTimeAndOnce() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let folder = try fixture.add(id: "1yurUKp2TIE-midi") {
            $0["url"] = "https://www.youtube.com/watch?v=1yurUKp2TIE"
            $0["source"] = "1yurUKp2TIE"
            $0["audio"] = "bgm.wav"
            $0["timed"] = true
        }
        // Four seconds of silence the player can decode.
        let format = try #require(AVAudioFormat(standardFormatWithSampleRate: 8000, channels: 1))
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 32000))
        buffer.frameLength = 32000
        try AVAudioFile(forWriting: folder.appending(path: "bgm.wav"), settings: format.settings)
            .write(from: buffer)
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "1yurUKp2TIE-midi")
        let model = VideoBGMModel(library: library, settings: [:])
        model.open(Self.video("clip"))
        #expect(model.track?.timed == true)
        model.videoPlaybackChanged(true)
        model.update(at: 2.5)
        try await Self.waitUntil { abs(model.player.currentTime().seconds - 2.5) < 0.3 }
        #expect(abs(model.player.currentTime().seconds - 2.5) < 0.3)
        NotificationCenter.default.post(
            name: AVPlayerItem.didPlayToEndTimeNotification, object: model.player.currentItem)
        #expect(model.loopRestarts == 0)
        try await Self.waitUntil { model.player.currentItem?.duration.seconds.isFinite == true }
        model.update(at: 9)
        #expect(model.player.rate == 0)
        model.videoPlaybackChanged(false)
        model.player.replaceCurrentItem(with: nil)
    }

    @Test func theTimelineReadsLevelsEvenWithoutABGM() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: nil)
        let model = VideoBGMModel(library: library, settings: [:])
        model.store = { _ in }
        model.loadLevels = { _ in [-20, -30] }
        model.open(Self.video("first"))
        #expect(model.track == nil)
        #expect(model.videoLevels == nil)
        model.loadVideoLevels()
        try await Self.waitUntil { model.videoLevels != nil }
        #expect(model.videoLevels == BGMLevel.smoothed([-20, -30]))
        #expect(!model.lacksLevels)
        model.player.replaceCurrentItem(with: nil)
    }

    @Test func theChooserStepsThroughItsListAndAuditionsEachChoice() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        try fixture.add(id: "HWsOivtPz-o", title: "Amber", channel: "Other")
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        let model = VideoBGMModel(library: library, settings: [:])
        model.store = { _ in }
        model.loadLevels = { _ in nil }
        model.open(Self.video("first"))
        let picker = VideoBGMPicker(model: model) {}
        #expect(
            VideoBGMPicker.stepped(.libraryDefault, in: [.libraryDefault, .off], by: 1) == .off)
        #expect(
            VideoBGMPicker.stepped(.libraryDefault, in: [.libraryDefault, .off], by: -1) == .off)
        #expect(
            VideoBGMPicker.stepped(.track("gone"), in: [.libraryDefault, .off], by: 1)
                == .libraryDefault)
        #expect(VideoBGMPicker.stepped(.off, in: [], by: 1) == nil)
        #expect(picker.candidates.prefix(2) == [.libraryDefault, .off])
        #expect(picker.candidates.count == library.tracks.count + 2)
        picker.step(1)
        #expect(model.setting.selection == .off)
        #expect(model.player.rate == 0)
        let first = try #require(model.results.first?.id)
        picker.step(1)
        #expect(model.setting.selection == .track(first))
        #expect(model.playingID == first)
        #expect(model.player.rate > 0)
        model.endAudition()
        #expect(model.player.rate == 0)
        picker.watchArrows()
        #expect(!picker.handleArrow(code: 0))
        let other = try #require(Self.keyEvent(0))
        #expect(picker.arrowEvent(other) === other)
        let down = try #require(Self.keyEvent(125))
        #expect(picker.arrowEvent(down) == nil)
        model.select(.libraryDefault)
        #expect(picker.handleArrow(code: 125))
        #expect(model.setting.selection == .off)
        #expect(picker.handleArrow(code: 126))
        #expect(model.setting.selection == .libraryDefault)
        let last = try #require(model.results.last?.id)
        #expect(picker.handleArrow(code: 126))
        #expect(model.setting.selection == .track(last))
        #expect(model.player.rate > 0)
        picker.stopWatchingArrows()
        #expect(model.player.rate == 0)
        model.player.replaceCurrentItem(with: nil)
    }

    @Test func stoppingTheBGMKeepsEveryVideosSettingAndResumesWhereItWas() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        var saved: [[String: VideoBGMSetting]] = []
        let model = VideoBGMModel(library: library, settings: [:])
        model.store = { saved.append($0) }
        model.loadLevels = { _ in nil }
        model.open(Self.video("first"))
        model.setting.mode = .manual
        model.videoPlaybackChanged(true)
        let item = model.player.currentItem
        #expect(model.playingID == "CYzeUrG3p9o")
        let controls = VideoBGMControls(model: model)
        try controls.inspect().find(button: "BGMを止める").tap()
        #expect(model.stopped)
        #expect(model.player.rate == 0)
        #expect(model.player.currentItem === item)
        #expect(model.setting.mode == .manual)
        #expect(saved.count == 1)
        model.open(Self.video("second"))
        #expect(model.player.rate == 0)
        try controls.inspect().find(button: "再開").tap()
        #expect(!model.stopped)
        #expect(model.player.currentItem === item)
        #expect(model.player.rate > 0)
        model.player.pause()
        model.player.replaceCurrentItem(with: nil)
    }

    @Test func theChooserSearchesShowsArtworkAndSavesTheChoice() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        try fixture.add(id: "HWsOivtPz-o", title: "Amber", channel: "Other")
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: nil)
        let model = VideoBGMModel(library: library, settings: [:])
        model.store = { _ in }
        model.loadLevels = { _ in nil }
        model.open(Self.video("first"))
        var closed = 0
        let picker = VideoBGMPicker(model: model) { closed += 1 }
        #expect(throws: Never.self) { try picker.inspect().find(text: "未設定") }
        try picker.inspect().find(viewWithAccessibilityLabel: "BGMを検索").textField()
            .setInput("amber")
        #expect(model.results.map(\.id) == ["HWsOivtPz-o"])
        try picker.inspect().find(viewWithAccessibilityLabel: "BGM候補 Amber").button().tap()
        #expect(model.setting.selection == .track("HWsOivtPz-o"))
        #expect(closed == 1)

        let controls = VideoBGMControls(model: model)
        controls.picker().done()
        #expect(controls.chosenLabel == "Amber")
        try controls.inspect().find(viewWithAccessibilityLabel: "BGMを選択").button().tap()
        #expect(
            controls.automaticLabel
                == "声との差 \(Int(VideoBGMSetting().offsetDB))dB・読込中")
        try await Self.waitUntil { !model.isLoading }
        #expect(
            try controls.inspect()
                .find(text: "声との差 \(Int(VideoBGMSetting().offsetDB))dB")
                .string() == "声との差 \(Int(VideoBGMSetting().offsetDB))dB")
        try controls.inspect().find(viewWithAccessibilityLabel: "動画の音声に対するBGMの大きさ").slider()
            .setValue(30.0 / 36)
        #expect(model.setting.offsetDB == -6)
        try picker.inspect().find(viewWithAccessibilityLabel: "BGM候補 BGMなし").button().tap()
        #expect(controls.chosenLabel == "BGMなし")
        model.select(.libraryDefault)
        #expect(controls.chosenLabel == "デフォルト（未設定）")
        library.defaultID = "HWsOivtPz-o"
        #expect(controls.chosenLabel == "デフォルト: Amber")
        model.select(.track("gone-111111"))
        #expect(controls.chosenLabel == "見つからないBGM")
        model.setting.mode = .manual
        try controls.inspect().find(viewWithAccessibilityLabel: "BGM音量").slider().setValue(0.5)
        #expect(try controls.inspect().find(text: "50%").string() == "50%")
        model.player.replaceCurrentItem(with: nil)
    }

    @Test func waveformLevelsAreMeasuredDirectlyFromAudioWithoutCachedLevels() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "tone.wav")
        let format = try #require(
            AVAudioFormat(standardFormatWithSampleRate: 8_000, channels: 1))
        let frames = 8_000  // 1 second of 440 Hz tone
        let buffer = try #require(
            AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(frames)))
        buffer.frameLength = AVAudioFrameCount(frames)
        let data = try #require(buffer.floatChannelData?[0])
        for i in 0..<frames {
            data[i] = 0.5 * sin(2 * .pi * 440 * Float(i) / 8_000)
        }
        try AVAudioFile(forWriting: movie, settings: format.settings).write(from: buffer)
        let measured = await BGMLevel.measureLevels(of: movie, binsPerSecond: 10)
        let levels = try #require(measured)
        #expect(levels.count == 10)
        #expect(levels.allSatisfy { $0 > -15 && $0 < 0 })

        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: nil)
        let model = VideoBGMModel(library: library, settings: [:])
        model.store = { _ in }
        // Even when cached excitement levels are absent (nil), waveformLevels loads from audio.
        model.loadLevels = { _ in nil }
        let clip = VideoTranscript(title: "tone", movieURL: movie, transcriptURL: movie, cues: [])
        model.open(clip)
        model.loadVideoLevels()
        try await Self.waitUntil { model.waveformLevels != nil }
        #expect(model.waveformLevels?.count == 20)
        #expect(model.waveformLevels?.allSatisfy { $0 > -15 && $0 < 0 } == true)

        // Windowed high-resolution min/max/rms waveform measurement for granular zoom
        let windowBins = try #require(
            await BGMLevel.measureWaveform(of: movie, start: 0.25, end: 0.75, columns: 120))
        #expect(windowBins.count == 120)
        #expect(windowBins.allSatisfy { $0.min < 0 && $0.max > 0 && $0.rms > 0.2 })

        model.requestWaveformWindow(start: 0.25, end: 0.75, columns: 120)
        try await Self.waitUntil { model.windowWaveform?.bins.count == 120 }
        #expect(model.windowWaveform?.start == 0.25)
        #expect(model.windowWaveform?.end == 0.75)

        // The waveform's resolution doubled (user, 2026-11-20): 2,400 measured columns per
        // window, and the stored levels keep twice as many bins on a long delivery.
        #expect(CropWaveformView.waveformColumns == 2_400)
        #expect(CropWaveformView.waveformColumns == 2 * 1_200)
        let asked = Mutex<[Int]>([])
        model.loadWaveformWindow = { movie, start, end, columns in
            asked.withLock { $0.append(columns) }
            return await BGMLevel.measureWaveform(
                of: movie, start: start, end: end, columns: columns)
        }
        model.requestWaveformWindow(start: 0.25, end: 0.75)
        try await Self.waitUntil { asked.withLock { $0.first } == 2_400 }
        #expect(asked.withLock { $0.first } == 2_400)
        // A two-hour audio track keeps 0.18 s steps instead of 0.36 s.
        let long = fixture.root.appending(path: "long.wav")
        let longFormat = try #require(
            AVAudioFormat(standardFormatWithSampleRate: 8_000, channels: 1))
        let longFrames = AVAudioFrameCount(8_000 * 120)
        let longBuffer = try #require(
            AVAudioPCMBuffer(pcmFormat: longFormat, frameCapacity: longFrames))
        longBuffer.frameLength = longFrames
        let longData = try #require(longBuffer.floatChannelData?[0])
        for i in 0..<Int(longFrames) {
            longData[i] = 0.4 * sin(2 * .pi * 440 * Float(i) / 8_000)
        }
        try AVAudioFile(forWriting: long, settings: longFormat.settings).write(from: longBuffer)
        let longLevels = try #require(await BGMLevel.measureLevels(of: long))
        #expect(longLevels.count == 2_400)
        model.player.replaceCurrentItem(with: nil)
    }

    @Test func aTruncatedFileMeasuresOnlyTheAudioItHoldsWithoutASilentTail() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let tone = fixture.root.appending(path: "tone.wav")
        let format = try #require(
            AVAudioFormat(standardFormatWithSampleRate: 8_000, channels: 1))
        let frames = 8_000 * 90  // 90 s: past the 60 s switch to 8 kHz, so many chunks
        let buffer = try #require(
            AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(frames)))
        buffer.frameLength = AVAudioFrameCount(frames)
        let data = try #require(buffer.floatChannelData?[0])
        for i in 0..<frames { data[i] = 0.5 * sin(2 * .pi * 440 * Float(i) / 8_000) }
        try AVAudioFile(forWriting: tone, settings: format.settings).write(from: buffer)

        // A continuous tone leaves no silent bin, however many chunks the read needed.
        let whole = try #require(
            await BGMLevel.measureWaveform(of: tone, start: 0, end: nil, columns: 1_200))
        #expect(whole.count == 1_200)
        #expect(whole.allSatisfy { $0.rms > 0.2 && $0.min < 0 && $0.max > 0 })

        // The same file cut short: AVFoundation clamps the duration to the bytes it holds, so
        // the half file measures its own span with no silent tail (2026-11-19).
        let cut = fixture.root.appending(path: "cut.wav")
        let bytes = try Data(contentsOf: tone)
        try bytes.prefix(bytes.count / 2).write(to: cut)
        let cutDuration = try await AVURLAsset(url: cut).load(.duration).seconds
        #expect(cutDuration < 90)
        let half = try #require(
            await BGMLevel.measureWaveform(of: cut, start: 0, end: nil, columns: 1_200))
        #expect(half.count == 1_200)
        #expect(half.allSatisfy { $0.rms > 0.2 })
    }

    @Test func theWaveformDefaultsCoverTheWholeMovieAndACancelledReadStops() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "tone.wav")
        let format = try #require(
            AVAudioFormat(standardFormatWithSampleRate: 8_000, channels: 1))
        let buffer = try #require(
            AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 8_000))
        buffer.frameLength = 8_000
        let data = try #require(buffer.floatChannelData?[0])
        for i in 0..<8_000 {
            data[i] = 0.5 * sin(2 * .pi * 440 * Float(i) / 8_000)
        }
        try AVAudioFile(forWriting: movie, settings: format.settings).write(from: buffer)

        // The defaults: the whole movie, 1 200 columns and 20 levels a second.
        #expect(
            await BGMLevel.measureWaveform(of: movie, start: 0, end: nil, columns: 1_200)?.count
                == 1_200)
        #expect(await BGMLevel.measureLevels(of: movie)?.count == 20)
        #expect(await BGMLevel.measureWaveform(of: movie, start: 0, end: nil, columns: 0) == nil)

        // A cancelled read stops instead of finishing the waveform.
        let cancelled = await Task { () -> [BGMLevel.WaveformBin]? in
            withUnsafeCurrentTask { $0?.cancel() }
            return await BGMLevel.measureWaveform(of: movie, start: 0, end: nil, columns: 1_200)
        }.value
        #expect(cancelled == nil)
    }

    @Test func openingAnotherVideoStopsTheOneMeasuredBefore() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: nil)
        let model = VideoBGMModel(library: library, settings: [:])
        model.store = { _ in }
        model.loadLevels = { _ in nil }
        let gate = WaveformGate()
        model.loadWaveformLevels = { _ in await gate.measure() }
        model.open(Self.video("first"))
        model.loadVideoLevels()
        #expect(try await Self.waitFor { await gate.started == 1 })
        model.open(Self.video("second"))
        model.loadVideoLevels()
        // The first video's full-length decode must stop, not finish beside the new one.
        #expect(try await Self.waitFor { await gate.cancelled == 1 })
        #expect(try await Self.waitFor { await gate.started == 2 })
        model.player.replaceCurrentItem(with: nil)
    }

    @Test func aLoopRestartsTheBGMFromItsBeginning() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        let model = VideoBGMModel(library: library, settings: [:])
        model.store = { _ in }
        model.loadLevels = { _ in nil }
        model.open(Self.video("first"))
        model.videoPlaybackChanged(true)
        try await Self.waitUntil { model.player.currentItem != nil }
        model.update(at: 12)
        try await Self.waitUntil { model.player.currentTime().seconds > 0 }

        // A looped video starts over, and so does its BGM.
        model.restartForLoop()
        #expect(model.player.currentTime().seconds < 0.5)
        #expect(model.player.rate > 0)

        // A silenced BGM stays silent through the loop.
        model.stopped = true
        model.restartForLoop()
        #expect(model.player.rate == 0)
        model.player.replaceCurrentItem(with: nil)
    }

    @Test func aClipSequenceRestartsTheBGMWithEachSection() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let folder = try fixture.add(id: "1yurUKp2TIE-midi") {
            $0["url"] = "https://www.youtube.com/watch?v=1yurUKp2TIE"
            $0["source"] = "1yurUKp2TIE"
            $0["audio"] = "bgm.wav"
            $0["timed"] = true
        }
        let format = try #require(AVAudioFormat(standardFormatWithSampleRate: 8000, channels: 1))
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 32000))
        buffer.frameLength = 32000
        try AVAudioFile(forWriting: folder.appending(path: "bgm.wav"), settings: format.settings)
            .write(from: buffer)
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "1yurUKp2TIE-midi")
        let model = VideoBGMModel(library: library, settings: [:])
        model.open(Self.video("clip"))
        model.videoPlaybackChanged(true)
        try await Self.waitUntil { model.player.currentItem != nil }
        // While a sequence plays the BGM does not chase the movie's playhead...
        model.beginSequence()
        #expect(model.sequence)
        model.update(at: 2.5)
        #expect(model.player.currentTime().seconds < 0.5)
        // ...and the order's later sections carry that track on instead of moving it back, so
        // another video's group is heard over the same BGM (user, 2026-11-21).
        let carried = model.player.currentTime().seconds
        model.update(at: 9)
        try await Task.sleep(for: .milliseconds(200))
        #expect(model.player.currentTime().seconds >= carried)
        model.endSequence()
        #expect(!model.sequence)
        model.update(at: 2.5)
        try await Self.waitUntil { abs(model.player.currentTime().seconds - 2.5) < 0.3 }
        model.videoPlaybackChanged(false)
        model.player.replaceCurrentItem(with: nil)
    }

    @Test func theBGMTabSetsAndClearsTheDefault() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: nil)
        var stored: [String?] = []
        library.storeDefault = { stored.append($0) }
        library.reload()
        let track = try #require(library.tracks.first)
        let view = BGMLibraryView(model: library)
        try view.detail(track).inspect().find(button: "デフォルトに設定").tap()
        #expect(library.defaultID == track.id)
        #expect(throws: Never.self) {
            try view.inspect().find(viewWithAccessibilityLabel: "デフォルトBGM")
        }
        try view.detail(track).inspect().find(button: "デフォルトを解除").tap()
        #expect(stored == [track.id, nil])
    }

    @Test func compressorControlDefaultsOnAndTogglesPerVideo() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        let model = VideoBGMModel(library: library, settings: [:])
        model.store = { _ in }
        model.loadLevels = { _ in nil }
        let movie = fixture.root.appending(path: "speech.wav")
        let format = try #require(AVAudioFormat(standardFormatWithSampleRate: 8_000, channels: 1))
        let frames = 8_000
        let buffer = try #require(
            AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(frames)))
        buffer.frameLength = AVAudioFrameCount(frames)
        let data = try #require(buffer.floatChannelData?[0])
        for i in 0..<frames {
            data[i] = 0.25 * sin(2 * .pi * 440 * Float(i) / 8_000)
        }
        try AVAudioFile(forWriting: movie, settings: format.settings).write(from: buffer)

        let clip = VideoTranscript(title: "speech", movieURL: movie, transcriptURL: movie, cues: [])
        model.open(clip)
        model.setting.offsetDB = -6
        model.loadVideoLevels()
        try await Self.waitUntil { model.waveformLevels != nil }
        #expect(model.setting.compressorEnabled)
        let compressedVolume = model.volume
        let exportCompressed = try #require(
            model.exportMusic(over: [ExportRange(start: 0, end: 1)]))
        #expect(exportCompressed.compressorEnabled)

        let controls = VideoBGMControls(model: model)
        try controls.inspect().find(viewWithAccessibilityLabel: "BGMコンプレッサー").toggle().tap()
        #expect(!model.setting.compressorEnabled)
        #expect(model.volume > compressedVolume)
        #expect(
            model.exportMusic(over: [ExportRange(start: 0, end: 1)])?.compressorEnabled == false)
        model.player.replaceCurrentItem(with: nil)
    }

    @Test func aJoinedGroupsOtherMovieTakesItsOwnSavedSetting() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        let tracks = BGMLibrary.load(in: fixture.root).tracks
        let track = try #require(tracks.first)
        let ranges = [ExportRange(start: 3702, end: 3733)]
        // Automatic: the ranges' own levels average into the gain.
        let quiet = VideoBGMModel.music(
            track: track, setting: VideoBGMSetting(), ranges: ranges,
            videoLevels: [Double](repeating: -30, count: 4_000), measuredDuration: nil)
        #expect(quiet.file == track.audioURL)
        #expect(
            abs(
                quiet.gain
                    - BGMLevel.gain(
                        video: -30, bgm: track.loudness ?? BGMLevel.typicalBGMDB,
                        offsetDB: VideoBGMSetting().offsetDB)) < 1e-4)
        // No levels for the movie: typical ones apply instead of no BGM at all.
        let unknown = VideoBGMModel.music(
            track: track, setting: VideoBGMSetting(), ranges: ranges, videoLevels: nil,
            measuredDuration: nil)
        #expect(
            abs(
                unknown.gain
                    - BGMLevel.gain(
                        video: BGMLevel.typicalVideoDB,
                        bgm: track.loudness ?? BGMLevel.typicalBGMDB,
                        offsetDB: VideoBGMSetting().offsetDB)) < 1e-4)
        // Manual: the saved volume, whatever the levels.
        var manual = VideoBGMSetting()
        manual.mode = .manual
        manual.volume = 0.034375
        manual.compressorEnabled = false
        let chosen = VideoBGMModel.music(
            track: track, setting: manual, ranges: ranges, videoLevels: [-30], measuredDuration: nil
        )
        #expect(chosen.gain == 0.034375)
        #expect(!chosen.compressorEnabled)
    }

    @Test func aMoviesBGMSettingIsKeyedByItsRecording() throws {
        let delivery = URL(
            fileURLWithPath:
                "/d/2026-10-19_18-30-18_JST_youtube-t__ULrIUydE-review.mp4")
        #expect(VideoBGMSetting.key(forMovie: delivery) == "youtube-t__ULrIUydE")
        let named = URL(fileURLWithPath: "/d/my-clip.mp4")
        #expect(VideoBGMSetting.key(forMovie: named) == "my-clip.mp4")
    }
}
