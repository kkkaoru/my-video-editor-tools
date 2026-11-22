import Foundation

/// A delivery's `<stem>.source.json`: its original movie and the source spans it keeps,
/// `{"version":1,"movie":"/abs.mp4","kept":[[start,end],...],"at":[deliveryStart,...]}`.
/// Without `at` the spans play back to back from 0.
public struct SourceMap: Equatable, Sendable {
    public struct Span: Equatable, Sendable {
        public let sourceStart: Double
        public let sourceEnd: Double
        public let deliveryStart: Double
        var deliveryEnd: Double { deliveryStart + sourceEnd - sourceStart }
    }

    public let movie: URL
    public let spans: [Span]

    private struct Record: Decodable {
        let version: Int
        let movie: String
        let kept: [[Double]]
        let at: [Double]?
    }

    /// The sidecar beside `delivery`, or nil when absent or invalid in any way.
    public static func load(beside delivery: URL) -> SourceMap? {
        let url = delivery.deletingPathExtension().appendingPathExtension("source.json")
        guard
            let values = try? url.resourceValues(forKeys: [
                .isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey,
            ]),
            values.isRegularFile == true, values.isSymbolicLink != true,
            let size = values.fileSize, size <= 4_194_304,
            let data = try? Data(contentsOf: url),
            let record = try? JSONDecoder().decode(Record.self, from: data)
        else { return nil }
        return validated(record)
    }

    private static func validated(_ record: Record) -> SourceMap? {
        let movie = URL(fileURLWithPath: record.movie)
        guard record.version == 1, record.movie.hasPrefix("/"), playableOriginal(movie),
            !record.kept.isEmpty, record.at.map({ $0.count == record.kept.count }) ?? true
        else { return nil }
        var spans: [Span] = []
        for (index, pair) in record.kept.enumerated() {
            guard pair.count == 2, pair.allSatisfy(\.isFinite), pair[0] >= 0, pair[0] < pair[1]
            else { return nil }
            let previous = spans.last
            let start = record.at?[index] ?? previous?.deliveryEnd ?? 0
            // Ordered and non-overlapping on both clocks.
            guard start.isFinite, start >= (previous?.deliveryEnd ?? 0),
                pair[0] >= (previous?.sourceEnd ?? 0)
            else { return nil }
            spans.append(Span(sourceStart: pair[0], sourceEnd: pair[1], deliveryStart: start))
        }
        return SourceMap(movie: movie, spans: spans)
    }

    /// An existing plain `.mp4`/`.mov` outside `private` and `downloads`.
    static func playableOriginal(_ movie: URL) -> Bool {
        var isDirectory: ObjCBool = false
        return ["mp4", "mov"].contains(movie.pathExtension.lowercased())
            && FileManager.default.fileExists(
                atPath: movie.path(percentEncoded: false), isDirectory: &isDirectory)
            && !isDirectory.boolValue
            && !movie.resolvingSymlinksInPath().pathComponents.contains(where: {
                ["private", "downloads"].contains($0)
            })
    }

    /// The source time shown at delivery time `seconds`; a gap maps to the next span's start.
    public func sourceSeconds(atDelivery seconds: Double) -> Double {
        guard let span = spans.first(where: { seconds < $0.deliveryEnd }) else {
            return spans[spans.count - 1].sourceEnd
        }
        return span.sourceStart + max(seconds - span.deliveryStart, 0)
    }

    /// The delivery time showing source time `seconds`; a cut maps to the next kept span's start.
    public func deliverySeconds(atSource seconds: Double) -> Double {
        guard let span = spans.first(where: { seconds < $0.sourceEnd }) else {
            return spans[spans.count - 1].deliveryEnd
        }
        return span.deliveryStart + max(seconds - span.sourceStart, 0)
    }
}
