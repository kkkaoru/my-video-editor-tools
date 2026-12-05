import AVFoundation
import AppKit
import Foundation
import TranscriptCore
import Vision

/// Program checks for the sound-effect library, a section's placed sounds, a cut group's own BGM
/// (including a link taking the linked group's bed), and the clipping waveform's 512x default.
/// Each prints one PASS/FAIL line and the exit status is non-zero when any of them fails, so a
/// regression is measured instead of remembered.
extension SelfCheck {
    /// `--self-check-se [ROOT]`: the sound-effect checks, with the library root. A missing library
    /// is reported as a failure by the check rather than skipped, so the command never looks like
    /// it passed by doing nothing.
    static func seRequest(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-se") else { return nil }
        let given = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        if !given.isEmpty { return URL(fileURLWithPath: given, isDirectory: true) }
        return seRoot()
    }

    /// The library the sound-effect checks use: the app's own lookup, else this checkout's.
    static func seRoot() -> URL? {
        SELibrary.root(near: Bundle.main.bundleURL)
            ?? checkoutEdits()?.appending(path: SELibrary.folderName, directoryHint: .isDirectory)
    }

    /// This checkout's `edits` folder, found by walking up from the running binary and from the
    /// working directory: a `swift build` binary sits inside the checkout, and the app's own
    /// lookup needs a bundle layout the debug binary does not have.
    static func checkoutEdits() -> URL? {
        var candidates: [URL] = [URL(fileURLWithPath: FileManager.default.currentDirectoryPath)]
        var folder = Bundle.main.bundleURL
        for _ in 0..<6 {
            candidates.append(folder)
            folder = folder.deletingLastPathComponent()
        }
        for candidate in candidates {
            let edits = candidate.appending(path: "edits", directoryHint: .isDirectory)
            if FileManager.default.fileExists(
                atPath: edits.appending(path: SELibrary.folderName).path(percentEncoded: false))
            {
                return edits
            }
        }
        return nil
    }

    /// Runs every sound-effect check: the registered library, a section's saved placements, a
    /// group's own BGM, a link taking the linked group's bed, a mixed movie's measured audio, and
    /// the waveform's default zoom.
    /// `report` receives every line as well, so the Viewer's own check window shows the same
    /// measured PASS/FAIL items the command prints (user, 2026-11-29).
    static func seCheck(
        root: URL, report external: ((String, Bool, String) -> Void)? = nil
    ) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        func report(_ name: String, _ ok: Bool, _ detail: String) {
            if !ok { failures += 1 }
            print("self-check-se \(ok ? "PASS" : "FAIL") \(name) \(detail)")
            external?(name, ok, detail)
        }
        let (sounds, issues) = SELibrary.load(in: root)
        report(
            "library", !sounds.isEmpty && issues.isEmpty,
            "root=\(root.path(percentEncoded: false)) sounds=\(sounds.count) issues=\(issues.count)"
        )
        let categories = SELibrary.categories(sounds)
        report(
            "categories", Set(categories).isSuperset(of: ["battle", "anime", "button"]),
            "categories=\(categories.joined(separator: ","))")

        // Every registered sound must be a file that decodes, not a name in an index.
        var undecodable: [String] = []
        for sound in sounds.prefix(12) {
            let asset = AVURLAsset(url: sound.audioURL)
            let seconds = (try? await asset.load(.duration).seconds) ?? 0
            if !(seconds > 0) { undecodable.append(sound.id) }
        }
        report("audio", undecodable.isEmpty, "decoded=\(min(12, sounds.count)) bad=\(undecodable)")

        guard let work = scratchFolder() else {
            report("scratch", false, "no checkout edits folder")
            print("self-check-se FAIL failures=\(failures + 1)")
            return 1
        }
        defer { try? FileManager.default.removeItem(at: work) }

