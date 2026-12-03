import AppKit
import Foundation
import Testing

@testable import TranscriptCore
@testable import TranscriptViewer

/// The sound-effect library, a section's placed sounds, a group's own BGM and the link rule that
/// makes Video A's group play whole: each saved setting must come back from the sidecar, and each
/// number the export uses must be the number the settings asked for.
@Suite("SETests")
struct SETests {
    private func scratchMovie() throws -> URL {
        let folder = try transcriptTestWorkRoot()
            .appending(path: "se-groups-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        return folder.appending(path: "review.mp4")
    }

    private func scratchLibrary() throws -> URL {
        let root = try transcriptTestWorkRoot()
            .appending(path: "se-lib-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let index = """
            {"version":1,"sounds":[
             {"id":"button-decision1","title":"決定","category":"button"},
             {"id":"battle2-slash1","title":"斬撃","category":"battle2"}]}
            """
        try Data(index.utf8).write(to: root.appending(path: "index.json"))
        for id in ["button-decision1", "battle2-slash1"] {
            try Data(id.utf8).write(to: root.appending(path: "\(id).mp3"))
        }
        return root
    }

    @Test func aSectionsSoundsAndItsGroupsBGMSurviveTheSidecar() throws {
        let movie = try scratchMovie()
        defer { try? FileManager.default.removeItem(at: movie.deletingLastPathComponent()) }
        let placed = ClipSound(track: "button-decision1", offset: 1.25, gain: 0.5)
        let later = ClipSound(track: "battle2-slash1", offset: 0.25, gain: 1.5)
        let group = ExportGroup(
            name: "1",
            items: [.range(ExportRange(start: 0, end: 4, sounds: [placed, later]))],
            bgm: GroupBGM(track: "battle2-slash1", volume: 0.35))
        LoopClipFiles.saveGroups([group], for: movie)

        let saved = LoopClipFiles.savedGroups(of: movie)
        #expect(saved.count == 1)
        #expect(saved.first?.ranges.first?.sounds.isEmpty == true)
        #expect(saved.first?.sounds.map(\.track) == [placed.track, later.track])
        #expect(saved.first?.sounds.map(\.at) == [placed.offset, later.offset])
        #expect(saved.first?.sounds.map(\.gain) == [placed.gain, later.gain])
        #expect(saved.first?.bgm == GroupBGM(track: "battle2-slash1", volume: 0.35))
    }

    @Test func aGroupThatSaysNothingAboutItsBedKeepsTheVideos() throws {
        #expect(GroupBGM().isDefault)
        #expect(!GroupBGM(track: "button-decision1").isDefault)
        #expect(!GroupBGM(off: true).isDefault)
        #expect(!GroupBGM(volume: 0).isDefault)
        let movie = try scratchMovie()
        defer { try? FileManager.default.removeItem(at: movie.deletingLastPathComponent()) }
        LoopClipFiles.saveGroups(
            [ExportGroup(name: "1", items: [.range(ExportRange(start: 0, end: 2))])], for: movie)
        #expect(LoopClipFiles.savedGroups(of: movie).first?.bgm.isDefault == true)
    }

    @Test func aPlacedSoundIsClampedToItsOwnRange() {
        #expect(ClipSound(track: "a", offset: -3, gain: 9).offset == 0)
        #expect(ClipSound(track: "a", offset: -3, gain: 9).gain == 2)
        #expect(ClipSound(track: "a", offset: 2, gain: -1).gain == 0)
    }

    @Test func aLinkPlaysTheLinkedGroupsBedAndIgnoresTheOneItSitsIn() throws {
        let a = try scratchMovie()
        let b = try scratchMovie()
        defer {
            try? FileManager.default.removeItem(at: a.deletingLastPathComponent())
            try? FileManager.default.removeItem(at: b.deletingLastPathComponent())
        }
        LoopClipFiles.saveGroups(
            [
                ExportGroup(
                    name: "2", items: [.range(ExportRange(start: 5, end: 8))],
                    bgmFadeSeconds: 0.8, bgm: GroupBGM(track: "battle2-slash1", volume: 0.2))
            ], for: a)
        let bGroup = ExportGroup(
            name: "1", items: [.link(LinkedGroup(movie: a, group: "2"))],
            bgm: GroupBGM(track: "button-decision1", off: true, volume: 0.9))
        let pieces = ExportJoin.pieces(groups: [bGroup], movie: b)
        #expect(pieces.count == 1)
        #expect(pieces.first?.bgm == GroupBGM(track: "battle2-slash1", volume: 0.2))
        #expect(pieces.first?.bgmFade == 0.8)
        #expect(pieces.first?.movie == a)
        #expect(pieces.first?.ranges.map(\.start) == [5])
    }

    @Test func placementsFollowTheJoinedClockAndDropWhatFellPastTheSection() throws {
        let root = try scratchLibrary()
        defer { try? FileManager.default.removeItem(at: root) }
        let sounds = SELibrary.load(in: root).sounds
        let piece = ExportJoin.Piece(
            movie: root,
            ranges: [
                ExportRange(
                    start: 0, end: 2,
                    sounds: [
                        ClipSound(track: sounds[0].id, offset: 0.5, gain: 0.4),
                        ClipSound(track: sounds[1].id, offset: 9, gain: 1),
                    ])
            ], transition: nil, fadeSeconds: 0)
        let placements = SEExport.placements(pieces: [piece], starts: [10], root: root)
        #expect(
            placements == [
                SEExport.Placement(file: sounds[0].audioURL, seconds: 10.5, gain: 0.4)
            ])
    }

    @Test func theMixKeepsThePictureAndDelaysTheSound() throws {
        let root = try scratchLibrary()
        defer { try? FileManager.default.removeItem(at: root) }
        let sound = SELibrary.load(in: root).sounds[0]
        let args = SEExport.arguments(
            movie: URL(fileURLWithPath: "/m/movie.mp4"),
            placements: [SEExport.Placement(file: sound.audioURL, seconds: 1.25, gain: 0.5)],
            output: URL(fileURLWithPath: "/m/out.mp4"))
        let filters = args[args.firstIndex(of: "-filter_complex").map { $0 + 1 } ?? 0]
        #expect(args.contains("copy"))
        #expect(args.contains("0:v"))
        #expect(filters.contains("adelay=1250|1250"))
        #expect(filters.contains("volume=0.500"))
        #expect(filters.contains("amix=inputs=2"))
    }

    @Test @MainActor func theClippingWaveformOpensAt512x() {
        #expect(ExportModel.defaultWaveformZoom == 512)
        #expect(ExportModel().waveformZoom == 512)
    }

    @Test func aMouseScrubGetsFinerWithTheZoomAndStaysInsideTheMovie() {
        let coarse = WaveformScrub.stepPerPixel(width: 1_200, zoom: 1, duration: 600)
        let fine = WaveformScrub.stepPerPixel(width: 1_200, zoom: 512, duration: 600)
        #expect(fine < coarse / 500)
        #expect(
            WaveformScrub.seconds(
                x: 0, width: 1_200, windowStart: 0.5, span: 0.5, duration: 100) == 50)
        #expect(
            WaveformScrub.seconds(
                x: 1_200, width: 1_200, windowStart: 0.5, span: 0.5, duration: 100) == 100)
        #expect(
            WaveformScrub.nudged(100, byPixels: 99, width: 1_200, zoom: 512, duration: 100) == 100)
        #expect(WaveformScrub.nudged(0, byPixels: -99, width: 1_200, zoom: 512, duration: 100) == 0)
    }

    /// The group's SE row places sounds on the group's waveform, including a second past any
    /// cut interval, takes a level and removes one (user, 2026-11-30).
    @Test @MainActor func theSoundWindowStaysInFrontOfTheVideo() {
        let parent = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 800, height: 600),
            styleMask: [.titled], backing: .buffered, defer: false)
        let model = ExportModel()
        SoundEffectWindow.open(
            model: model, sounds: [], duration: 12, movie: nil, parent: parent)
        #expect(SoundEffectWindow.isInFront(of: parent))
        SoundEffectWindow.close()
    }

    @Test @MainActor func aSoundGoesInAtTheTypedSecondOnTheGroupWaveform() throws {
        let movie = try scratchMovie()
        defer { try? FileManager.default.removeItem(at: movie.deletingLastPathComponent()) }
        let model = ExportModel()
        model.open(movie)
        model.markStart(at: 0)
        model.markEnd(at: 4)
        model.addGroupSound("button-decision1", at: 1.75)
        model.addGroupSound("button-decision1", at: 99)
        let saved = try #require(LoopClipFiles.savedGroups(of: movie).first)
        #expect(saved.sounds.map(\.at) == [1.75, 99])
        #expect(saved.ranges.first?.sounds.isEmpty == true)
        let placed = try #require(saved.sounds.first)
        model.setGroupSoundGain(9, sound: placed.id)
        #expect(LoopClipFiles.savedGroups(of: movie).first?.sounds.first?.gain == 2)
        model.setGroupSoundAt(-5, sound: placed.id)
        #expect(LoopClipFiles.savedGroups(of: movie).first?.sounds.first?.at == 0)
        model.removeGroupSound(placed.id)
        #expect(LoopClipFiles.savedGroups(of: movie).first?.sounds.map(\.at) == [99])
    }

    private func track(_ id: String) -> BGMTrack {
        let url = URL(fileURLWithPath: "/lib/\(id).m4a")
        return BGMTrack(
            id: id, title: id, channel: "", channelURL: nil, pageURL: url, audioURL: url,
            thumbnailURL: url, duration: nil, loops: false, loudness: nil, timed: false)
    }

    /// Playback schedules exactly what the export mixes: the sidecar's placement on the order's
    /// clock, so a section's sound is heard where it was saved.
    @Test func playbackSchedulesTheSidecarsSoundsOnTheOrdersClock() throws {
        let root = try scratchLibrary()
        defer { try? FileManager.default.removeItem(at: root) }
        let sound = SELibrary.load(in: root).sounds[0]
        let piece = ExportJoin.Piece(
            movie: root,
            ranges: [
                ExportRange(
                    start: 0, end: 2, sounds: [ClipSound(track: sound.id, offset: 0.5, gain: 0.4)])
            ], transition: nil, fadeSeconds: 0)
        let expected = SEExport.placements(
            pieces: [piece], starts: ExportJoin.bedStarts([piece]), root: root)
        #expect(expected.count == 1)
        #expect(SEExport.playbackPlacements(pieces: [piece], root: root) == expected)
    }

    /// The bed playback plays is the group's own track at the group's level; a group that says
    /// nothing keeps the video's bed, and one that turns its own off plays none.
    @Test func theBedPlaybackPlaysIsTheGroupsOwnTrackAtItsLevel() {
        let library = [track("a"), track("b")]
        let movie = URL(fileURLWithPath: "/m/review.mp4")
        let own = ExportJoin.Piece(
            movie: movie, ranges: [], transition: nil, fadeSeconds: 0,
            bgm: GroupBGM(track: "b", volume: 0.35))
        #expect(GroupBed.track(own, library: library)?.0 == library[1].audioURL)
        // The gain is a Float on its way to the player, so 0.35 comes back a hair under it.
        #expect(abs((GroupBed.track(own, library: library)?.1 ?? -1) - 0.35) < 1e-6)
        let plain = ExportJoin.Piece(
            movie: movie, ranges: [], transition: nil, fadeSeconds: 0,
            bgm: GroupBGM(track: "b"))
        #expect(GroupBed.track(plain, library: library)?.1
            == Double(VideoBGMModel.bedGain(
                for: movie, ranges: [], track: library[1], volume: nil)))
        let off = ExportJoin.Piece(
            movie: movie, ranges: [], transition: nil, fadeSeconds: 0,
            bgm: GroupBGM(track: "b", off: true, volume: 0.4))
        #expect(GroupBed.track(off, library: library) == nil)
        let unknown = ExportJoin.Piece(
            movie: movie, ranges: [], transition: nil, fadeSeconds: 0,
            bgm: GroupBGM(track: "gone", volume: 0.4))
        #expect(GroupBed.track(unknown, library: library) == nil)
        #expect(GroupBed.track(nil, library: library) == nil)
    }

    /// A click, a drop and a drag all resolve to the same source-movie second, clamped to the
    /// movie, and the window names the three steps a person follows (user, 2026-12-01).
    @Test func theSoundTimelineMapsClicksDropsAndDragsToMovieSeconds() {
        #expect(SEPlacement.seconds(fraction: 0.25, duration: 8) == 2)
        #expect(SEPlacement.seconds(fraction: 3, duration: 8) == 8)
        #expect(SEPlacement.seconds(fraction: -1, duration: 8) == 0)
        #expect(SEPlacement.seconds(fraction: 0.5, duration: 0) == 0)
        #expect(SEPlacement.fraction(seconds: 4, duration: 8) == 0.5)
        #expect(SEPlacement.fraction(seconds: 12, duration: 8) == 1)
        #expect(SEPlacement.moved(seconds: 2, points: 0.5, width: 1, duration: 8) == 6)
        #expect(SEPlacement.moved(seconds: 2, points: -1, width: 1, duration: 8) == 0)
        #expect(SEPlacement.steps.count == 3)
    }

    /// Dragging a mark rewrites the saved second on the group's own sound and keeps its level,
    /// and removing it leaves the group with nothing placed (user, 2026-12-01).
    @Test @MainActor func aDraggedMarkMovesThatGroupsSound() throws {
        let movie = try scratchMovie()
        defer { try? FileManager.default.removeItem(at: movie.deletingLastPathComponent()) }
        let model = ExportModel()
        model.open(movie)
        model.markStart(at: 0)
        model.markEnd(at: 4)
        model.addGroupSound("button-decision1", at: 1.0, gain: 0.4)
        let placed = try #require(model.groupSounds.first)
        model.setGroupSoundAt(
            SEPlacement.moved(
                seconds: placed.at, points: 0.25, width: 1, duration: 4),
            sound: placed.id)
        let saved = LoopClipFiles.savedGroups(of: movie).first?.sounds ?? []
        #expect(saved.map(\.at) == [2.0])
        #expect(saved.map(\.gain) == [0.4])
        model.removeGroupSound(placed.id)
        #expect(LoopClipFiles.savedGroups(of: movie).first?.sounds.isEmpty == true)
    }

    /// The Viewer's own check window reports how many items it measured and how many failed, so
    /// the user reads one line instead of scanning the list.
    @Test @MainActor func theCheckWindowCountsItsFailures() {
        #expect(ViewerCheckModel.summary([]) == "未実行")
        let passing = [ViewerCheck(name: "zoom", ok: true, detail: "512")]
        #expect(ViewerCheckModel.summary(passing).contains("PASS"))
        let mixed = passing + [ViewerCheck(name: "mix", ok: false, detail: "-91dB")]
        #expect(ViewerCheckModel.summary(mixed).contains("FAIL 1 / 2"))
    }
}
