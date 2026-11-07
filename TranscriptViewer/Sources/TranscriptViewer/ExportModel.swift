import AVFoundation
import AppKit
import CaptionRender
import Foundation
import Observation
import TranscriptCore

/// One range of the open movie to export, in seconds; ranges are joined in list order.
struct ExportRange: Identifiable, Equatable {
    let id: UUID
    var start: Double
    var end: Double

    init(start: Double, end: Double) {
        id = UUID()
        self.start = start
        self.end = end
    }

    var duration: Double { end - start }
    /// Whole milliseconds, for the numeric fields.
    var startMilliseconds: Int {
        get { Int((start * 1000).rounded()) }
        set { start = Double(newValue) / 1000 }
    }
    var endMilliseconds: Int {
        get { Int((end * 1000).rounded()) }
        set { end = Double(newValue) / 1000 }
    }
}

/// What one export writes: the movie's ranges joined in order, with the captions as the viewer
/// shows them (`plan` nil: none).
struct ExportJob: Sendable {
    let movie: URL
    let plan: CaptionPlan?
    var ranges: [CaptionExportRange]
    let fill: CaptionFill?
    let speakerFills: [String: CaptionFill]
    let nameplate: MotionCaptionBitmap?
    let allowBurned: Bool
    let output: URL
    /// A BGM mixed under the movie so it loops with it (`CaptionExport`).
    var music: CaptionExportMusic?
}

/// The files beside a clip exported with BGM, and beside the movie it came from: the movie's
/// ranges, kept so the clip can be made again, the clip's transcript so the library lists it,
/// and the mark that its audio already holds a BGM.
enum LoopClipFiles {
    struct SavedRanges: Codable, Equatable {
        let ranges: [CaptionExportRange]
    }

    static func rangesURL(of movie: URL) -> URL {
        DeliveryCaptions.sibling(of: movie, ".export-ranges.json")
    }

    static func bgmMark(of clip: URL) -> URL { DeliveryCaptions.sibling(of: clip, ".bgm.json") }

    static func holdsBGM(_ clip: URL) -> Bool {
        FileManager.default.fileExists(atPath: bgmMark(of: clip).path(percentEncoded: false))
    }

    /// The movie's kept ranges; none when there are none or they cannot be read.
    static func savedRanges(of movie: URL) -> [ExportRange] {
        guard let data = try? Data(contentsOf: rangesURL(of: movie)),
            let saved = try? JSONDecoder().decode(SavedRanges.self, from: data)
        else { return [] }
        return saved.ranges.map { ExportRange(start: $0.start, end: $0.end) }
    }

    /// The cues the ranges show, on the clip's clock; a cue across a range's edge is cut there. A
    /// cue with less than half inside is left out: only its display's end falls there, not its
    /// speech (user, 2026-11-08).
    /// shortcut: cues hold no word times, so half stands in for "speech inside"; a range well
    /// inside one long cue loses it. Read the plan's onsets if clip transcripts come to matter.
    static func transcript(_ cues: [TranscriptCue], ranges: [CaptionExportRange]) -> String {
        var blocks: [String] = []
        var offset = 0.0
        for range in ranges {
            for cue in cues {
                let start = max(cue.startSeconds, range.start) - range.start + offset
                let end = min(cue.endSeconds, range.end) - range.start + offset
                guard end - start >= (cue.endSeconds - cue.startSeconds) / 2, end > start
                else { continue }
                blocks.append(
                    "\(blocks.count + 1)\n\(stamp(start)) --> \(stamp(end))\n\(cue.text)\n")
            }
            offset += range.end - range.start
        }
        return blocks.joined(separator: "\n")
    }

    static func stamp(_ seconds: Double) -> String {
        let total = Int((seconds * 1000).rounded())
        return String(
            format: "%02d:%02d:%02d,%03d", total / 3_600_000, total / 60000 % 60,
            total / 1000 % 60, total % 1000)
    }

    /// Where a clip of `movie` goes so the library lists it, as a folder of its own beside the
    /// recording's; the first free `-loop-<start second>` name. Nil unless `movie` lies in a
    /// folder named `recordingID`.
    static func output(movie: URL, recordingID: String, start: Double) -> URL? {
        var folder = movie.deletingLastPathComponent()
        while folder.lastPathComponent != recordingID {
            guard folder.pathComponents.count > 1 else { return nil }
            folder = folder.deletingLastPathComponent()
        }
        let stem = movie.deletingPathExtension().lastPathComponent
        guard stem.hasSuffix("-review") else { return nil }
        let base = "\(recordingID)-loop-\(Int(start))"
        for attempt in 1... {
            let label = attempt == 1 ? base : "\(base)-\(attempt)"
            let place = folder.deletingLastPathComponent().appending(path: label)
            if !FileManager.default.fileExists(atPath: place.path(percentEncoded: false)) {
                let name = stem.replacing(recordingID, with: label)
                return place.appending(path: "delivery").appending(path: name + ".mp4")
            }
        }
        return nil
    }

