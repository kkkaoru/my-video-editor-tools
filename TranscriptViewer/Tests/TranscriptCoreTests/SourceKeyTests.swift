import Foundation
import Testing

@testable import TranscriptCore

/// The sidebar lists one item per source, so a live capture's chunks have to share a key
/// (user, 2026-12-05).
struct SourceKeyTests {
    private func video(_ recording: String) -> VideoTranscript {
        let stem = "2026-12-05_11-43-00_JST_\(recording)-review"
        let movie = URL(fileURLWithPath: "/library/delivery/\(stem).mp4")
        return VideoTranscript(
            title: recording, movieURL: movie,
            transcriptURL: movie.deletingPathExtension().appendingPathExtension("srt"), cues: [])
    }

    @Test func theChunksOfOneLiveCaptureShareASourceKey() {
        let first = video("youtube-EbOJTPjMUsA-c0000")
        let later = video("youtube-EbOJTPjMUsA-c0012")
        #expect(first.sourceKey == "youtube-EbOJTPjMUsA")
        #expect(later.sourceKey == first.sourceKey)
    }

    @Test func aMovieThatIsNotAChunkKeepsItsOwnKey() {
        #expect(video("youtube-EbOJTPjMUsA").sourceKey == "youtube-EbOJTPjMUsA")
        #expect(video("replay-7654321098765432100").sourceKey == "replay-7654321098765432100")
    }

    /// A chunk published into `youtube-originals/` has no recording identity, so its own dated
    /// filename has to name the stream — the sidebar showed four rows for one URL (user, 2026-12-05).
    @Test func aPublishedChunkSharesTheStreamKeyToo() {
        func chunk(_ recording: String) -> VideoTranscript {
            let stem = "2026-12-05_10-46-58_JST_\(recording)"
            let movie = URL(
                fileURLWithPath: "/library/youtube-originals/\(stem)/\(stem).mp4")
            return VideoTranscript(
                title: recording, movieURL: movie,
                transcriptURL: movie.deletingPathExtension().appendingPathExtension("srt"),
                cues: [])
        }
        #expect(chunk("youtube-YPd3XK8UugE-c0000").sourceKey == "youtube-YPd3XK8UugE")
        #expect(
            chunk("youtube-YPd3XK8UugE-c0003").sourceKey
                == chunk("youtube-YPd3XK8UugE-c0000").sourceKey)
    }
}
