import Foundation
import Synchronization

public enum SearchScope: Equatable, Sendable {
    case currentVideo
    case allVideos
}

public struct SearchHit: Equatable, Sendable, Identifiable {
    public var id: String { "\(videoID.path(percentEncoded: false))#\(cue.id)" }
    public var videoID: URL
    public var videoTitle: String
    public var cue: TranscriptCue

    public init(videoID: URL, videoTitle: String, cue: TranscriptCue) {
        self.videoID = videoID
        self.videoTitle = videoTitle
        self.cue = cue
    }
}

public enum TranscriptSearch {
    private static let searchQueue = DispatchQueue(label: "TranscriptSearch", qos: .userInitiated)

    /// Search on a bounded worker; cancelled queued searches skip their scan.
    public static func hitsAsync(
        query: String,
        videos: [VideoTranscript],
        scope: SearchScope,
        currentVideoID: URL?
    ) async -> [SearchHit] {
        let cancelled = Mutex(false)
        return await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                searchQueue.async {
                    guard !cancelled.withLock({ $0 }) else {
                        continuation.resume(returning: [])
                        return
                    }
                    // ponytail: an in-flight scan finishes; add chunk cancellation if it grows costly.
                    continuation.resume(
                        returning: hits(
                            query: query, videos: videos, scope: scope,
                            currentVideoID: currentVideoID))
                }
            }
        } onCancel: {
            cancelled.withLock { $0 = true }
        }
    }

    public static func hits(
        query: String,
        videos: [VideoTranscript],
        scope: SearchScope,
        currentVideoID: URL?
    ) -> [SearchHit] {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !needle.isEmpty else {
            return []
        }
        let selected: [VideoTranscript]
        switch scope {
        case .allVideos:
            selected = videos
        case .currentVideo:
            selected = videos.filter { $0.id == currentVideoID }
        }
        var results: [SearchHit] = []
        for video in selected {
            if let named = filenameHit(video, needle: needle) {
                results.append(named)
            }
            for cue in CueTimeline.utterances(from: video.cues)
            where cue.text.localizedStandardContains(needle) {
                results.append(SearchHit(videoID: video.id, videoTitle: video.title, cue: cue))
            }
        }
        return results
    }

    /// One hit at the start of a video whose file name or list title contains `needle`.
    private static func filenameHit(_ video: VideoTranscript, needle: String) -> SearchHit? {
        let name = video.movieURL.lastPathComponent
        let stem = video.movieURL.deletingPathExtension().lastPathComponent
        guard
            name.localizedStandardContains(needle) || stem.localizedStandardContains(needle)
                || video.title.localizedStandardContains(needle)
        else { return nil }
        return SearchHit(
            videoID: video.id, videoTitle: video.title,
            cue: TranscriptCue(
                id: Int.min, startSeconds: 0, endSeconds: 0,
                startLabel: "00:00:00,000", endLabel: "00:00:00,000", text: name))
    }
}
