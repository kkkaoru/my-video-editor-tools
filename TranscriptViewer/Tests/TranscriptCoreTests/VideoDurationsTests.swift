import Foundation
import Testing

@testable import TranscriptCore
@testable import TranscriptViewer

/// Counts the movies a test's measurer was asked for (the measurer is `@Sendable`).
actor DurationAsked {
    private(set) var movies: [URL] = []
    func add(_ movie: URL) { movies.append(movie) }
}

/// Video lengths in the list and the search results.
@MainActor
struct VideoDurationsTests {
    static func video(_ name: String) -> VideoTranscript {
        let movie = URL(fileURLWithPath: "/m/\(name).mp4")
        return VideoTranscript(title: name, movieURL: movie, transcriptURL: movie, cues: [])
    }

    @Test func aLengthReadsAsMinutesUntilThereIsAnHour() {
        #expect(VideoDurations.label(0) == "0:00")
        #expect(VideoDurations.label(245) == "4:05")
        #expect(VideoDurations.label(59.6) == "1:00")
        #expect(VideoDurations.label(3600) == "1:00:00")
        #expect(VideoDurations.label(5025) == "1:23:45")
        #expect(VideoDurations.label(-5) == "0:00")
    }

    @Test func eachMovieIsMeasuredOnceAndAnUnreadableOneStaysBlank() async {
        let durations = VideoDurations()
        let asked = DurationAsked()
        durations.measure = { movie in
            await asked.add(movie)
            return movie.lastPathComponent.hasPrefix("broken") ? nil : 125
        }
        await durations.load([Self.video("first"), Self.video("broken"), Self.video("first")])
        #expect(await asked.movies.count == 2)  // the repeated movie is not measured twice
        #expect(durations.label(for: Self.video("first").movieURL) == "2:05")
        #expect(durations.label(for: Self.video("broken").movieURL) == nil)

        // A second listing measures only what is new.
        await durations.load([Self.video("first"), Self.video("second")])
        #expect(await asked.movies.count == 3)
        #expect(durations.label(for: Self.video("second").movieURL) == "2:05")
    }

    @Test func theSearchResultShowsItsVideosLength() async {
        let durations = VideoDurations()
        durations.measure = { _ in 3725 }
        await durations.load([Self.video("hit")])
        #expect(durations.label(for: Self.video("hit").movieURL) == "1:02:05")
    }
}