        // A section's placements and its group's BGM must come back from the sidecar unchanged.
        let movie = work.appending(path: "self-check-se-review.mp4")
        let placed = ClipSound(
            track: sounds.first?.id ?? "button-decision1", offset: 1.25, gain: 0.5)
        let second = ClipSound(
            track: sounds.last?.id ?? "button-decision2", offset: 0.0, gain: 1.0)
        let group = ExportGroup(
            name: "1",
            items: [
                .range(
                    ExportRange(start: 0, end: 3, bgmMuted: false, sounds: [placed, second]))
            ],
            bgm: GroupBGM(track: "button-decision1", volume: 0.25))
        LoopClipFiles.saveGroups([group], for: movie)
        let readBack = LoopClipFiles.savedGroups(of: movie).first
        let readSounds = readBack?.sounds ?? []
        if let preview = sounds.first {
            report(
                "preview", SEPreview.canStart(preview.audioURL),
                "file=\(preview.audioURL.lastPathComponent)")
        } else {
            report("preview", false, "no sound")
        }
        let video = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 640, height: 480),
            styleMask: [.titled], backing: .buffered, defer: false)
        SoundEffectWindow.open(
            model: ExportModel(), sounds: sounds, duration: 8, movie: movie, parent: video)
        report(
            "window-front", SoundEffectWindow.isInFront(of: video),
            "level=floating child=\(SoundEffectWindow.isInFront(of: video))")
        SoundEffectWindow.close()

        // The SE surface edits one video: opening it for another movie retargets the same window
        // and title, so a placement cannot land on the movie that was open before
        // (user, 2026-12-01).
        let otherMovie = work.appending(path: "self-check-se-other.mp4")
        SoundEffectWindow.open(
            model: ExportModel(), sounds: sounds, duration: 8, movie: movie, parent: video)
        let firstTitle = SoundEffectWindow.panelTitle ?? "none"
        SoundEffectWindow.open(
            model: ExportModel(), sounds: sounds, duration: 8, movie: otherMovie, parent: video)
        report(
            "window-per-video",
            SoundEffectWindow.movie == otherMovie
                && SoundEffectWindow.panelTitle != firstTitle
                && SoundEffectWindow.panelTitle?.contains(
                    otherMovie.deletingPathExtension().lastPathComponent) == true,
            "movie=\(SoundEffectWindow.movie?.lastPathComponent ?? "none") "
                + "title=\(SoundEffectWindow.panelTitle ?? "none")")
        SoundEffectWindow.close()

        // A click, a drop and a drag all land on the same source-movie second, and the window
        // shows the three steps a person follows (user, 2026-12-01).
        report(
            "placement-steps", SEPlacement.steps.count == 3,
            "steps=\(SEPlacement.steps.joined(separator: "/"))")
        let quarter = SEPlacement.seconds(fraction: 0.25, duration: 8)
        let past = SEPlacement.seconds(fraction: 3, duration: 8)
        let earlier = SEPlacement.seconds(fraction: -1, duration: 8)
        let dragged = SEPlacement.moved(seconds: 2, points: 0.5, width: 1, duration: 8)
        report(
            "placement-seconds",
            quarter == 2 && past == 8 && earlier == 0 && dragged == 6
                && SEPlacement.seconds(fraction: 0.5, duration: 0) == 0,
            "quarter=\(quarter) past=\(past) earlier=\(earlier) dragged=\(dragged)")
        report(
            "group-sounds",
            readSounds.map(\.track) == [placed.track, second.track]
                && readSounds.map(\.at) == [placed.offset, second.offset]
                && readSounds.map(\.gain) == [placed.gain, second.gain]
                && (readBack?.ranges.first?.sounds.isEmpty ?? false),
            "saved=\(readSounds.map { "\($0.track)@\($0.at)x\($0.gain)" })")
        report(
            "group-bgm", readBack?.bgm == group.bgm,
            "track=\(readBack?.bgm.track ?? "none") volume=\(readBack?.bgm.volume ?? -1)")

        // The group's SE row places a sound at the second typed, clamps one typed past the
        // section's end inside it, takes its level, and removes it — each step read back from
        // the sidecar the panel writes (user, 2026-11-30).
        // A name no earlier run used, so no sidecar it left can add sounds to this check's.
        let rowMovie = work.appending(path: "self-check-se-row-\(UUID().uuidString).mp4")
        let rowModel = ExportModel()
        rowModel.open(rowMovie)
        rowModel.markStart(at: 0)
        rowModel.markEnd(at: 4)
        if rowModel.ranges.first != nil, let rowSound = sounds.first {
            rowModel.addGroupSound(rowSound.id, at: 1.75)
            rowModel.addGroupSound(rowSound.id, at: 99)
            let inserted = LoopClipFiles.savedGroups(of: rowMovie).first?.sounds ?? []
            report(
                "se-row-insert", inserted.map(\.at) == [1.75, 99],
                "at=\(inserted.map(\.at))")
            if let placed = inserted.first {
                rowModel.setGroupSoundGain(9, sound: placed.id)
                let leveled = LoopClipFiles.savedGroups(of: rowMovie).first?.sounds
                report(
                    "se-row-gain", leveled?.first?.gain == 2,
                    "gain=\(leveled?.first?.gain ?? -1)")
                // The timeline's drag commits the moved second the same way (user, 2026-12-01).
                rowModel.setGroupSoundAt(3.5, sound: placed.id)
                let moved = LoopClipFiles.savedGroups(of: rowMovie).first?.sounds
                report(
                    "se-row-move", moved?.first?.at == 3.5,
                    "at=\(moved?.first?.at ?? -1)")
                rowModel.removeGroupSound(placed.id)
                let left = LoopClipFiles.savedGroups(of: rowMovie).first?.sounds
                report("se-row-remove", left?.count == 1, "left=\(left?.count ?? -1)")
            }
        } else {
            report("se-row-insert", false, "no range or no sound")
        }

        // Video B links Video A's group: the piece plays A's bed, and B's settings never reach it.
        let other = work.appending(path: "self-check-se-a-review.mp4")
        let aGroup = ExportGroup(
            name: "2", items: [.range(ExportRange(start: 5, end: 8))],
            bgm: GroupBGM(track: "battle-slash1", volume: 0.2))
        LoopClipFiles.saveGroups([aGroup], for: other)
        let bGroup = ExportGroup(
            name: "1",
            items: [.link(LinkedGroup(movie: other, group: "2"))],
            bgm: GroupBGM(track: "button-decision2", off: true, volume: 0.9))
        let pieces = ExportJoin.pieces(groups: [bGroup], movie: movie)
        let linked = pieces.first
        report(
            "link-bgm", linked?.bgm.track == "battle-slash1" && linked?.bgm.off == false,
            "pieces=\(pieces.count) track=\(linked?.bgm.track ?? "none")")
        report(
            "link-ranges", linked?.ranges.map(\.start) == [5.0],
            "ranges=\(linked?.ranges.map(\.start) ?? [])")

        // A placed sound must be audible in the decoded movie, at the second it was placed.
        let mixed = work.appending(path: "self-check-se-mix.mp4")
        let built = await run(
            ffmpegURL,
            [
                "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:r=30:d=3",
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-shortest",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                mixed.path(percentEncoded: false),
            ], in: work)
        guard built == 0, let sound = sounds.first else {
            report("mix", false, "could not write the silent movie status=\(built)")
            print("self-check-se FAIL failures=\(failures + 1)")
            return 1
        }
        let before = await meanVolume(mixed, from: 0.2, seconds: 0.5)
        do {
            try await SEExport.mix(
                into: mixed,
                placements: [SEExport.Placement(file: sound.audioURL, seconds: 1.0, gain: 1.0)],
                ffmpeg: ffmpegURL)
        } catch {
            report("mix", false, "\(error)")
            print("self-check-se FAIL failures=\(failures + 1)")
            return 1
        }
        let during = await meanVolume(mixed, from: 1.0, seconds: 0.6)
        report(
            "mix", during > before + 6,
            "before=\(before)dB during=\(during)dB sound=\(sound.id)")

        // The clipping waveform opens at 512x, not at the whole movie.
        report(
            "waveform-zoom", ExportModel.defaultWaveformZoom == 512,
            "default=\(ExportModel.defaultWaveformZoom)")
        print("self-check-se \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// `--self-check-group-bgm-audio`: a group's own track must be audible in the exported movie
    /// at the level the group asked for, and the movie must go silent when the group turns its bed
    /// off — measured from the written file's audio, not from the settings (user, 2026-11-29).
    static func groupBGMAudioRequested(_ arguments: [String]) -> Bool {
        arguments.contains("--self-check-group-bgm-audio")
    }

    static func groupBGMAudioCheck(
        report external: ((String, Bool, String) -> Void)? = nil
    ) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        func report(_ name: String, _ ok: Bool, _ detail: String) {
            if !ok { failures += 1 }
            print("self-check-group-bgm \(ok ? "PASS" : "FAIL") \(name) \(detail)")
            external?(name, ok, detail)
        }
        guard let work = scratchFolder() else {
            print("self-check-group-bgm FAIL no checkout edits folder")
            return 1
        }
        defer { try? FileManager.default.removeItem(at: work) }
        // A silent 3-second movie: any audio the write carries is the group's bed alone, so a
        // measured level is the bed's and not the footage's.
        let movie = work.appending(path: "self-check-bgm-review.mp4")
        let built = await run(
            ffmpegURL,
            [
                "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:r=30:d=3",
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-shortest",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                movie.path(percentEncoded: false),
            ], in: work)
        guard built == 0 else {
            report("movie", false, "could not write the synthetic movie status=\(built)")
            print("self-check-group-bgm FAIL failures=\(failures + 1)")
            return 1
        }
        guard let root = bgmRoot(),
            let track = BGMLibrary.load(in: root).tracks.first
        else {
            report("library", false, "no BGM library beside the app")
            print("self-check-group-bgm FAIL failures=\(failures + 1)")
            return 1
        }
        let level = 0.5
        let range = ExportRange(start: 0, end: 3)
        LoopClipFiles.saveGroups(
            [
                ExportGroup(
                    name: "1", items: [.range(range)],
                    bgm: GroupBGM(track: track.id, volume: level))
            ], for: movie)
        let playing = await exportLevel(movie: movie, work: work, name: "on")
        report("bgm-on", (playing ?? -100) > -50, "track=\(track.id) level=\(playing ?? -100)dB")
        LoopClipFiles.saveGroups(
            [
                ExportGroup(
                    name: "1", items: [.range(range)],
                    bgm: GroupBGM(track: track.id, off: true, volume: level))
            ], for: movie)
        let silent = await exportLevel(movie: movie, work: work, name: "off")
        report("bgm-off", (silent ?? 0) < -60, "level=\(silent ?? 0)dB")
        print("self-check-group-bgm \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// The mean level of every `window` seconds of the movie between `from` and `to`.
    static func windowLevels(
        _ movie: URL, from: Double, to: Double, window: Double
    ) async -> [Double] {
        var levels: [Double] = []
        var start = from
        while start + window <= to {
            levels.append(await meanVolume(movie, from: start, seconds: window))
            start += window
        }
        return levels
    }

    /// The quietest RMS level of every piece's span in the written clip, in order: a bed that
    /// faded out and back in at every join read as silence at every other segment (user,
    /// 2026-12-02). The export's own fade-in and fade-out sit outside the measured spans.
    nonisolated static func pieceLevels(_ written: URL, pieces: [ExportJoin.Piece]) async
        -> [(index: Int, level: Double)]
    {
        let begins = ExportJoin.bedStarts(pieces)
        let windows = await rmsWindows(written, window: 0.25)
        return pieces.enumerated().compactMap { index, piece in
            let start = begins[index] + 0.4
            let end = begins[index] + piece.seconds - 0.4
            let inside = windows.enumerated()
                .filter { Double($0.offset + 1) * 0.25 > start && Double($0.offset) * 0.25 < end }
                .map { $0.element }
            return inside.min().map { (index, $0) }
        }
    }

    /// The windows at a join that sit `margin` dB under their own segment's median: a fade at a
    /// segment's edge is a hole in the bed (user, 2026-12-02), while the music's own quiet passage
    /// is the music — judging a whole segment named segment 5's own break as a cut (user,
    /// 2026-12-03). A window belongs to the segment its centre falls in, and the group's own first
    /// and last `edge` seconds are not judged. The margin is the fade's own fall: a faded edge
    /// measured -34 dB against its segment's -24 dB median while the break read -63 dB, so a
    /// 20 dB margin names the hole and leaves the music's quieter bars at a join alone.
    nonisolated static func bedDips(
        _ windows: [Double], starts: [Double], lengths: [Double], window: Double = 0.25,
        margin: Double = 20, edge: Double = 1, pieces: [ExportJoin.Piece] = []
    ) -> [(segment: Int, at: Double, level: Double)] {
        var dips: [(segment: Int, at: Double, level: Double)] = []
        for (index, start) in starts.enumerated() where lengths.indices.contains(index) {
            // A segment whose bed is paused, or whose group plays none, is meant to be silent
            // between its own effects: its edges are not a cut (user, 2026-12-03).
            if pieces.indices.contains(index),
                pieces[index].bgm.off || pieces[index].ranges.allSatisfy(\.bgmMuted)
            { continue }
            let end = start + lengths[index]
            let lead = index == 0 ? edge : 0
            let trail = index == lengths.count - 1 ? edge : 0
            let inside = windows.indices.compactMap { slot -> (Double, Double)? in
                let centre = (Double(slot) + 0.5) * window
                guard centre >= start, centre < end else { return nil }
                return (centre, windows[slot])
            }
            let sorted = inside.map(\.1).sorted()
            guard let median = sorted.dropFirst(sorted.count / 2).first, median > -50 else {
                continue
            }
            for (centre, level) in inside where level < median - margin {
                let atJoin =
                    (centre < start + edge && centre >= start + lead)
                    || (centre >= end - edge && centre < end - trail)
                guard atJoin else { continue }
                dips.append((index, centre, level))
            }
        }
        return dips
    }

    /// The segments that should carry the bed but measure as silence: a bed that never resolved,
    /// or one the export faded out at a segment's edge, reads as silence here (user, 2026-12-03).
    /// A segment the group marks off is meant to be silent and is not listed.
    nonisolated static func silentSegments(
        _ measured: [(index: Int, level: Double)], pieces: [ExportJoin.Piece],
        floor: Double = -50
    ) -> [(index: Int, level: Double)] {
        measured.filter { index, level in
            guard pieces.indices.contains(index) else { return false }
            let piece = pieces[index]
            guard !piece.bgm.off, !piece.ranges.allSatisfy(\.bgmMuted) else { return false }
            return level < floor
        }
    }

    /// The RMS level of every `window` seconds of the movie, in order, from one ffmpeg pass: a
    /// separate pass per window spawned hundreds of children and the check stopped halfway
    /// through the clip with no CPU used (user, 2026-12-02). `asetnsamples` is what makes one
    /// frame per window: `astats` with `reset=1` alone resets every frame, so a 6 s clip came back
    /// as 282 windows of ~21 ms and every join was read from the wrong place (user, 2026-12-02).
    nonisolated static func rmsWindows(_ movie: URL, window: Double) async -> [Double] {
        let samples = max(1, Int((window * 48000).rounded()))
        let text = await runCapturing(
            ffmpegURL,
            [
                "-i", movie.path(percentEncoded: false), "-vn",
                "-af",
                "aresample=48000,asetnsamples=n=\(samples),astats=metadata=1:reset=1,"
                    + "ametadata=print:key=lavfi.astats.Overall.RMS_level",
                "-f", "null", "-",
            ])
        return text.split(separator: "\n").compactMap { line in
            guard line.contains("RMS_level="), let field = line.split(separator: "=").last
            else { return nil }
            return Double(field)
        }
    }

    /// One export of the scratch movie through the panel's own write, and the level its audio
    /// measures inside the group's range; `nil` when the write never produced a file.
    static func exportLevel(movie: URL, work: URL, name: String) async -> Double? {
        let model = ExportModel()
        model.open(movie)
        guard let index = model.groups.firstIndex(where: { $0.name == "1" }) else { return nil }
        model.selectGroup(at: index)
        model.highQuality = false
        model.outputs720p = false
        let captions = CaptionsModel()
        captions.open(movie)
        for _ in 0..<40 where captions.captions == nil {
            try? await Task.sleep(for: .milliseconds(100))
        }
        let output = work.appending(path: "self-check-bgm-\(name).mp4")
        try? FileManager.default.removeItem(at: output)
        let music = await VideoBGMModel.music(
            for: movie, ranges: [ExportRange(start: 0, end: 3)])
        model.export(to: output, captions: captions, music: music, cues: [])
        guard model.isExporting else { return nil }
        while model.isExporting { try? await Task.sleep(for: .seconds(1)) }
        guard let written = model.finished else { return nil }
        return await meanVolume(written, from: 0.6, seconds: 1.2)
    }

    /// The BGM library root as this checkout configures it: the app's own lookup first, then the
    /// absolute root `edits/bgm-library.json` names, then the checkout's own folder.
    static func bgmRoot() -> URL? { BGMLibrary.runningRoot() }

    /// A folder for this check's scratch movies, inside the checkout's `edits/work`.
    /// `--self-check-waveform`: the clipping waveform opens at 512x, and a mouse scrub gets finer
    /// as the zoom rises, which is what fine-tuning the position with the mouse means (user,
    /// 2026-11-29).
    static func waveformRequested(_ arguments: [String]) -> Bool {
        arguments.contains("--self-check-waveform")
    }

    static func waveformCheck(
        report external: ((String, Bool, String) -> Void)? = nil
    ) -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        func report(_ name: String, _ ok: Bool, _ detail: String) {
            if !ok { failures += 1 }
            print("self-check-waveform \(ok ? "PASS" : "FAIL") \(name) \(detail)")
            external?(name, ok, detail)
        }
        report(
            "default-zoom", ExportModel.defaultWaveformZoom == 512,
            "zoom=\(ExportModel.defaultWaveformZoom)")
        let width = 1_200.0
        let duration = 600.0
        let coarse = WaveformScrub.stepPerPixel(width: width, zoom: 1, duration: duration)
        let fine = WaveformScrub.stepPerPixel(width: width, zoom: 512, duration: duration)
        report("scrub-precision", fine < coarse / 500, "1x=\(coarse)s 512x=\(fine)s")
        let second = WaveformScrub.seconds(
            x: 600, width: width, windowStart: 0.25, span: 1 / 512, duration: duration)
        let expected = (0.25 + 0.5 / 512) * duration
        report("scrub-position", abs(second - expected) < 1e-9, "x=600 -> \(second)s")
        let clamped = WaveformScrub.nudged(
            duration, byPixels: 500, width: width, zoom: 512, duration: duration)
        report("scrub-clamp", clamped == duration, "end=\(clamped)s")
        // The zoom is set by dragging a slider in the waveform's header again (user, 2026-12-02).
        let position = CropWaveformView.zoomSliderValue(ExportModel.defaultWaveformZoom)
        let back = CropWaveformView.zoomFromSlider(position)
        report(
            "zoom-slider-round-trip", abs(back - ExportModel.defaultWaveformZoom) < 1,
            "512 -> \(String(format: "%.3f", position)) -> \(String(format: "%.1f", back))")
        let later = CropWaveformView.zoomFromSlider(min(position + 0.1, 1))
        let earlier = CropWaveformView.zoomFromSlider(max(position - 0.1, 0))
        report(
            "zoom-slider-drag",
            later > ExportModel.defaultWaveformZoom && earlier < ExportModel.defaultWaveformZoom,
            "\(String(format: "%.1f", earlier))x < 512x < \(String(format: "%.1f", later))x")
        // A section's play button stops at the section's end, and a sequence stops at each
        // space: the time observation lands after `end`, which used to read as a seek away and
        // played straight through the space (user, 2026-12-02).
        SelfCheck.gapStopChecks(report: report)
        print("self-check-waveform \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// The gap stops, measured on the cursor alone: a section's end finishes the section, and a
    /// sequence jumps to the next section instead of playing through the space. Shared by the
    /// waveform check and the window-free one (user, 2026-12-02).
    static func gapStopChecks(report: (String, Bool, String) -> Void) {
        let twoRanges = ClipPoint(
            id: "check", kind: "5-10", duration: 2,
            ranges: [ClipRange(start: 0, end: 1), ClipRange(start: 3, end: 4)],
            title: "check", summary: "check")
        var stopping = ClipCursor(clip: twoRanges, index: 0, repeatMode: .stop)
        _ = stopping.step(at: 0.5)
        let atEnd = stopping.step(at: 1.0)
        let late = stopping.step(at: 1.6)
        let farther = stopping.step(at: 2.6)
        report(
            "gap-stop-section", atEnd == .finish && late == .finish && farther == .finish,
            "at=1.00 \(atEnd) late=1.60 \(late) farther=2.60 \(farther)")
        var running = ClipCursor(clip: twoRanges, index: 0, repeatMode: .next)
        _ = running.step(at: 0.5)
        let jumped = running.step(at: 1.0)
        let stale = running.step(at: 2.0)
        let arrived = running.step(at: 3.1)
        report(
            "gap-stop-sequence",
            jumped == .jump(to: 3) && stale == .jump(to: 3) && arrived == .keep,
            "jump=\(jumped) stale=\(stale) arrived=\(arrived)")
    }

    /// `playbackCheck`: what playback schedules must be the sidecar's placements on the order's
    /// clock, and the bed each piece plays must be its own group's track — a link taking the
    /// linked group's bed, a group that turns its own off playing none. The same numbers the
    /// export writes, measured where playback actually happens (user, 2026-11-29).
    static func playbackCheck(
        report external: ((String, Bool, String) -> Void)? = nil
    ) -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        func report(_ name: String, _ ok: Bool, _ detail: String) {
            if !ok { failures += 1 }
            print("self-check-playback \(ok ? "PASS" : "FAIL") \(name) \(detail)")
            external?(name, ok, detail)
        }
        guard let root = seRoot() else {
            report("library", false, "no sound-effect library")
            print("self-check-playback FAIL failures=\(failures)")
            return 1
        }
        let (sounds, issues) = SELibrary.load(in: root)
        guard issues.isEmpty, let sound = sounds.first else {
            report(
                "library", false,
                "root=\(root.path(percentEncoded: false)) sounds=\(sounds.count)"
                    + " issues=\(issues.count)")
            print("self-check-playback FAIL failures=\(failures)")
            return 1
        }
        // The bed playback plays is the group's own library track at the group's level, so the
        // check resolves against the real BGM library the viewer plays from.
        guard let bgm = bgmRoot(), let bedTrack = BGMLibrary.load(in: bgm).tracks.first else {
            report("bgm-library", false, "no BGM library")
            print("self-check-playback FAIL failures=\(failures)")
            return 1
        }
        let tracks = [bedTrack]

        // A section's placed sound is scheduled `offset` seconds into the piece, at its own gain.
        let placed = ClipSound(track: sound.id, offset: 1.5, gain: 0.4)
        let group = ExportGroup(
            name: "1", items: [.range(ExportRange(start: 0, end: 4, sounds: [placed]))],
            bgm: GroupBGM(track: bedTrack.id, volume: 0.3))
        let movie = URL(fileURLWithPath: "/nonexistent/playback-review.mp4")
        let pieces = ExportJoin.pieces(groups: [group], movie: movie)
        let starts = ExportJoin.bedStarts(pieces)
        let scheduled = SEExport.playbackPlacements(pieces: pieces, root: root)
        let expected = (starts.first ?? 0) + placed.offset
        report(
            "playback-se",
            scheduled.count == 1 && abs((scheduled.first?.seconds ?? -1) - expected) < 1e-9
                && abs((scheduled.first?.gain ?? -1) - placed.gain) < 1e-9,
            "scheduled=\(scheduled.map { "\($0.seconds)@\($0.gain)" }) start=\(expected)")
        // A group's waveform placements, not a cut interval's offsets: one inside a range is
        // scheduled for playback and named in the export mix; one outside the range is kept on
        // the group and heard when the movie itself plays (user, 2026-11-30).
        let inside = GroupSound(track: sound.id, at: 1.5, gain: 0.4)
        let outside = GroupSound(track: sound.id, at: 9, gain: 1)
        let grouped = ExportGroup(
            name: "1", items: [.range(ExportRange(start: 0, end: 4))],
            sounds: [inside, outside])
        let groupedPieces = ExportJoin.pieces(groups: [grouped], movie: movie)
        let groupedScheduled = SEExport.playbackPlacements(pieces: groupedPieces, root: root)
        let groupedArgs = SEExport.arguments(
            movie: movie, placements: groupedScheduled, output: movie)
        report(
            "group-waveform-se",
            groupedScheduled.count == 1
                && abs((groupedScheduled.first?.seconds ?? -1) - inside.at) < 1e-9
                && groupedArgs.contains(sound.audioURL.path(percentEncoded: false)),
            "scheduled=\(groupedScheduled.map(\.seconds))")
        let moviePlaced = SEExport.moviePlacements([inside, outside], from: 0, root: root)
        report(
            "movie-playback-se", moviePlaced.count == 2,
            "count=\(moviePlaced.count)")
        let bed = GroupBed.track(pieces.first, library: tracks)
        report(
            "playback-bed", bed?.0 == bedTrack.audioURL && (bed?.1 ?? -1).matchesBedGain(0.3),
            "track=\(bed?.0.lastPathComponent ?? "none") gain=\(bed?.1 ?? -1)")
        let offGroup = ExportGroup(
            name: "1", items: [.range(ExportRange(start: 0, end: 4))],
            bgm: GroupBGM(track: bedTrack.id, off: true, volume: 0.3))
        let offPiece = ExportJoin.pieces(groups: [offGroup], movie: movie).first
        report(
            "playback-bed-off", GroupBed.track(offPiece, library: tracks) == nil,
            "track=\(GroupBed.track(offPiece, library: tracks)?.0.lastPathComponent ?? "none")")

        // Video B links Video A's group: playback plays A's bed, and B's own setting is ignored.
        guard let work = scratchFolder() else {
            report("scratch", false, "no checkout edits folder")
            print("self-check-playback FAIL failures=\(failures)")
            return failures == 0 ? 0 : 1
        }
        defer { try? FileManager.default.removeItem(at: work) }
        let other = work.appending(path: "playback-review-a.mp4")
        LoopClipFiles.saveGroups(
            [
                ExportGroup(
                    name: "2", items: [.range(ExportRange(start: 0, end: 4))],
                    bgm: GroupBGM(track: bedTrack.id, volume: 0.7))
            ], for: other)
        let linking = ExportGroup(
            name: "1", items: [.link(LinkedGroup(movie: other, group: "2"))],
            bgm: GroupBGM(track: "button-decision2", volume: 0.1))
        let linkedPiece = ExportJoin.pieces(groups: [linking], movie: movie).first
        let linkedBed = GroupBed.track(linkedPiece, library: tracks)
        report(
            "playback-link-bed",
            linkedPiece?.bgm.track == bedTrack.id && (linkedBed?.1 ?? -1).matchesBedGain(0.7),
            "track=\(linkedBed?.0.lastPathComponent ?? "none") gain=\(linkedBed?.1 ?? -1)")
        print("self-check-playback \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    static func scratchFolder() -> URL? {
        guard let edits = checkoutEdits() else { return nil }
        let folder = edits.appending(
            path: "work/self-check-se", directoryHint: .isDirectory)
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        return folder
    }

    /// The mean level ffmpeg measures for `seconds` from `from`, in dBFS; -100 when silent.
    static func meanVolume(_ movie: URL, from: Double, seconds: Double) async -> Double {
        let text = await runCapturing(
            ffmpegURL,
            [
                "-ss", String(format: "%.3f", from), "-t", String(format: "%.3f", seconds),
                "-i", movie.path(percentEncoded: false), "-af", "volumedetect",
                "-f", "null", "-",
            ])
        for line in text.split(separator: "\n") where line.contains("mean_volume:") {
            let parts = line.split(separator: " ")
            if let index = parts.firstIndex(where: { $0.hasPrefix("mean_volume") }),
                parts.indices.contains(index + 1),
                let value = Double(parts[index + 1].replacingOccurrences(of: "dB", with: ""))
            {
                return value
            }
        }
        return -100
    }

    /// `--self-check-se-tab MOVIE`: the group's audio tabs are in the running window, and the SE
    /// tab places sounds on the group, not in a cut-interval picker (user, 2026-11-30).
    static func seTabRequest(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-se-tab") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        return path.isEmpty ? nil : URL(fileURLWithPath: path)
    }

    @MainActor
    static func seTabCheck(movie: URL, session: PlaybackSession) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        // This check places a sound in the movie's own group sidecar. Snapshot it so running a
        // check never edits the user's delivery (user, 2026-12-02: a run had left two sounds in
        // the 11/28 delivery's export-groups.json).
        let sidecar = LoopClipFiles.sidecar(of: movie, ".export-groups.json")
        let originalSidecar = try? Data(contentsOf: sidecar)
        defer {
            if let originalSidecar {
                try? originalSidecar.write(to: sidecar)
            } else {
                try? FileManager.default.removeItem(at: sidecar)
            }
        }
        func report(_ name: String, _ ok: Bool, _ detail: String) {
            if !ok { failures += 1 }
            print("self-check-se-tab \(ok ? "PASS" : "FAIL") \(name) \(detail)")
        }
        session.videos = [
            VideoTranscript(
                title: movie.deletingPathExtension().lastPathComponent, movieURL: movie,
                transcriptURL: movie, cues: [])
        ]
        session.selectedVideoID = movie
        session.openSelection()
        session.detailTab = .export
        let model = session.export
        model.markStart(at: 0)
        model.markEnd(at: 2)
        var window: NSWindow?
        for _ in 0..<60 where window == nil {
            try? await Task.sleep(for: .milliseconds(500))
            window = NSApp.windows.first { $0.isVisible && $0.contentView != nil }
        }
        guard let window else {
            report("window", false, "no window appeared")
            return 2
        }
        // Tall enough that the group's audio row is not clipped out of the accessibility tree.
        window.setContentSize(NSSize(width: 1_400, height: 1_400))
        func labels() -> [String] {
            window.layoutIfNeeded()
            window.contentView?.layoutSubtreeIfNeeded()
            return DebugCapture.report(window).elements.map { "\($0.label)|\($0.value)" }
        }
        // The audio surface, on the tab a person opens to reach its window button.
        model.groupAudioTab = .se
        try? await Task.sleep(for: .milliseconds(600))
        let shown = labels()
        window.setContentSize(NSSize(width: 900, height: 1_400))
        try? await Task.sleep(for: .milliseconds(700))
        let narrowIdentifiers = identifiers(in: window)
        let words = await drawnText(window)
        let entryDrawn = words.contains { $0.contains("効果音") }
        report("se-window-entry", entryDrawn, "drawn=\(entryDrawn) words=\(words.count)")
        // The tab's own button, measured the same way: a control that exists but is not drawn is
        // exactly the failure this check exists to catch (user, 2026-12-01).
        let tabButton = words.contains { $0.contains("効果音ウィンドウ") }
        report("se-window-button", tabButton, "drawn=\(tabButton)")
        print(
            "self-check-se-tab drawn "
                + words.filter { $0.contains("BGM") || $0.contains("効果音") }
                .joined(separator: " | "))
        // The window that button opens: its register controls must be drawn, not merely present.
        // Opening and closing it also forces the layout pass that puts the panel's rows in the
        // accessibility tree, so this runs before the HIG measurement (measured rows=1 before,
        // rows=4 after, 2026-12-01).
        session.showAudioWindow()
        var audioWindow: NSWindow?
        for _ in 0..<20 where audioWindow == nil {
            try? await Task.sleep(for: .milliseconds(300))
            audioWindow = NSApp.windows.first { $0.isVisible && $0.title.contains("効果音") }
        }
        report("se-window-open", audioWindow != nil, "title=\(audioWindow?.title ?? "none")")
        if let audioWindow {
            audioWindow.setContentSize(NSSize(width: 900, height: 700))
            try? await Task.sleep(for: .milliseconds(600))
            let seWords = await drawnText(audioWindow)
            let picker = seWords.contains { $0.contains("効果音を選ぶ") }
            let register = seWords.contains { $0.contains("登録") }
            report(
                "se-window-controls", picker && register, "picker=\(picker) register=\(register)")
            print("self-check-se-tab se-drawn " + seWords.prefix(30).joined(separator: " | "))
            SoundEffectWindow.close()
        }
        // The narrow snapshot is the evidence a person's eye uses: the button drawn inside the pane.
        if let checkout = BGMLibraryModel.checkout {
            _ = try? DebugCapture.capture(
                [window],
                into: checkout.appending(
                    path: "edits/work/se-window-button/shots", directoryHint: .isDirectory))
        }
        let clipped = DebugCapture.report(window).clippedTargets
        report(
            "se-tab-no-clipped", clipped.isEmpty,
            "clipped=\(clipped.count) ["
                + clipped.prefix(4).map { "\($0.role):\($0.label)@\(Int($0.x))+\(Int($0.width))" }
                .joined(separator: " ") + "]")
        print(
            "self-check-se-tab ids \(narrowIdentifiers.sorted().prefix(40).joined(separator: ","))")
        // Apple HIG and WCAG AA, measured on the same window: a control smaller than the mini
        // size, a hit target under 24pt, or a label under the AA contrast is a failure
        // (user, 2026-12-01: 「機械的に判定できるように」).
        // Measured on the window as it stands after the SE window closed: selecting the pane again
        // here rebuilds it and drops its rows out of the tree (measured rows=1, 2026-12-01).
        window.makeKeyAndOrderFront(nil)
        try? await Task.sleep(for: .milliseconds(400))
        let hig = DebugCapture.report(window)
        // Measured on this app's own audio surface. AVKit's player chrome reports its glyph box
        // (play@16x10), not the hit area macOS gives it, so including it would report a failure
        // nobody can fix here.
        // The controls this surface exposes to the accessibility tree. SwiftUI publishes the
        // panel's plain text as drawing, not as nodes, so the interactive controls are what can
        // be measured and what a person can actually hit (measured rows=0 for the text labels,
        // 2026-12-01).
        let audioControls = [
            "この区間をループ", "次の区間へ", "この区間で停止", "グループを選ぶ", "BGM", "効果音",
        ]
        let controls = hig.elements.filter { element in
            element.interactive
                && audioControls.contains { element.label == $0 || element.label.hasPrefix($0) }
        }
        let shortRows = controls.filter { $0.height < 19 }
        report(
            "hig-min-control", controls.count >= 4 && shortRows.isEmpty,
            "controls=\(controls.count) below19=\(shortRows.count) ["
                + shortRows.prefix(5).map { "\($0.label)@\(Int($0.width))x\(Int($0.height))" }
                .joined(separator: " ") + "]")
        // WCAG 2.2 AA 2.5.8: a target is 24x24, or it keeps the spacing exception — no other
        // target within 12pt of its centre — which a wide, short menu button satisfies.
        let exposed = controls
        func crowded(_ element: DebugCapture.Element) -> Bool {
            exposed.contains { other in
                guard other.label != element.label || other.x != element.x else { return false }
                let overlaps =
                    other.x < element.x + element.width && element.x < other.x + other.width
                guard overlaps else { return false }
                let gap = max(
                    other.y - (element.y + element.height), element.y - (other.y + other.height))
                return gap < 12
            }
        }
        let belowTarget = exposed.filter { element in
            !(element.width >= 24 && element.height >= 24) && crowded(element)
        }
        report(
            "wcag-target-24", belowTarget.isEmpty,
            "controls=\(exposed.count) below24Crowded=\(belowTarget.count) ["
                + belowTarget.prefix(5).map { "\($0.label)@\(Int($0.width))x\(Int($0.height))" }
                .joined(separator: " ") + "]")
        let secondary = contrastRatio(.secondaryLabelColor, over: .windowBackgroundColor)
        report(
            "wcag-contrast-text", secondary >= 4.5,
            String(format: "%.2f:1 (AA normal text needs 4.5)", secondary))
        let indicator = contrastRatio(.secondaryLabelColor, over: .windowBackgroundColor)
        report(
            "wcag-contrast-indicator", indicator >= 3.0,
            String(format: "%.2f:1 (AA non-text needs 3.0)", indicator))
        // Tertiary label is 2.19:1 here, below AA for both text and components, so the audio
        // surface must not use it: a source scan keeps that a gate instead of a promise.
        let tertiaryUsers = audioSurfaceTertiaryUsers()
        report(
            "wcag-no-tertiary", tertiaryUsers.isEmpty,
            "files=[\(tertiaryUsers.joined(separator: ","))]")
        // The audio block's height, from the controls that are laid out in it: the wasted height
        // the user's screenshot showed (user, 2026-12-01).
        let top = controls.map(\.y).min() ?? 0
        let bottom = controls.map { $0.y + $0.height }.max() ?? 0
        let span = bottom - top
        report(
            "hig-audio-block-height", controls.count >= 4 && span > 0 && span <= 170,
            "controls=\(controls.count) span=\(Int(span))pt budget=170pt")
        // A registered sound must be drawn on the group waveform and keep the time it was moved
        // to: the drop and the drag both end in these two model calls (user, 2026-12-01).
        // Whole clip in the window, first group selected: the window is 1/waveformZoom of the
        // clip, so at the 512x default a mark at 1.5s sits outside it and nothing draws.
        model.selectGroup(at: 0)
        model.waveformZoom = 1
        model.waveformWindowStart = 0
        try? await Task.sleep(for: .milliseconds(600))
        let library = SelfCheck.seRoot().map { SELibrary.load(in: $0).sounds } ?? []
        if let track = library.first(where: { $0.id == "battle-sword-slash1" }) ?? library.first {
            // The mark's orange rule, counted in the window's own pixels: neither the
            // accessibility tree nor OCR reads a caption-sized title on the waveform at this
            // width (measured marks=0 and drawn=false, 2026-12-01).
            let before = orangePixelCount(window)
            model.addGroupSound(track.id, at: 1.5)
            try? await Task.sleep(for: .milliseconds(900))
            let after = orangePixelCount(window)
            report(
                "se-mark-drawn", after > before + 20,
                "title=\(track.title) orangeBefore=\(before) orangeAfter=\(after)")
            if let placed = model.groupSounds.last {
                model.setGroupSoundAt(3.0, sound: placed.id)
                let kept = model.groupSounds.last { $0.id == placed.id }?.at
                report(
                    "se-mark-retime", kept.map { abs($0 - 3.0) < 0.01 } ?? false,
                    "at=\(kept.map { String(format: "%.2f", $0) } ?? "none")")
            } else {
                report("se-mark-retime", false, "no placed sound")
            }
        } else {
            report("se-mark-drawn", false, "no library sound to place")
        }
        // The handles are draggable again, and a full-size transparent layer over the waveform
        // is what took the mouse from them: the retime the drag makes is measured here, and the
        // layer's return is a gate, because a synthetic mouse event never reaches a SwiftUI
        // gesture (tried window.sendEvent and NSApp.sendEvent, 2026-12-02).
        model.waveformZoom = 1
        model.waveformWindowStart = 0
        model.ranges = [ExportRange(start: 0, end: 2)]
        model.saveGroups()
        try? await Task.sleep(for: .milliseconds(800))
        if let id = model.ranges.first?.id {
            model.setRangeEdge(id, isStart: true, to: 0.5)
            model.setRangeEdge(id, isStart: false, to: 1.5)
            let moved = model.ranges.first { $0.id == id }
            let clamped = { () -> Bool in
                model.setRangeEdge(id, isStart: true, to: 1.5)
                let kept = model.ranges.first { $0.id == id }?.start ?? -1
                model.setRangeEdge(id, isStart: true, to: 0.5)
                return abs(kept - 1.45) < 0.01
            }()
            report(
                "crop-handle-retime",
                abs((moved?.start ?? -1) - 0.5) < 0.01
                    && abs((moved?.end ?? -1) - 1.5) < 0.01 && clamped,
                "start=\(String(format: "%.2f", moved?.start ?? -1))"
                    + " end=\(String(format: "%.2f", moved?.end ?? -1)) clamp=\(clamped)")
        } else {
            report("crop-handle-retime", false, "no range")
        }
        let covered = hitAreaOverWaveform()
        report(
            "crop-handle-hit-area", covered.isEmpty,
            "files=[\(covered.joined(separator: ","))]")
        // A drag cannot be measured here: neither a synthesized NSEvent nor a HID-tap CGEvent moves
        // a SwiftUI gesture in this harness (measured 2026-12-02, range list unchanged), so the
        // retime above and the layer gate are what the check measures.
        print(
            "self-check-se-tab hig "
                + hig.elements.filter(\.interactive).prefix(24).map {
                    "\($0.label)@\(Int($0.width))x\(Int($0.height))"
                }.joined(separator: " | "))
        // The row's 追加・編集… button shares the HStack with this picker but is not exposed to
        // the accessibility tree, so the picker is what the running window measures here; the
        // placement itself is measured by the SE checks and SETests.
        print("self-check-se-tab dump \(shown.joined(separator: " ~ "))")
        print("self-check-se-tab \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// Files that put a full-size transparent layer over the clipping waveform: it takes the
    /// mouse from the start/end handles and makes them undraggable (user, 2026-12-02).
    static func hitAreaOverWaveform() -> [String] {
        let name = "CropWaveformView.swift"
        for root in [
            BGMLibraryModel.checkout, checkoutEdits()?.deletingLastPathComponent(),
            URL(fileURLWithPath: FileManager.default.currentDirectoryPath),
        ].compactMap({ $0 }) {
            let file = root.appending(path: "TranscriptViewer/Sources/TranscriptViewer/\(name)")
            guard let text = try? String(contentsOf: file, encoding: .utf8) else { continue }
            return text.contains("Color.clear") ? [name] : []
        }
        return [name]
    }

    /// Orange pixels in the window's snapshot: the colour a registered sound's mark is drawn in.
    static func orangePixelCount(_ window: NSWindow) -> Int {
        guard let cg = DebugCapture.snapshot(window) else { return 0 }
        let width = cg.width
        let height = cg.height
        var data = [UInt8](repeating: 0, count: width * height * 4)
        guard
            let context = CGContext(
                data: &data, width: width, height: height, bitsPerComponent: 8,
                bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        else { return 0 }
        context.draw(cg, in: CGRect(x: 0, y: 0, width: width, height: height))
        var count = 0
        for index in stride(from: 0, to: data.count, by: 4) {
            let red = Int(data[index])
            let green = Int(data[index + 1])
            let blue = Int(data[index + 2])
            if red > 200 && green > 100 && green < 200 && blue < 100 { count += 1 }
        }
        return count
    }

    /// The audio-surface files that still use the tertiary label, whose contrast is below AA.
    static func audioSurfaceTertiaryUsers() -> [String] {
        let names = ["SoundEffectWindow.swift", "ExportPanel.swift", "CropWaveformView.swift"]
        let roots = [
            BGMLibraryModel.checkout,
            checkoutEdits()?.deletingLastPathComponent(),
            URL(fileURLWithPath: FileManager.default.currentDirectoryPath),
        ].compactMap { $0 }
        for root in roots {
            let folder = root.appending(path: "TranscriptViewer/Sources/TranscriptViewer")
            guard FileManager.default.fileExists(atPath: folder.path) else { continue }
            return names.filter { name in
                guard
                    let text = try? String(
                        contentsOf: folder.appending(path: name), encoding: .utf8)
                else { return true }
                return text.contains("foregroundStyle(.tertiary)")
            }
        }
        // No sources to scan is a failure, not a pass: the gate must not look green by default.
        return names
    }

    /// WCAG 2.x contrast between a label colour and the surface behind it, with the label's own
    /// alpha composited first: the value a person's eye gets, not the colour constant.
    static func contrastRatio(_ foreground: NSColor, over background: NSColor) -> Double {
        func srgb(_ colour: NSColor) -> (r: Double, g: Double, b: Double, a: Double) {
            let resolved = colour.usingColorSpace(.sRGB) ?? .black
            return (
                Double(resolved.redComponent), Double(resolved.greenComponent),
                Double(resolved.blueComponent), Double(resolved.alphaComponent)
            )
        }
        let bg = srgb(background)
        let fg = srgb(foreground)
        let blended = (
            fg.r * fg.a + bg.r * (1 - fg.a), fg.g * fg.a + bg.g * (1 - fg.a),
            fg.b * fg.a + bg.b * (1 - fg.a)
        )
        func luminance(_ c: (r: Double, g: Double, b: Double, a: Double)) -> Double {
            func channel(_ value: Double) -> Double {
                value <= 0.03928 ? value / 12.92 : pow((value + 0.055) / 1.055, 2.4)
            }
            return 0.2126 * channel(c.r) + 0.7152 * channel(c.g) + 0.0722 * channel(c.b)
        }
        let lit = luminance((blended.0, blended.1, blended.2, 1))
        let back = luminance(bg)
        return (max(lit, back) + 0.05) / (min(lit, back) + 0.05)
    }

    /// The words the window draws, read from its own snapshot. SwiftUI does not publish a Button's
    /// title to the accessibility tree here, so the pixels are what a check can measure. The
    /// recognition runs off the main thread: on it, the app's own watchdog reports a stall.
    static func drawnText(_ window: NSWindow) async -> [String] {
        guard let image = DebugCapture.snapshot(window) else { return [] }
        let box = DrawnImage(image: image)
        return await Task.detached(priority: .userInitiated) {
            let request = VNRecognizeTextRequest()
            request.recognitionLevel = .accurate
            request.recognitionLanguages = ["ja-JP", "en-US"]
            try? VNImageRequestHandler(cgImage: box.image).perform([request])
            return (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }
        }.value
    }

    /// A drawn window crossing to the recognition queue; the image cannot change once drawn.
    private struct DrawnImage: @unchecked Sendable { let image: CGImage }

    /// ffmpeg's path as the app runs it.
    static var ffmpegURL: URL { ExportModel.ffmpeg }

    /// The accessibility identifiers the window publishes. SwiftUI keeps a Button's title out of
    /// this tree, so an identifier is what a check can measure instead of a label.
    static func identifiers(in window: NSWindow) -> Set<String> {
        var found: Set<String> = []
        var seen: Set<ObjectIdentifier> = []
        func walk(_ node: NSAccessibilityProtocol) {
            guard found.count < 500 else { return }
            let subviews: [Any] =
                (node as? NSView)?.subviews ?? (node as? NSWindow)?.contentView.map { [$0] } ?? []
            for child in (node.accessibilityChildren() ?? []) + subviews {
                guard let child = child as? NSAccessibilityProtocol,
                    seen.insert(ObjectIdentifier(child)).inserted
                else { continue }
                if let id = child.accessibilityIdentifier(), !id.isEmpty { found.insert(id) }
                walk(child)
            }
        }
        walk(window)
        return found
    }

    static func run(_ tool: URL, _ arguments: [String], in folder: URL) async -> Int32 {
        await BGMLibraryModel.run(
            tool, arguments, in: folder,
            environment: ["PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"]
        ).status
    }

    static func runCapturing(_ tool: URL, _ arguments: [String]) async -> String {
        await BGMLibraryModel.run(
            tool, arguments,
            in: FileManager.default.currentDirectoryPath.isEmpty
                ? URL(fileURLWithPath: "/")
                : URL(fileURLWithPath: FileManager.default.currentDirectoryPath),
            environment: ["PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"]
        ).output
    }
}
