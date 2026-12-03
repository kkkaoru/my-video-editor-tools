import AVFoundation
import CaptionRender
import Foundation
import Testing

@testable import TranscriptViewer

/// The join as it runs for real: two synthetic movies rendered as pieces and joined by ffmpeg
/// with the effect their groups ask for.
struct ExportJoinRenderTests {
    @Test(.timeLimit(.minutes(2)))
    func aFadeJoinsTwoMoviesIntoOneShorterOutput() async throws {
        let folder = try transcriptTestWorkRoot().appending(path: "join-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: folder) } }
        let first = folder.appending(path: "first.mp4")
        let second = folder.appending(path: "second.mp4")
        try await writeMovie(first, seconds: 2)
        try await writeMovie(second, seconds: 2)
        let output = folder.appending(path: "joined.mp4")
        let job = ExportJob(
            movie: first, plan: nil, ranges: [], fill: nil, shadow: nil, speakerFills: [:],
            nameplate: nil, allowBurned: false, output: output)
        let pieces = [
            ExportJoin.Piece(
                movie: first, ranges: [ExportRange(start: 0, end: 2)], transition: nil,
                fadeSeconds: 0.5),
            ExportJoin.Piece(
                movie: second, ranges: [ExportRange(start: 0, end: 2)], transition: .fade,
                fadeSeconds: 0.5),
        ]
        let (fractions, continuation) = AsyncStream.makeStream(
            of: Double.self, bufferingPolicy: .bufferingNewest(1))
        try await ExportModel.join(
            pieces, job: job, output: output, jingle: nil,
            progress: { done, total in
                continuation.yield(total > 0 ? Double(done) / Double(total) : 0)
            }, finish: { continuation.finish() })
        var last: Double = 0
        for await value in fractions { last = value }
        #expect(last == 1)
        let asset = AVURLAsset(url: output)
        // 2 s + 2 s with a 0.5 s crossfade, one picture and one sound track.
        #expect(abs(try await asset.load(.duration).seconds - 3.5) < 0.2)
        #expect(try await asset.loadTracks(withMediaType: .video).count == 1)
        #expect(try await asset.loadTracks(withMediaType: .audio).count == 1)
        // The staging folder went with the join.
        let leftovers = try FileManager.default.contentsOfDirectory(
            atPath: folder.path(percentEncoded: false)
        )
        .filter { $0.hasPrefix(".join-") }
        #expect(leftovers.isEmpty)
    }

    /// The export applies the group's own settings: a range's own animation and a movie dropped
    /// between the ranges both reach the written file (user, 2026-11-20, goals 6-8).
    @Test(.timeLimit(.minutes(2)))
    func aRangesOwnTransitionAndADroppedMovieReachTheOutput() async throws {
        let folder = try transcriptTestWorkRoot().appending(path: "join-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: folder) } }
        let first = folder.appending(path: "first.mp4")
        let dropped = folder.appending(path: "dropped.mp4")
        try await writeMovie(first, seconds: 2)
        try await writeMovie(dropped, seconds: 2)
        let group = ExportGroup(
            name: "1",
            items: [
                .range(ExportRange(start: 0, end: 2)),
                .movie(InsertedMovie(url: dropped, duration: 2)),
                .range(ExportRange(start: 0, end: 2, transition: .fade, fadeSeconds: 0.5)),
            ])
        let pieces = ExportJoin.pieces(groups: [group], movie: first)
        #expect(pieces.map(\.movie) == [first, dropped, first])
        #expect(ExportJoin.joins(pieces, movie: first))
        let output = folder.appending(path: "joined.mp4")
        let job = ExportJob(
            movie: first, plan: nil, ranges: [], fill: nil, shadow: nil, speakerFills: [:],
            nameplate: nil, allowBurned: false, output: output)
        try await ExportModel.join(
            pieces, job: job, output: output, jingle: nil, progress: { _, _ in }, finish: {})
        let asset = AVURLAsset(url: output)
        // 2 s + 2 s + 2 s, the last range fading in over 0.5 s.
        #expect(abs(try await asset.load(.duration).seconds - 5.5) < 0.25)
        #expect(try await asset.loadTracks(withMediaType: .video).count == 1)
    }

    /// The joined movie keeps the open movie's BGM for every piece, other movies' footage
    /// included (user, 2026-11-21): the second half carries the same 1 kHz track, and the track
    /// another movie's own setting would pick is absent.
    @Test(.timeLimit(.minutes(2)))
    func everyPieceCarriesTheOpenMoviesBGM() async throws {
        let folder = try transcriptTestWorkRoot().appending(path: "join-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: folder) } }
        let first = folder.appending(path: "first.mp4")
        let second = folder.appending(path: "second.mp4")
        try await writeMovie(first, seconds: 2)
        try await writeMovie(second, seconds: 2)
        let track = folder.appending(path: "bgm.wav")
        try await Self.writeTone(track, hertz: 1000, seconds: 12)
        let output = folder.appending(path: "joined.mp4")
        var job = ExportJob(
            movie: first, plan: nil, ranges: [], fill: nil, shadow: nil, speakerFills: [:],
            nameplate: nil, allowBurned: false, output: output)
        job.music = CaptionExportMusic(file: track, gain: 1, compressorEnabled: false)
        let pieces = [first, second].map {
            ExportJoin.Piece(
                movie: $0, ranges: [ExportRange(start: 0, end: 2)], transition: nil,
                fadeSeconds: 0)
        }
        try await ExportModel.join(
            pieces, job: job, output: output, jingle: nil, progress: { _, _ in }, finish: {})
        // Only the second piece could have taken another movie's own track.
        let wanted = try await Self.band(output, hertz: 1000, from: 2.3)
        let other = try await Self.band(output, hertz: 3000, from: 2.3)
        #expect(wanted > -32)
        #expect(wanted > other + 15)
    }

    /// The bed keeps its place across a crossfade (user, 2026-11-21): the second piece's sound
    /// starts at 1.5 s, so 0.2 s later the bed is still the part the join's own clock reaches
    /// (1.7 s into its map), not a fade further on (2.2 s). A bed that skips there is the BGM
    /// cutting in and out at a 切り替え.
    @Test(.timeLimit(.minutes(2)))
    func theBedKeepsItsPlaceAcrossACrossfade() async throws {
        let folder = try transcriptTestWorkRoot().appending(path: "join-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: folder) } }
        let first = folder.appending(path: "first.mp4")
        let second = folder.appending(path: "second.mp4")
        try await writeMovie(first, seconds: 2)
        try await writeMovie(second, seconds: 2)
        let bed = folder.appending(path: "bed.wav")
        try await Self.writeSteppedTone(bed)
        let output = folder.appending(path: "joined.mp4")
        var job = ExportJob(
            movie: first, plan: nil, ranges: [], fill: nil, shadow: nil, speakerFills: [:],
            nameplate: nil, allowBurned: false, output: output)
        job.music = CaptionExportMusic(file: bed, gain: 1, compressorEnabled: false)
        let pieces = [
            ExportJoin.Piece(
                movie: first, ranges: [ExportRange(start: 0, end: 2)], transition: nil,
                fadeSeconds: 0.5),
            ExportJoin.Piece(
                movie: second, ranges: [ExportRange(start: 0, end: 2)], transition: .fade,
                fadeSeconds: 0.5),
        ]
        try await ExportModel.join(
            pieces, job: job, output: output, jingle: nil, progress: { _, _ in }, finish: {})
        let here = try await Self.band(output, hertz: 1000, from: 1.6, seconds: 0.2)
        let skipped = try await Self.band(output, hertz: 1500, from: 1.6, seconds: 0.2)
        #expect(here > skipped + 10)
    }

    /// A bed that says where it is: 2 s at 1000 Hz, then 2 s at 1500 Hz, twice over, so any loop
    /// the fit takes of it repeats the same map.
    private static func writeSteppedTone(_ url: URL) async throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        process.arguments = [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=1500:sample_rate=48000:duration=2",
            "-filter_complex", "[0:a][1:a][0:a][1:a]concat=n=4:v=0:a=1",
            url.path(percentEncoded: false),
        ]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        let status = try await withCheckedThrowingContinuation {
            (continuation: CheckedContinuation<Int32, any Error>) in
            process.terminationHandler = { continuation.resume(returning: $0.terminationStatus) }
            do {
                try process.run()
            } catch {
                process.terminationHandler = nil
                continuation.resume(throwing: error)
            }
        }
        #expect(status == 0)
    }

    /// A crossfade keeps the sound of the section it leaves: the outgoing piece's tone stays at
    /// full level to its last sample, and the incoming piece's sound starts where its picture is
    /// fully in (user, 2026-12-03). Fading the outgoing sound out took the last word of a section
    /// with it.
    @Test(.timeLimit(.minutes(2)))
    func aCrossfadeKeepsTheSoundOfTheSectionItLeaves() async throws {
        let folder = try transcriptTestWorkRoot().appending(path: "join-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: folder) } }
        let first = folder.appending(path: "first.mp4")
        let second = folder.appending(path: "second.mp4")
        try await writeMovie(first, seconds: 2, hertz: 440)
        try await writeMovie(second, seconds: 2, hertz: 1200)
        let output = folder.appending(path: "joined.mp4")
        let job = ExportJob(
            movie: first, plan: nil, ranges: [], fill: nil, shadow: nil, speakerFills: [:],
            nameplate: nil, allowBurned: false, output: output)
        let pieces = [
            ExportJoin.Piece(
                movie: first, ranges: [ExportRange(start: 0, end: 2)], transition: nil,
                fadeSeconds: 0.5),
            ExportJoin.Piece(
                movie: second, ranges: [ExportRange(start: 0, end: 2)], transition: .fade,
                fadeSeconds: 0.5),
        ]
        try await ExportModel.join(
            pieces, job: job, output: output, jingle: nil, progress: { _, _ in }, finish: {})
        // 2 s + 2 s with a 0.5 s crossfade: the sound is still the shorter joined length.
        #expect(abs(try await AVURLAsset(url: output).load(.duration).seconds - 3.5) < 0.2)
        let steady = try await Self.band(output, hertz: 440, from: 1.0, seconds: 0.25)
        let tail = try await Self.band(output, hertz: 440, from: 1.7, seconds: 0.25)
        #expect(tail > steady - 1.5, "tail \(tail) dB vs steady \(steady) dB")
        // The next section's sound has not started while its picture is still fading in.
        let incoming = try await Self.band(output, hertz: 1200, from: 1.6, seconds: 0.35)
        #expect(incoming < tail - 15, "incoming \(incoming) dB vs tail \(tail) dB")
    }

    /// A 320×240 movie with a steady tone, so the join has both a picture and a sound to cut.
    private func writeMovie(_ url: URL, seconds: Int, hertz: Int = 440) async throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        process.arguments = [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=gray:s=320x240:r=30:d=\(seconds)",
            "-f", "lavfi", "-i", "sine=frequency=\(hertz):sample_rate=48000:duration=\(seconds)",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            url.path(percentEncoded: false),
        ]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        let status = try await withCheckedThrowingContinuation {
            (continuation: CheckedContinuation<Int32, any Error>) in
            process.terminationHandler = { continuation.resume(returning: $0.terminationStatus) }
            do {
                try process.run()
            } catch {
                process.terminationHandler = nil
                continuation.resume(throwing: error)
            }
        }
        #expect(status == 0)
    }

    private static func writeTone(_ url: URL, hertz: Int, seconds: Int) async throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        process.arguments = [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=\(hertz):sample_rate=48000:duration=\(seconds)",
            url.path(percentEncoded: false),
        ]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        let status = try await withCheckedThrowingContinuation {
            (continuation: CheckedContinuation<Int32, any Error>) in
            process.terminationHandler = { continuation.resume(returning: $0.terminationStatus) }
            do {
                try process.run()
            } catch {
                process.terminationHandler = nil
                continuation.resume(throwing: error)
            }
        }
        #expect(status == 0)
    }

    /// The mean level (dB) of one narrow band of the movie's sound, a second from `from`.
    private static func band(_ url: URL, hertz: Int, from: Double, seconds: Double = 1)
        async throws -> Double
    {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        process.arguments = [
            "ffmpeg", "-nostdin", "-hide_banner", "-ss", "\(from)", "-t", "\(seconds)", "-i",
            url.path(percentEncoded: false), "-af",
            "bandpass=f=\(hertz):width_type=h:w=150,volumedetect", "-f", "null", "-",
        ]
        let pipe = Pipe()
        process.standardOutput = FileHandle.nullDevice
        process.standardError = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        let text = String(decoding: data, as: UTF8.self)
        guard
            let line = text.split(separator: "\n").first(where: { $0.contains("mean_volume:") }),
            let tail = line.split(separator: ":").last,
            let db = Double(
                tail.replacingOccurrences(of: "dB", with: "").trimmingCharacters(in: .whitespaces))
        else {
            return -120
        }
        return db
    }
}
