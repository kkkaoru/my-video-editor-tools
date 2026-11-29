import AVFoundation
import CaptionRender
import Foundation
import Testing
import TranscriptCore

@testable import TranscriptViewer

/// Debug driver, not a suite member: with `TV_CLIP_JOIN_A`, `TV_CLIP_JOIN_B` and
/// `TV_CLIP_JOIN_OUT` set, it exports the joined clip of movie A's saved group 1 and the group
/// it links in movie B, through the panel's own code path, so the result can be inspected.
/// `TV_CLIP_JOIN_REF` also writes the same join without any captions (the checker's reference)
/// and `TV_CLIP_JOIN_EXPECT` the captions and icons the join has to show, in export time.
/// Unset (every normal run) it is skipped and nothing is written.
@MainActor
struct ClipJoinDriverTests {
    /// The checkout this test was built in, so the app's saved state is read where it lives.
    static var checkout: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["TV_CLIP_JOIN_OUT"] != nil))
    func theLinkedGroupsExportToTheNamedFile() async throws {
        let environment = ProcessInfo.processInfo.environment
        let movieA = URL(fileURLWithPath: try #require(environment["TV_CLIP_JOIN_A"]))
        let movieB = URL(fileURLWithPath: try #require(environment["TV_CLIP_JOIN_B"]))
        let output = URL(fileURLWithPath: try #require(environment["TV_CLIP_JOIN_OUT"]))
        try FileManager.default.createDirectory(
            at: output.deletingLastPathComponent(), withIntermediateDirectories: true)

        // A's saved groups, link included, as opening the movie in the panel reads them.
        let groups = LoopClipFiles.savedGroups(of: movieA)
        let pieces = ExportJoin.pieces(groups: groups, movie: movieA)
        #expect(pieces.map(\.movie) == [movieB, movieA])
        #expect(ExportJoin.joins(pieces, movie: movieA))
        // A's job as the panel builds it: its plan placed as the player shows it, with its
        // nameplate, icons and spans.
        let captionsA = try #require(try DeliveryCaptions.load(movie: movieA))
        let layersA = ExportModel.layers(captionsA)
        var job = ExportJob(
            movie: movieA,
            plan: (try? CaptionPlacement.resolve(
                plan: captionsA.plan, layout: captionsA.layout, faces: captionsA.faces))
                ?? captionsA.plan,
            ranges: [], fill: nil, shadow: nil, speakerFills: [:],
            nameplate: layersA.nameplate, iconless: layersA.iconless, spanIcons: layersA.spanIcons,
            allowBurned: false, output: output)
        // The BGM the panel mixes in: the open movie's own, used for every piece of the join.
        let app = Self.checkout.appending(path: "TranscriptViewer/dist/TranscriptViewer.app")
        let prefs = Bundle(url: app)?.bundleIdentifier.flatMap { UserDefaults(suiteName: $0) }
        let settings = VideoBGMModel.saved(prefs ?? .standard)
        let defaultID = prefs?.string(forKey: BGMLibraryModel.defaultKey)
        let library = BGMLibrary.root(near: app)
        print(
            "library \(library?.path ?? "none") settings \(settings.count) default \(defaultID ?? "none")"
        )
        let open = try #require(pieces.first { $0.movie == movieA })
        job.music = await VideoBGMModel.music(
            for: movieA, ranges: open.ranges, library: library, settings: settings,
            defaultID: defaultID)
        for (index, piece) in pieces.enumerated() {
            print(
                "piece \(index) \(piece.movie.lastPathComponent) music "
                    + "\(job.music?.file.lastPathComponent ?? "none") gain \(job.music?.gain ?? 0)")
        }
        let (fractions, continuation) = AsyncStream.makeStream(
            of: Double.self, bufferingPolicy: .bufferingNewest(1))
        try await ExportModel.join(
            pieces, job: job, output: output, jingle: nil,
            progress: { done, total in
                continuation.yield(total > 0 ? Double(done) / Double(total) : 0)
            }, finish: { continuation.finish() })
        for await value in fractions { print("join progress \(value)") }

        // The result holds both groups minus the crossfade, in one file.
        let seconds = try await AVURLAsset(url: output).load(.duration).seconds
        let expected =
            pieces.reduce(0) { $0 + $1.seconds }
            - pieces.dropFirst().reduce(0) {
                $0 + $1.fadeSeconds
            }
        #expect(abs(seconds - expected) < 0.5)
        print("joined \(output.path(percentEncoded: false)) \(seconds)s expected \(expected)s")

        if let path = environment["TV_CLIP_JOIN_REF"] {
            try await Self.writeReference(pieces, to: URL(fileURLWithPath: path))
            try await Self.checkMusic(
                mixed: output, plain: URL(fileURLWithPath: path), pieces: pieces)
        }
        if let path = environment["TV_CLIP_JOIN_EXPECT"] {
            try Self.writeExpectations(pieces, to: URL(fileURLWithPath: path))
        }
        if environment["TV_CLIP_JOIN_SIDECAR"] != nil {
            // What the panel writes beside the movie: its transcript and the BGM mark.
            var delivery = job
            delivery.ranges = open.ranges.map {
                CaptionExportRange(start: $0.start, end: $0.end)
            }
            try LoopClipFiles.write(
                delivery,
                cues: try TranscriptSRT.cues(
                    contentsOf: DeliveryCaptions.sibling(of: movieA, ".srt")))
            print("sidecars written beside \(output.lastPathComponent)")
        }
    }

    /// The joined export carries each piece's BGM and the reference without BGM does not: the two
    /// audio levels differ wherever a piece mixes music, and match where none does.
    private static func checkMusic(
        mixed: URL, plain: URL, pieces: [ExportJoin.Piece]
    ) async throws {
        let with = try #require(await BGMLevel.measureLevels(of: mixed, binsPerSecond: 5))
        let without = try #require(await BGMLevel.measureLevels(of: plain, binsPerSecond: 5))
        #expect(with.count == without.count)
        var louder = 0
        var silent = 0
        let starts = ExportJoin.starts(pieces: pieces, durations: pieces.map(\.seconds))
        for (index, piece) in pieces.enumerated() {
            let first = Int((starts[index] * 5).rounded())
            let last = min(Int(((starts[index] + piece.seconds) * 5).rounded()), with.count)
            for bin in first..<max(first, last) where bin < without.count {
                let delta = with[bin] - without[bin]
                if delta >= 2 {
                    louder += 1
                    silent += delta >= 20 ? 1 : 0
                }
            }
            print(
                "piece \(index) \(piece.movie.lastPathComponent) at \(starts[index])s "
                    + "\(last - first) bins")
        }
        print("music check louder bins \(louder) of \(with.count) silent-difference \(silent)")
        #expect(louder > 0)
    }

    /// The same pieces with no captions drawn at all, so the checker can tell what the captions
    /// added: the difference between the two files is only the captions and icons.
    private static func writeReference(_ pieces: [ExportJoin.Piece], to output: URL) async throws {
        let folder = output.deletingLastPathComponent()
            .appending(path: ".join-ref-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        var files: [URL] = []
        var durations: [Double] = []
        for (index, piece) in pieces.enumerated() {
            let file = folder.appending(path: String(format: "piece-%03d.mp4", index))
            let report = try await CaptionExport.export(
                movie: piece.movie, plan: nil,
                ranges: piece.ranges.map { CaptionExportRange(start: $0.start, end: $0.end) },
                output: file)
            files.append(file)
            durations.append(report.duration)
        }
        let asset = AVURLAsset(url: files[0])
        let track = try #require(try await asset.loadTracks(withMediaType: .video).first)
        let size = try await track.load(.naturalSize)
        let rate = max(1, Int((try await track.load(.nominalFrameRate)).rounded()))
        let arguments = ExportJoin.arguments(
            pieces: pieces, rendered: files, durations: durations,
            canvas: (Int(size.width.rounded()), Int(size.height.rounded())), rate: rate,
            jingle: nil, output: output)
        let result = await BGMLibraryModel.run(
            ExportModel.ffmpeg, arguments, in: folder,
            environment: ["PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"])
        guard result.status == 0 else {
            throw ExportJoinError.ffmpeg(result.output)
        }
        print("reference \(output.path(percentEncoded: false))")
    }

    /// What the join has to show, in export time: every caption of every piece, every icon
    /// span, and times where nothing is drawn.
    private static func writeExpectations(_ pieces: [ExportJoin.Piece], to output: URL) throws {
        var rate = 30
        var canvas = (width: 1080, height: 1920)
        var captions: [[String: Any]] = []
        var icons: [[String: Any]] = []
        var empty: [[String: Any]] = []
        let starts = ExportJoin.starts(pieces: pieces, durations: pieces.map(\.seconds))
        for (index, piece) in pieces.enumerated() {
            guard let loaded = try? DeliveryCaptions.load(movie: piece.movie) else { continue }
            // Where the captions are drawn, not where the plan first put them: a saved position
            // (above a face, top, bottom) moves them.
            let plan =
                (try? CaptionPlacement.resolve(
                    plan: loaded.plan, layout: loaded.layout, faces: loaded.faces))
                ?? loaded.plan
            rate = plan.rate
            canvas = (plan.width, plan.height)
            let secondsPerFrame = 1 / Double(plan.rate)
            var ranges: [Double] = []
            var start = starts[index]
            for range in piece.ranges {
                ranges.append(start)
                start += range.duration
            }
            let exportTime = { (frame: Int) -> Double? in
                let seconds = Double(frame) * secondsPerFrame
                for (position, range) in piece.ranges.enumerated()
                where range.start <= seconds && seconds < range.end {
                    return ranges[position] + (seconds - range.start)
                }
                return nil
            }
            for title in plan.titles {
                guard let begin = exportTime(title.startFrame),
                    let end = exportTime(title.endFrame - 1), end > begin
                else { continue }
                captions.append([
                    "piece": index, "text": title.text, "speaker": title.speaker ?? "",
                    "exportStart": begin, "exportEnd": end,
                    "sample": (begin + end) / 2,
                ])
            }
            for span in plan.iconSpans ?? [] {
                guard let begin = exportTime(span.startFrame),
                    let end = exportTime(span.endFrame - 1), end > begin
                else { continue }
                icons.append([
                    "piece": index, "speaker": span.speaker,
                    "exportStart": begin, "exportEnd": end, "sample": (begin + end) / 2,
                ])
            }
            // Nothing drawn: a gap between two captions, but only where the movie draws nothing
            // by itself: a nameplate or a title logo is on every frame.
            let spans = plan.titles.compactMap { title -> (start: Double, end: Double)? in
                guard let begin = exportTime(title.startFrame),
                    let end = exportTime(title.endFrame - 1)
                else { return nil }
                return (begin, end)
            }.sorted { $0.start < $1.start }
            let bare = loaded.nameplate == nil && plan.logo == nil
            for (before, after) in zip(spans, spans.dropFirst())
            where after.start - before.end > 0.3 && bare {
                let free = (before.end + after.start) / 2
                empty.append(["piece": index, "sample": free])
            }
        }
        let document: [String: Any] = [
            "rate": rate, "width": canvas.width, "height": canvas.height,
            "captions": captions, "icons": icons, "empty": empty,
            "pieces": pieces.map { ["movie": $0.movie.lastPathComponent, "seconds": $0.seconds] },
        ]
        let data = try JSONSerialization.data(withJSONObject: document, options: [.prettyPrinted])
        try data.write(to: output)
        print(
            "expectations \(output.lastPathComponent): \(captions.count) captions,"
                + " \(icons.count) icons, \(empty.count) empty")
    }
}
