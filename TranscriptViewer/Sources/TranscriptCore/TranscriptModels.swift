import Foundation

public struct TranscriptCue: Equatable, Sendable, Identifiable {
    public var id: Int
    public var startSeconds: Double
    public var endSeconds: Double
    public var startLabel: String
    public var endLabel: String
    public var text: String

    public init(
        id: Int,
        startSeconds: Double,
        endSeconds: Double,
        startLabel: String,
        endLabel: String,
        text: String
    ) {
        self.id = id
        self.startSeconds = startSeconds
        self.endSeconds = endSeconds
        self.startLabel = startLabel
        self.endLabel = endLabel
        self.text = text
    }
}

public struct VideoTranscript: Equatable, Sendable, Identifiable {
    public var id: URL { movieURL }
    public var title: String
    public var movieURL: URL
    public var transcriptURL: URL
    /// Validated JST start from source evidence or a provenance-bound canonical delivery.
    public var broadcastStartJST: String?
    /// Set only after the explicit candidate selection's provenance and SRT checks pass.
    public let isUnverifiedCandidate: Bool
    /// An unedited YouTube original without captions: playable only, never summarized or annotated.
    public let isOriginalOnly: Bool
    /// False for a delivery listed without a transcript because its captions were removed.
    public let hasTranscript: Bool
    /// Nothing may be summarized, annotated or exported as a transcript for this movie.
    public var isPlayableOnly: Bool { isOriginalOnly || !hasTranscript }
    /// The unedited source movie of a delivery, when its record names one that is on disk.
    public let originalMovieURL: URL?
    public var recordingID: String? { RecordingIdentity(movie: movieURL)?.recordingID }
    /// The service this movie came from, read from its identity alone.
    public var platform: String {
        // A movie outside a canonical delivery has no recordingID, so its path still names the
        // service that produced it (user, 2026-12-05).
        let identity = recordingID ?? movieURL.path
        if identity.contains("replay-") { return "TikTok" }
        if identity.contains("youtube-") {
            // A live capture is chunked: youtube-<id>-c0000.
            return identity.range(of: #"-c[0-9]{4}"#, options: .regularExpression) == nil
                ? "YouTube" : "YouTube配信中"
        }
        return "不明"
    }
    /// The stream a movie belongs to: the chunks of one live capture share a source, so the
    /// sidebar shows them as one item (user, 2026-12-05). A chunk outside a delivery has no
    /// recording identity, so its own filename is read the same way: the dated prefix and the
    /// `-cNNNN` suffix name the stream, not the chunk.
    public var sourceKey: String {
        let identity =
            recordingID ?? movieURL.deletingPathExtension().lastPathComponent
        let stem = identity.replacingOccurrences(
            of: #"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_JST_"#, with: "",
            options: .regularExpression)
        return stem.replacingOccurrences(
            of: #"-c[0-9]{4}$"#, with: "", options: .regularExpression)
    }
    public var cues: [TranscriptCue] {
        didSet { summary = TranscriptSummary(cues: cues, inputKind: summaryInputKind) }
    }
    public let summaryInputKind: TranscriptSummary.InputKind
    public private(set) var summary: TranscriptSummary

    public init(
        title: String, movieURL: URL, transcriptURL: URL, cues: [TranscriptCue],
        broadcastStartJST: String? = nil,
        summaryInputKind: TranscriptSummary.InputKind = .cumulativeCaptions,
        isUnverifiedCandidate: Bool = false, isOriginalOnly: Bool = false,
        hasTranscript: Bool = true, originalMovieURL: URL? = nil
    ) {
        self.title = title
        self.movieURL = movieURL
        self.transcriptURL = transcriptURL
        self.broadcastStartJST = broadcastStartJST
        self.isUnverifiedCandidate = isUnverifiedCandidate
        self.isOriginalOnly = isOriginalOnly
        self.hasTranscript = hasTranscript
        self.originalMovieURL = originalMovieURL
        self.cues = cues
        self.summaryInputKind = summaryInputKind
        self.summary = TranscriptSummary(cues: cues, inputKind: summaryInputKind)
    }
}

public enum TranscriptError: Error, Equatable, Sendable, LocalizedError {
    case missingHeader
    case malformedRow(Int)
    case malformedSRT(Int)
    case invalidClock(String)
    case unreadableDirectory(String)

    public var errorDescription: String? { message }

    /// Non-optional form for callers that always need a reason string.
    public var message: String {
        switch self {
        case .missingHeader:
            "CSVの見出しが不正です"
        case .malformedRow(let row):
            "CSVの\(row)行目が不正です"
        case .malformedSRT(let block):
            "字幕の\(block)ブロックが不正です"
        case .invalidClock(let value):
            "時刻が不正です: \(value)"
        case .unreadableDirectory(let path):
            "フォルダを読めません: \(path)"
        }
    }
}
