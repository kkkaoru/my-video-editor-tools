import AVFoundation
import Foundation
import Observation
import TranscriptCore

/// Each video's length, measured once per launch and shown in the list and the search results.
///
/// A movie that cannot be read is simply absent: the row then shows no length instead of a zero.
@MainActor @Observable
final class VideoDurations {
    /// Seconds by movie URL.
    private(set) var seconds: [URL: Double] = [:]
    /// Measures one movie; replaced in tests.
    @ObservationIgnored var measure: @Sendable (URL) async -> Double? = VideoDurations.length

    /// The movie's own duration; nil for a file that is missing, still being written or unplayable.
    nonisolated static func length(of movie: URL) async -> Double? {
        let duration = try? await AVURLAsset(url: movie).load(.duration).seconds
        guard let duration, duration.isFinite, duration > 0 else { return nil }
        return duration
    }

    /// `4:05`, or `1:23:45` once there is an hour: the same shape in the list and the results.
    nonisolated static func label(_ seconds: Double) -> String {
        let total = max(0, Int(seconds.rounded()))
        let hours = total / 3600
        let minutes = (total % 3600) / 60
        return hours > 0
            ? String(format: "%d:%02d:%02d", hours, minutes, total % 60)
            : String(format: "%d:%02d", minutes, total % 60)
    }

    func label(for movie: URL) -> String? {
        seconds[movie].map(Self.label)
    }

    /// Measures every movie not measured yet, in order, stopping when the caller is cancelled.
    func load(_ videos: [VideoTranscript]) async {
        for movie in videos.map(\.movieURL) where seconds[movie] == nil {
            if Task.isCancelled { return }
            if let found = await measure(movie) { seconds[movie] = found }
        }
    }
}