    /// Writes the clip's files once it exists.
    static func write(_ job: ExportJob, cues: [TranscriptCue]) throws {
        let mark = try JSONEncoder().encode(["file": job.music?.file.lastPathComponent ?? ""])
        try mark.write(to: bgmMark(of: job.output), options: .atomic)
        try Data(transcript(cues, ranges: job.ranges).utf8).write(
            to: DeliveryCaptions.sibling(of: job.output, ".srt"), options: .atomic)
        try JSONEncoder().encode(SavedRanges(ranges: job.ranges)).write(
            to: rangesURL(of: job.movie), options: .atomic)
    }
}

/// Free and total bytes of the volume holding a folder, and whether it is the startup volume.
struct VolumeSpace: Equatable, Sendable {
    let available: Int64
    let total: Int64
    let isStartup: Bool
}

/// The ranges chosen for export of the open movie, and the export itself: estimated against
/// the destination's free space, reported as it runs, cancellable, and shown in Finder after.
@MainActor @Observable
final class ExportModel {
    typealias Exporter =
        @Sendable (ExportJob, @escaping @Sendable (Int, Int) -> Void) async throws -> Void
    /// The startup volume keeps 30 GiB or 5 % of its size free, whichever is larger.
    nonisolated static let startupFloor: Int64 = 30 << 30
    nonisolated static let startupFloorFraction = 0.05
    /// Output size per source byte of the same length, with headroom for re-encoding.
    nonisolated static let sizeMargin = 1.25

    var ranges: [ExportRange] = []
    /// Where the next range starts, once marked.
    var pendingStart: Double?
    /// Burns the captions again into a movie that already has them (chosen explicitly).
    var allowsBurned = false
    /// Mixes the video's BGM into the export so that the export loops with it.
    var includesBGM = false
    private(set) var movie: URL?
    private(set) var progress: Double?
    private(set) var status: String?
    private(set) var finished: URL?
    @ObservationIgnored private(set) var task: Task<Void, Never>?
    @ObservationIgnored private let exporter: Exporter
    @ObservationIgnored private let space: @Sendable (URL) throws -> VolumeSpace
    /// Shows a finished export in Finder.
    @ObservationIgnored var workspace = NSWorkspace.shared

    init(
        exporter: @escaping Exporter = ExportModel.run,
        space: @escaping @Sendable (URL) throws -> VolumeSpace = ExportModel.volumeSpace
    ) {
        self.exporter = exporter
        self.space = space
    }

    var isExporting: Bool { progress != nil }
    var duration: Double { ranges.reduce(0) { $0 + $1.duration } }

    /// Another movie starts with no ranges; a running export carries on.
    func open(_ movie: URL?) {
        guard movie != self.movie else { return }
        self.movie = movie
        ranges = movie.map(LoopClipFiles.savedRanges) ?? []
        includesBGM = !ranges.isEmpty
        pendingStart = nil
        allowsBurned = false
        if !isExporting {
            status = nil
            finished = nil
        }
    }

    func markStart(at seconds: Double) { pendingStart = max(0, seconds) }

    /// Adds the range from the marked start to `seconds` (either way round).
    func markEnd(at seconds: Double) {
        guard let start = pendingStart, seconds != start else { return }
        ranges.append(ExportRange(start: min(start, seconds), end: max(start, seconds)))
        pendingStart = nil
    }

    func add(_ clip: ClipPoint) {
        ranges += clip.ranges.map { ExportRange(start: $0.start, end: $0.end) }
    }

    func move(from source: IndexSet, to destination: Int) {
        ranges.move(fromOffsets: source, toOffset: destination)
    }

    func remove(_ range: ExportRange) { ranges.removeAll { $0.id == range.id } }

    /// The ranges as a clip, to preview them with the clips' playback.
    func preview(_ chosen: [ExportRange]) -> ClipPoint {
        ClipPoint(
            id: "export", kind: "export", duration: chosen.reduce(0) { $0 + $1.duration },
            ranges: chosen.map { ClipRange(start: $0.start, end: $0.end) }, title: "書き出し範囲",
            summary: "")
    }

    /// Why the ranges cannot be exported with these captions now; nil when they can.
    func problem(captions: CaptionsModel) -> String? {
        if isExporting { return "書き出し中です" }
        if movie == nil { return "動画が開かれていません" }
        if ranges.isEmpty { return "書き出す範囲がありません" }
        if ranges.contains(where: { !($0.start >= 0 && $0.start < $0.end) }) {
            return "開始が終了より前でない範囲があります"
        }
        if captions.isShown, captions.captions?.plan.burned == true, !allowsBurned {
            return "この動画には字幕が焼き込み済みです。二重に書き込むなら「二重焼き込みを許可」をオンにしてください"
        }
        return nil
    }

