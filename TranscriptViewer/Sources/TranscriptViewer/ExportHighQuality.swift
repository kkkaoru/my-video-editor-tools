import AVFoundation
import Foundation

/// Where the export's high-quality pass is computed (user, 2026-11-22). `auto` lets
/// `replay.remote_orchestra` hand out the parts by each machine's measured load; a named target
/// asks that machine first and keeps this Mac as the fallback, so an unreachable host still
/// finishes the movie instead of failing it.
enum QualityTarget: String, CaseIterable, Identifiable, Sendable {
    case auto
    case mac
    case myWin
    case colab

    var id: String { rawValue }

    var label: String {
        switch self {
        case .auto: "自動"
        case .mac: "Mac"
        case .myWin: "my-win"
        case .colab: "Google Colab"
        }
    }

    /// The backends the parts may go to, in order; nil keeps the orchestrator's own order.
    var backends: [String]? {
        switch self {
        case .auto: nil
        case .mac: ["mac"]
        case .myWin: ["my-win", "mac"]
        case .colab: ["colab", "mac"]
        }
    }
}

/// The high-quality pass the export runs after it writes its movie: `replay.export_upscale` rebuilds the
/// picture through the existing Real-ESRGAN columns at 1080p, one part per clip range so each
/// range's frames are made on one backend (user, 2026-11-22).
enum ExportHighQuality {
    static let shortEdge = 1080

    /// The edge the pass renders at: above every delivered source, so a 1080 movie is really
    /// resampled by the model. A target at or below the source was written as it was, which made
    /// the 720p switch's high-quality export a plain downscale (user, 2026-11-30).
    static let renderEdge = 2160

    /// The short edge the export delivers: the 720p switch's 720, else the high-quality pass's 1080, so a
    /// 720p write is not re-made at 1080p by the pass that follows it (user, 2026-11-24).
    nonisolated static func edge(outputs720p: Bool) -> Int { outputs720p ? 720 : shortEdge }

    /// The config `build` reads. `ranges` are the clip ranges' frames in the written movie; they
    /// are passed only when they add up to its own frames, so a joined movie whose crossfades
    /// changed its length is made high quality in equal parts instead of wrong ones.
    nonisolated static func config(
        movie: URL, output: URL, ranges: [Int], target: QualityTarget, parts: Int = 300,
        shortEdge: Int = shortEdge
    ) -> [String: Any] {
        var config: [String: Any] = [
            "version": 1,
            "input": movie.path(percentEncoded: false),
            "output": output.path(percentEncoded: false),
            "shortEdge": shortEdge,
            "parts": max(1, parts),
            // The builder stops when this process is gone, so a quit Viewer leaves no orphan.
            "parentPid": Int(ProcessInfo.processInfo.processIdentifier),
        ]
        let positive = ranges.filter { $0 > 0 }
        if positive.count > 1 { config["ranges"] = positive }
        if let backends = target.backends { config["backends"] = backends }
        return config
    }

    /// Each clip range's frames in the written movie: its length at the movie's rate, with the
    /// last part taking the rounding so the parts add up to `frames`. Empty when the movie is
    /// not the sum of the ranges (a crossfade made it shorter), so equal parts are used.
    nonisolated static func rangeFrames(
        durations: [Double], rate: Double, frames: Int
    ) -> [Int] {
        guard rate > 0, frames > 0, !durations.isEmpty else { return [] }
        let counted = durations.map { max(1, Int(($0 * rate).rounded())) }
        guard abs(counted.reduce(0, +) - frames) <= 1 else { return [] }
        var adjusted = counted
        adjusted[adjusted.count - 1] += frames - counted.reduce(0, +)
        return adjusted
    }

    /// The high-quality pass's own output: a sibling of `movie` that is renamed over it once the receipt
    /// proves the high-quality pass ran, so the delivered name never holds a half-made picture.
    nonisolated static func staging(for movie: URL) -> URL {
        movie.deletingLastPathComponent().appending(
            path: movie.deletingPathExtension().lastPathComponent + ".upscaled.mp4")
    }

    /// The receipt `build` writes: the staging name plus `.upscale.json`, not `.json`, so
    /// `verify` reads the file that exists instead of failing on a path of its own (user,
    /// 2026-11-23).
    nonisolated static func receipt(for movie: URL) -> URL {
        staging(for: movie).deletingLastPathComponent().appending(
            path: staging(for: movie).lastPathComponent + ".upscale.json")
    }

    /// The one line of a failed command that says what went wrong, not the traceback's tail.
    nonisolated static func lastLine(of output: String) -> String {
        output.split(separator: "\n").last.map { $0.trimmingCharacters(in: .whitespaces) }
            ?? output
    }

    /// What a high-quality pass left beside its movie: a config, a parts folder or a receipt. A run that
    /// finished removes all three, so anything left is a job that stopped with the app and is
    /// reported instead of sitting there unnoticed (user, 2026-11-23).
    nonisolated static func leftovers(in folder: URL) -> [String] {
        let names =
            (try? FileManager.default.contentsOfDirectory(
                atPath: folder.path(percentEncoded: false))) ?? []
        return names.filter {
            $0.hasSuffix(".upscale-config.json") || $0.hasSuffix(".upscaled-upscale")
                || $0.hasSuffix(".upscale.json")
        }.sorted()
    }

