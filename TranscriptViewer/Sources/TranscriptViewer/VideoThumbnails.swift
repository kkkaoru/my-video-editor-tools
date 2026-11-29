import AVFoundation
import CoreGraphics
import Foundation
import Observation

/// Each movie's frame at a search hit's moment, made once per whole second and kept: a redraw, a
/// second hit in the same second, or the same movie searched again costs nothing.
///
/// A frame is made only when a row asks for one, and only after that row has stayed on screen for
/// `delay`, so scrolling past a result or typing a new query never starts the work (user,
/// 2026-11-27). A movie that cannot be read is asked for once and then left blank.
@MainActor @Observable
final class VideoThumbnails {
    /// One movie's frame, bucketed to its whole second.
    struct Key: Hashable {
        let movie: URL
        let second: Int
    }

    /// The frames made so far, by key; a row draws its own as soon as it is here.
    private(set) var images: [Key: CGImage] = [:]
    /// Keys already asked for, so an unreadable movie is not retried on every redraw.
    private var asked: Set<Key> = []
    /// How long a row must stay visible before its frame is made: a row that scrolls away
    /// cancels its own request during this wait.
    @ObservationIgnored var delay: Duration = .milliseconds(150)
    /// Makes one frame; replaced in tests.
    @ObservationIgnored var make: @Sendable (URL, Double) async -> CGImage? = VideoThumbnails.frame

    /// This moment's frame, or nil while it is still to come.
    func image(for movie: URL, at seconds: Double) -> CGImage? {
        images[Self.key(movie, seconds)]
    }

    /// Makes this moment's frame unless it is already here or was asked for before.
    func load(_ movie: URL, at seconds: Double) async {
        let key = Self.key(movie, seconds)
        guard images[key] == nil, !asked.contains(key) else { return }
        try? await Task.sleep(for: delay)
        guard !Task.isCancelled, !asked.contains(key) else { return }
        guard let image = await make(movie, Double(key.second)) else {
            // A decode cut short says nothing about the movie: the row asks again next time it
            // appears, where an unreadable movie is left alone.
            if !Task.isCancelled { asked.insert(key) }
            return
        }
        asked.insert(key)
        images[key] = image
    }

    private static func key(_ movie: URL, _ seconds: Double) -> Key {
        Key(movie: movie, second: Int(max(0, seconds).rounded(.down)))
    }

    /// The movie's own frame at `seconds`, upright, small enough for a row.
    nonisolated static func frame(of movie: URL, at seconds: Double) async -> CGImage? {
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: movie))
        generator.appliesPreferredTrackTransform = true
        generator.maximumSize = CGSize(width: 192, height: 108)
        // A frame within half a second is the moment the row names, and exact seeking costs far
        // more than a row's picture is worth.
        generator.requestedTimeToleranceBefore = CMTime(seconds: 0.5, preferredTimescale: 600)
        generator.requestedTimeToleranceAfter = CMTime(seconds: 0.5, preferredTimescale: 600)
        return try? await generator.image(
            at: CMTime(seconds: max(0, seconds), preferredTimescale: 600)
        ).image
    }
}
