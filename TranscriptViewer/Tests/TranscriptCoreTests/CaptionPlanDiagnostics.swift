import AVFoundation
import CaptionRender
import Foundation
import Testing
import TranscriptCore

/// Debug driver, not a suite member: with `TV_CAPTION_DIAG_MOVIE` set it says what the movie's
/// caption plan gives the export — the plan, its icons, the nameplate and any error that keeps
/// them out — and, with `TV_CAPTION_DIAG_OUT`, burns `TV_CAPTION_DIAG_SECONDS` (default 1) of it
/// so the drawn captions can be looked at. Unset (every normal run) it is skipped.
struct CaptionPlanDiagnostics {
    @Test(.enabled(if: ProcessInfo.processInfo.environment["TV_CAPTION_DIAG_MOVIE"] != nil))
    func theMoviesCaptionsAsTheExportSeesThem() async throws {
        let environment = ProcessInfo.processInfo.environment
        let movie = URL(fileURLWithPath: try #require(environment["TV_CAPTION_DIAG_MOVIE"]))
        let start = Double(environment["TV_CAPTION_DIAG_START"] ?? "") ?? 0
        let seconds = Double(environment["TV_CAPTION_DIAG_SECONDS"] ?? "") ?? 1

        let loaded: DeliveryCaptions?
        do {
            loaded = try DeliveryCaptions.load(movie: movie)
        } catch {
            print("diag plan error: \(error)")
            throw error
        }
        guard let loaded else {
            print("diag plan: none beside \(movie.lastPathComponent)")
            return
        }
        let plan = loaded.plan
        let first = Int((start * Double(plan.rate)).rounded())
        let last = Int(((start + seconds) * Double(plan.rate)).rounded())
        let titles = plan.titles.filter { $0.startFrame < last && first < $0.endFrame }
        let icons = loaded.speakerIcons
        let header = [
            "diag plan: v\(plan.version) \(plan.width)x\(plan.height)@\(plan.rate)",
            "burned=\(plan.burned)",
            "titles=\(plan.titles.count)",
            "inWindow=\(titles.count)",
            "speakers=\(plan.speakers?.count ?? 0)",
            "icons=\(icons.count)",
            "nameplate=\(loaded.nameplate == nil ? "none" : "yes")",
            "iconIssue=\(loaded.nameplateIssue ?? "none")",
            "nameplateIssue=\(loaded.nameplateIssue ?? "none")",
            "positionIssue=\(loaded.positionIssue ?? "none")",
        ]
        print(header.joined(separator: " "))
        for title in titles.prefix(4) {
            print(
                "  title \(title.startFrame)-\(title.endFrame) at (\(title.x), \(title.y)) \(title.text)"
            )
        }
        for span in (plan.iconSpans ?? []).filter({ $0.startFrame < last && first < $0.endFrame }) {
            print("  iconSpan \(span.speaker) \(span.startFrame)-\(span.endFrame) box \(span.box)")
        }
        print("  iconsHidden: \(plan.iconsHidden ?? [])")

        guard let out = environment["TV_CAPTION_DIAG_OUT"].map({ URL(fileURLWithPath: $0) }) else {
            return
        }
        try FileManager.default.createDirectory(
            at: out.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? FileManager.default.removeItem(at: out)
        let report = try await CaptionExport.export(
            movie: movie, plan: plan,
            ranges: [CaptionExportRange(start: start, end: start + seconds)],
            fill: nil, shadow: nil, speakerFills: [:], nameplate: loaded.nameplate,
            spanIcons: [], output: out)
        print("diag burned \(out.path(percentEncoded: false)) \(report.duration)s")
    }
}