    /// Any high-quality builder still running with no app behind it: its parent is launchd, which is
    /// what a quit Viewer used to leave in the process list (user, 2026-11-23).
    nonisolated static func orphaned(_ processList: String) -> [String] {
        processList.split(separator: "\n").compactMap { line in
            let fields = line.split(separator: " ", omittingEmptySubsequences: true)
            guard fields.count > 2, fields[1] == "1",
                line.contains("replay.export_upscale")
            else { return nil }
            return line.trimmingCharacters(in: .whitespaces)
        }
    }

    /// What the high-quality pass did: the movie now holds the high-quality picture, or it was left as written
    /// with the reason.
    enum Outcome: Equatable {
        case applied
        /// `build` wrote no staging picture because the movie is already at the target size, so
        /// there is nothing to replace; the write must not report a failure for it (user,
        /// 2026-12-03: the false 高画質化を反映できません after すでに 720p).
        case alreadyAtTarget
        /// The export was cancelled while the pass ran: its child was ended and the half-made
        /// picture removed, so the movie stays as written (user, 2026-12-03).
        case cancelled
        case failed(String)
    }

    /// The movie's own short edge, or nil when its picture cannot be read.
    nonisolated static func movieShortEdge(of movie: URL) async -> Int? {
        let asset = AVURLAsset(url: movie)
        guard let track = try? await asset.loadTracks(withMediaType: .video).first,
            let size = try? await track.load(.naturalSize)
        else { return nil }
        return Int(min(size.width, size.height).rounded())
    }

    /// The staging picture and its parts folder, which are regenerable from the movie: a pass that
    /// failed or was cancelled leaves neither behind (user, 2026-12-03).
    nonisolated static func removeParts(of staging: URL) {
        try? FileManager.default.removeItem(at: staging)
        try? FileManager.default.removeItem(
            at: staging.deletingLastPathComponent().appending(
                path: staging.deletingPathExtension().lastPathComponent + "-upscale"))
    }

    /// Writes `config` beside `movie`, runs `build` and `verify`, then replaces `movie` with the
    /// high-quality picture.
    nonisolated static func run(
        movie: URL, ranges: [Int], target: QualityTarget, checkout: URL,
        shortEdge: Int = shortEdge
    ) async -> Outcome {
        let staging = staging(for: movie)
        let configURL = movie.deletingLastPathComponent().appending(
            path: movie.deletingPathExtension().lastPathComponent + ".upscale-config.json")
        let python = checkout.appending(path: ".venv/bin/python")
        let environment = ["PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"]
        let config = config(
            movie: movie, output: staging, ranges: ranges, target: target, shortEdge: shortEdge)
        do {
            try JSONSerialization.data(withJSONObject: config, options: [.sortedKeys])
                .write(to: configURL, options: .atomic)
        } catch {
            return .failed("高画質化の設定を書けません: \(error.localizedDescription)")
        }
        defer {
            try? FileManager.default.removeItem(at: configURL)
            try? FileManager.default.removeItem(at: receipt(for: movie))
        }
        try? FileManager.default.removeItem(at: staging)
        // Cancellable, so cancelling the export ends the builder instead of leaving it to make a
        // picture nobody asked for any more (user, 2026-12-03).
        let built = await BGMLibraryModel.runCancellable(
            python, ["-B", "-m", "replay.export_upscale", "build", configURL.path],
            in: checkout, environment: environment)
        if Task.isCancelled {
            removeParts(of: staging)
            return .cancelled
        }
        guard built.status == 0 else {
            removeParts(of: staging)
            return .failed("高画質化できません: \(lastLine(of: built.output))")
        }
        // A movie already at or above the target is left as written: `build` reports it in the
        // receipt and writes no staging file, so replacing it would fail on a file that was
        // never meant to exist.
        guard FileManager.default.fileExists(atPath: staging.path(percentEncoded: false)) else {
            return .alreadyAtTarget
        }
        let verified = await BGMLibraryModel.runCancellable(
            python, ["-B", "-m", "replay.export_upscale", "verify", receipt(for: movie).path],
            in: checkout, environment: environment)
        if Task.isCancelled {
            removeParts(of: staging)
            return .cancelled
        }
        guard verified.status == 0 else {
            removeParts(of: staging)
            return .failed("高画質化を確かめられません: \(lastLine(of: verified.output))")
        }
        do {
            _ = try FileManager.default.replaceItemAt(movie, withItemAt: staging)
        } catch {
            try? FileManager.default.removeItem(at: staging)
            return .failed("高画質化を反映できません: \(error.localizedDescription)")
        }
        // The parts are regenerable from the movie; the movie is the deliverable.
        try? FileManager.default.removeItem(
            at: staging.deletingLastPathComponent().appending(
                path: staging.deletingPathExtension().lastPathComponent + "-upscale"))
        return .applied    }
}