    /// Exports the ranges to `output` with the captions as `captions` shows them.
    func export(
        to output: URL, captions: CaptionsModel, music: CaptionExportMusic? = nil,
        cues: [TranscriptCue] = []
    ) {
        guard problem(captions: captions) == nil, let movie else { return }
        // The plan as the player shows it: placed, without hidden speakers.
        let shown = captions.isShown ? captions.placed : nil
        var job = ExportJob(
            movie: movie, plan: shown,
            ranges: ranges.map { CaptionExportRange(start: $0.start, end: $0.end) },
            fill: captions.fill, speakerFills: captions.speakerFills,
            nameplate: shown == nil ? nil : captions.underlay?.bitmap,
            allowBurned: allowsBurned, output: output, music: music)
        let seconds = duration
        progress = 0
        status = "書き出し中…"
        finished = nil
        task = Task { [exporter, space] in
            do {
                try await Self.checkSpace(job, seconds: seconds, space: space)
                if music != nil {
                    // What is cut at the wrap must be a pause, whatever was marked.
                    job.ranges = try await LoopBoundary.snapped(movie: movie, ranges: job.ranges)
                    ranges = job.ranges.map { ExportRange(start: $0.start, end: $0.end) }
                }
                let job = job
                let (fractions, continuation) = AsyncStream.makeStream(
                    of: Double.self, bufferingPolicy: .bufferingNewest(1))
                async let done: Void = Self.write(job, exporter, continuation)
                for await fraction in fractions { progress = fraction }
                try await done
                if music != nil { try LoopClipFiles.write(job, cues: cues) }
                finished = output
                status = "書き出しました: \(output.lastPathComponent)"
                if music != nil, let check = try? await LoopAudioCheck.measure(output),
                    !check.isClean
                {
                    status! += "（ループの音声に問題: \(check.problems.joined(separator: "; "))）"
                }
                workspace.activateFileViewerSelecting([output])
            } catch is CancellationError {
                status = "書き出しをキャンセルしました"
            } catch {
                status = "書き出せません: \(Self.describe(error))"
            }
            progress = nil
        }
    }

    func cancel() { task?.cancel() }

    /// Our errors' Japanese text; CaptionRender's own description otherwise.
    nonisolated static func describe(_ error: any Error) -> String {
        (error as? LocalizedError)?.errorDescription ?? String(describing: error)
    }

    func revealFinished() {
        if let finished { workspace.activateFileViewerSelecting([finished]) }
    }

    nonisolated static func write(
        _ job: ExportJob, _ exporter: Exporter, _ progress: AsyncStream<Double>.Continuation
    ) async throws {
        defer { progress.finish() }
        try await exporter(job) { done, total in
            progress.yield(total > 0 ? Double(done) / Double(total) : 0)
        }
    }

    /// Refuses an export whose estimated size (the source's bytes per second over the
    /// exported length, with margin) would leave the destination below its floor.
    nonisolated static func checkSpace(
        _ job: ExportJob, seconds: Double, space: @Sendable (URL) throws -> VolumeSpace
    ) async throws {
        let length = try await AVURLAsset(url: job.movie).load(.duration).seconds
        guard let source = try job.movie.resourceValues(forKeys: [.fileSizeKey]).fileSize,
            length.isFinite, length > 0
        else { throw ExportSpaceError.unknownLength }
        let estimate = Int64(Double(source) / length * seconds * sizeMargin)
        let volume = try space(job.output.deletingLastPathComponent())
        let floor =
            volume.isStartup
            ? max(startupFloor, Int64(Double(volume.total) * startupFloorFraction)) : 0
        guard volume.available - estimate >= floor else {
            throw ExportSpaceError.insufficient(
                needed: estimate + floor, available: volume.available)
        }
    }

    nonisolated static func volumeSpace(_ folder: URL) throws -> VolumeSpace {
        let values = try folder.resourceValues(forKeys: [
            .volumeAvailableCapacityForImportantUsageKey, .volumeTotalCapacityKey,
            .volumeIsRootFileSystemKey,
        ])
        guard let available = values.volumeAvailableCapacityForImportantUsage,
            let total = values.volumeTotalCapacity, let isStartup = values.volumeIsRootFileSystem
        else { throw ExportSpaceError.unknownVolume }
        return VolumeSpace(available: available, total: Int64(total), isStartup: isStartup)
    }

    /// The real export: `CaptionExport` (no plan: without captions), which never overwrites
    /// `output`.
    nonisolated static func run(
        _ job: ExportJob, progress: @escaping @Sendable (Int, Int) -> Void
    ) async throws {
        _ = try await CaptionExport.export(
            movie: job.movie, plan: job.plan, ranges: job.ranges, fill: job.fill,
            speakerFills: job.speakerFills,
            nameplate: job.nameplate, output: job.output, allowBurned: job.allowBurned,
            music: job.music, progress: progress)
    }
}

enum ExportSpaceError: Error, LocalizedError, Equatable {
    case unknownLength
    case unknownVolume
    case insufficient(needed: Int64, available: Int64)

    var errorDescription: String? {
        switch self {
        case .unknownLength: "動画の長さか大きさを読めません"
        case .unknownVolume: "保存先の空き容量を読めません"
        case .insufficient(let needed, let available):
            "保存先の空き容量が足りません（必要 \(Self.gib(needed))・空き \(Self.gib(available))）"
        }
    }

    static func gib(_ bytes: Int64) -> String {
        String(format: "%.1f GiB", Double(bytes) / Double(1 << 30))
    }
}
