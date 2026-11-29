import CaptionRender
import Foundation

/// Find → replace across one movie's captions as the viewer draws them (the plan with its saved
/// edits applied), kept as `CaptionEdits` so playback, the export and caption-burn all read the
/// new text (user, 2026-11-26).
public enum CaptionBatchReplace {
    /// One title `find` occurs in: where it is, and its text before and after.
    public struct Change: Equatable, Identifiable, Sendable {
        public var id: Int { index }
        /// The plan's title index, so a change always names one title.
        public let index: Int
        public let startFrame: Int
        public let endFrame: Int
        public let before: String
        public let after: String

        public init(index: Int, startFrame: Int, endFrame: Int, before: String, after: String) {
            self.index = index
            self.startFrame = startFrame
            self.endFrame = endFrame
            self.before = before
            self.after = after
        }

        /// The title's position, `0:12.400–0:14.100`.
        public func position(rate: Int) -> String {
            "\(CaptionBatchReplace.clock(frame: startFrame, rate: rate))–"
                + CaptionBatchReplace.clock(frame: endFrame, rate: rate)
        }
    }

    /// Every shown title `find` occurs in, in plan order; an empty `find` matches nothing.
    public static func changes(
        plan: CaptionPlan, edits: CaptionEdits, find: String, replace: String,
        caseSensitive: Bool = false
    ) -> [Change] {
        guard !find.isEmpty else { return [] }
        return plan.titles.enumerated().compactMap { index, title in
            let edit = edits.titles.first { $0.matches(title) }
            guard edit?.removed != true else { return nil }
            let before = edit?.newText ?? title.text
            let after = replacing(
                before, find: find, replace: replace, caseSensitive: caseSensitive)
            guard after != before else { return nil }
            return Change(
                index: index, startFrame: title.startFrame, endFrame: title.endFrame,
                before: before, after: after)
        }
    }

    /// `text` with every `find` replaced; an empty `find` leaves it alone.
    public static func replacing(
        _ text: String, find: String, replace: String, caseSensitive: Bool = false
    ) -> String {
        guard !find.isEmpty else { return text }
        let options: String.CompareOptions = caseSensitive ? [] : [.caseInsensitive]
        var result = ""
        var rest = Substring(text)
        while let range = rest.range(of: find, options: options) {
            result += rest[..<range.lowerBound]
            result += replace
            rest = rest[range.upperBound...]
        }
        return result + rest
    }

    /// `edits` with `changes` applied: each title's new text kept as its `newText` while the
    /// plan's own text still identifies it, so the next replace reads the new text and a title
    /// returned to its plan text drops out of the edits.
    public static func applying(
        _ changes: [Change], to edits: CaptionEdits, plan: CaptionPlan
    ) -> CaptionEdits {
        var result = edits
        for change in changes where plan.titles.indices.contains(change.index) {
            let title = plan.titles[change.index]
            let kept = change.after == title.text ? nil : change.after
            if let index = result.titles.firstIndex(where: { $0.matches(title) }) {
                result.titles[index].newText = kept
                if result.titles[index]
                    == .init(
                        startFrame: title.startFrame, speaker: title.speaker, text: title.text)
                {
                    result.titles.remove(at: index)
                }
                continue
            }
            guard let kept else { continue }
            result.titles.append(
                .init(
                    startFrame: title.startFrame, speaker: title.speaker, text: title.text,
                    newText: kept))
        }
        return result
    }

    /// `H:MM:SS.mmm` for a frame at `rate`, the leading hour left out under an hour.
    public static func clock(frame: Int, rate: Int) -> String {
        guard rate > 0 else { return "0:00.000" }
        let milliseconds = Int((Double(frame) / Double(rate) * 1000).rounded())
        let seconds = milliseconds / 1000
        let shown = String(format: "%02d.%03d", seconds % 60, milliseconds % 1000)
        let minutes = (seconds / 60) % 60
        let hours = seconds / 3600
        return hours > 0
            ? String(format: "%d:%02d:%@", hours, minutes, shown)
            : String(format: "%d:%@", minutes, shown)
    }
}
