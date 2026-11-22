import Foundation

/// How the video list is ordered: by broadcast start or by the movie file's creation date,
/// newest or oldest first.
public enum VideoOrder {
    public enum Key: String, CaseIterable, Sendable {
        case broadcast
        case fileCreation
    }

    /// `videos` by `key`, newest or oldest first. A video without that date (an unknown broadcast
    /// start, a movie file that cannot be read) comes after the dated ones either way, and videos
    /// with equal dates keep the order of their movie paths.
    public static func sorted(
        _ videos: [VideoTranscript], by key: Key, newestFirst: Bool, created: [URL: Date]
    ) -> [VideoTranscript] {
        switch key {
        case .broadcast:
            videos.sorted {
                precedes(
                    (date: $0.broadcastStartJST, path: $0.movieURL.path),
                    (date: $1.broadcastStartJST, path: $1.movieURL.path),
                    newestFirst: newestFirst)
            }
        case .fileCreation:
            videos.sorted {
                precedes(
                    (date: created[$0.movieURL], path: $0.movieURL.path),
                    (date: created[$1.movieURL], path: $1.movieURL.path),
                    newestFirst: newestFirst)
            }
        }
    }

    /// Each readable movie file's creation date, keyed by its URL.
    public static func creationDates(of videos: [VideoTranscript]) -> [URL: Date] {
        var dates: [URL: Date] = [:]
        for video in videos {
            dates[video.movieURL] = creationDate(of: video.movieURL)
        }
        return dates
    }

    /// The file's creation date, or `nil` when it cannot be read: an R2-only delivery or a
    /// detached volume has no file here, and its video is listed after the dated ones.
    static func creationDate(of file: URL) -> Date? {
        do {
            return try file.resourceValues(forKeys: [.creationDateKey]).creationDate
        } catch {
            return nil
        }
    }

    /// Dated before undated, then the newer (or older) date, then the path.
    private static func precedes<Stamp: Comparable>(
        _ left: (date: Stamp?, path: String), _ right: (date: Stamp?, path: String),
        newestFirst: Bool
    ) -> Bool {
        switch (left.date, right.date) {
        case (let leftDate?, let rightDate?) where leftDate != rightDate:
            newestFirst ? leftDate > rightDate : leftDate < rightDate
        case (.some, .none):
            true
        case (.none, .some):
            false
        default:
            left.path < right.path
        }
    }
}
