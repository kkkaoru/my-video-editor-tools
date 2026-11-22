import AVFoundation
import CaptionRender
import Foundation

/// Writes a movie's ranges with ffmpeg, for the sources the caption renderer cannot read: its
/// frame grid is whole-number, and these landscape posts are 4K at 23.976 fps. It writes the
/// picture alone — the 9:16 window when the movie is cropped — on a whole-number grid, so every
/// later stage (a join, another group's reference) reads the file (user, 2026-11-21).
enum CropExport {
    /// The ffmpeg arguments writing `ranges` of `movie`, cropped to `window` when it has one and
    /// written at `size` when that differs from the window.
    static func arguments(
        movie: URL, ranges: [CaptionExportRange], window: CropWindow?,
        size: (width: Int, height: Int)?, rate: Int, output: URL
    ) -> [String] {
        var args = ["-y", "-i", movie.path(percentEncoded: false)]
        var filters: [String] = []
        var joins: [String] = []
        for (index, range) in ranges.enumerated() {
            let start = number(range.start)
            let end = number(range.end)
            filters.append("[0:v]trim=start=\(start):end=\(end),setpts=PTS-STARTPTS[v\(index)]")
            filters.append("[0:a]atrim=start=\(start):end=\(end),asetpts=PTS-STARTPTS[a\(index)]")
            joins.append("[v\(index)][a\(index)]")
        }
        filters.append("\(joins.joined())concat=n=\(ranges.count):v=1:a=1[cv][ca]")
        // The window first, then the size it is written at: cropping after scaling would soften
        // the picture twice.
        var chain = "[cv]"
        if let window {
            chain += "crop=\(window.width):\(window.height):\(window.x):\(window.y),"
        }
        if let size {
            chain += "scale=\(size.width):\(size.height):flags=lanczos,"
        }
        filters.append(chain + "setsar=1,format=yuv420p[v]")
        args += [
            "-filter_complex", filters.joined(separator: ";"),
            "-map", "[v]", "-map", "[ca]",
            // The written movie is whole-rate, so the caption renderer reads it again: a piece of
            // a join or another group's reference.
            "-r", "\(rate)",
            "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            output.path(percentEncoded: false),
        ]
        return args
    }

    /// The window as this movie's own frame allows it, and the size it is written at.
    static func fitted(
        _ window: CropWindow, frame: (width: Int, height: Int), maxShortEdge: Int?
    ) -> (window: CropWindow, size: (width: Int, height: Int))? {
        guard window.crop.fits(width: frame.width, height: frame.height) else {
            return CropWindow.window(
                width: window.width, centerX: window.x + window.width / 2,
                centerY: window.y + window.height / 2, frameWidth: frame.width,
                frameHeight: frame.height
            ).map { ($0, size($0, maxShortEdge: maxShortEdge)) }
        }
        return (window, size(window, maxShortEdge: maxShortEdge))
    }

    /// `window` written at `maxShortEdge` pixels on its short edge, or at its own size.
    static func size(_ window: CropWindow, maxShortEdge: Int?) -> (width: Int, height: Int) {
        scaled(
            (width: window.width, height: window.height), maxShortEdge: maxShortEdge)
    }

    static func scaled(
        _ frame: (width: Int, height: Int), maxShortEdge: Int?
    ) -> (width: Int, height: Int) {
        guard let maxShortEdge, maxShortEdge > 0,
            min(frame.width, frame.height) > maxShortEdge
        else { return frame }
        let short = maxShortEdge & ~1
        guard frame.width <= frame.height else {
            let long = max(
                2,
                Int(
                    (Double(short) * Double(frame.width) / Double(frame.height) / 2)
                        .rounded()) * 2)
            return (long, short)
        }
        let long = max(
            2,
            Int(
                (Double(short) * Double(frame.height) / Double(frame.width) / 2)
                    .rounded()) * 2)
        return (short, long)
    }

    /// Writes `job`'s ranges as its window (or whole); the output is never overwritten.
    static func run(
        _ job: ExportJob, progress: @escaping @Sendable (Int, Int) -> Void
    ) async throws {
        let window = job.crop.map {
            CropWindow(x: $0.x, y: $0.y, width: $0.width, height: $0.height)
        }
        var written: CropWindow?
        var size: (width: Int, height: Int)?
        if let frame = await CropSettings.frameSize(of: job.movie) {
            if let window {
                guard let fitted = fitted(window, frame: frame, maxShortEdge: job.maxShortEdge)
                else { throw CropExportError.windowOutsidePicture(job.movie.lastPathComponent) }
                written = fitted.window
                size = fitted.size
            } else if job.maxShortEdge != nil {
                size = scaled(frame, maxShortEdge: job.maxShortEdge)
            }
        } else if window != nil {
            throw CropExportError.windowOutsidePicture(job.movie.lastPathComponent)
        }
        guard !FileManager.default.fileExists(atPath: job.output.path(percentEncoded: false))
        else { throw CropExportError.exists(job.output.lastPathComponent) }
        progress(0, 1)
        let args = arguments(
            movie: job.movie, ranges: job.ranges, window: written, size: size,
            rate: await wholeRate(of: job.movie), output: job.output)
        let result = await BGMLibraryModel.run(
            ExportModel.ffmpeg, args, in: job.output.deletingLastPathComponent(),
            environment: ["PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"])
        guard result.status == 0 else {
            try? FileManager.default.removeItem(at: job.output)
            throw CropExportError.ffmpeg(result.output)
        }
        progress(1, 1)
    }

    /// The source's frame rate, and the whole rate nearest it: a fractional rate is written on a
    /// whole grid so every later stage reads the file.
    static func rate(of movie: URL) async -> Double? {
        guard let track = try? await AVURLAsset(url: movie).loadTracks(withMediaType: .video).first,
            let rate = try? await track.load(.nominalFrameRate)
        else { return nil }
        return Double(rate)
    }

    static func wholeRate(of movie: URL) async -> Int {
        guard let rate = await rate(of: movie) else { return 30 }
        return max(1, Int(rate.rounded()))
    }

    /// Whether the caption renderer can write this movie itself: its frame grid is whole-number.
    static func isFractional(_ movie: URL) async -> Bool {
        guard let rate = await rate(of: movie) else { return false }
        return abs(rate - rate.rounded()) >= 0.01
    }

    private static func number(_ value: Double) -> String { String(format: "%.3f", value) }
}

enum CropExportError: Error, LocalizedError, Equatable {
    case windowOutsidePicture(String)
    case exists(String)
    case musicNeedsWholeRate
    case captionsNeedWholeRate(String)
    case ffmpeg(String)

    var errorDescription: String? {
        switch self {
        case .windowOutsidePicture(let name): "\(name) の切り抜き範囲が映像の外にあります"
        case .exists(let name): "\(name) は既にあります"
        case .musicNeedsWholeRate:
            "この動画は23.976fpsなど端数のあるフレームレートです。書き出しはできますが、BGMは付けられません"
        case .captionsNeedWholeRate(let name):
            "\(name) は端数のあるフレームレートで、字幕を焼き込んで書き出せません"
        case .ffmpeg(let output): "書き出しに失敗しました: \(output.suffix(400))"
        }
    }
}
