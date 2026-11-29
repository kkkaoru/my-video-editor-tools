import CoreGraphics
import Foundation
import Testing

@testable import TranscriptViewer

/// Records the frames a test's maker was asked for (the maker is `@Sendable`).
actor FrameAsked {
    private(set) var moments: [Double] = []
    func add(_ seconds: Double) { moments.append(seconds) }
}

/// A synthetic frame, for a maker that must return something: 8×8 RGBA.
func thumbnailCanvas() -> CGImage? {
    CGContext(
        data: nil, width: 8, height: 8, bitsPerComponent: 8, bytesPerRow: 32,
        space: CGColorSpace(name: CGColorSpace.sRGB)!,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
    )?.makeImage()
}

/// A search result's own timestamp frame: made once per moment, and only after the row that
/// asks for it has stayed on screen.
@MainActor
struct VideoThumbnailsTests {
    private static let movie = URL(fileURLWithPath: "/m/hit.mp4")

    @Test func aMomentIsMadeOnceAndAnotherMomentGetsItsOwn() async throws {
        let model = VideoThumbnails()
        let asked = FrameAsked()
        model.delay = .zero
        model.make = { _, seconds in
            await asked.add(seconds)
            return thumbnailCanvas()
        }
        await model.load(Self.movie, at: 12.7)
        // A hit a fraction of a second later is the same whole second, so the frame is reused.
        await model.load(Self.movie, at: 12.2)
        #expect(await asked.moments == [12])
        #expect(model.image(for: Self.movie, at: 12.9) != nil)
        await model.load(Self.movie, at: 40)
        #expect(await asked.moments == [12, 40])
        #expect(model.image(for: Self.movie, at: 40.5) != nil)
        #expect(model.image(for: Self.movie, at: 41) == nil)
    }

    @Test func anUnreadableMovieIsAskedForOnceAndStaysBlank() async {
        let model = VideoThumbnails()
        let asked = FrameAsked()
        model.delay = .zero
        model.make = { _, seconds in
            await asked.add(seconds)
            return nil
        }
        await model.load(Self.movie, at: 5)
        await model.load(Self.movie, at: 5)
        #expect(await asked.moments == [5])
        #expect(model.image(for: Self.movie, at: 5) == nil)
    }

    /// The delay is what keeps a result that is only scrolled past from being decoded at all.
    @Test(.timeLimit(.minutes(1))) func aRowThatLeavesBeforeTheDelayMakesNothing() async {
        let model = VideoThumbnails()
        let asked = FrameAsked()
        model.delay = .seconds(30)
        model.make = { _, seconds in
            await asked.add(seconds)
            return thumbnailCanvas()
        }
        let task = Task { await model.load(Self.movie, at: 5) }
        await Task.yield()
        task.cancel()
        await task.value
        #expect(await asked.moments.isEmpty)
        #expect(model.image(for: Self.movie, at: 5) == nil)
    }

    /// Every result's picture is drawn in the same window, whatever shape its movie is: 16:9,
    /// exactly, so the ratio is compared as the whole numbers it is.
    @Test func everyResultIsDrawnAtOneAspectRatio() {
        let width = SearchThumbnail.width
        let height = SearchThumbnail.height
        #expect(width * 9 == height * 16, "\(width)x\(height)")
    }

    /// The real decode: the frame is the movie's own picture at that moment, scaled to a row's
    /// box, and a movie that cannot be read has none.
    @Test(.timeLimit(.minutes(2))) func theFrameIsTheMoviesOwnPicture() async throws {
        let folder = try transcriptTestWorkRoot().appending(path: "thumb-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: folder) } }
        let movie = folder.appending(path: "movie.mp4")
        try await GoalRequirementsTests.writeMovie(movie, seconds: 2)
        let image = try #require(await VideoThumbnails.frame(of: movie, at: 1))
        #expect(image.height == 108)
        #expect(image.width <= 192)
        let missing = folder.appending(path: "missing.mp4")
        #expect(await VideoThumbnails.frame(of: missing, at: 1) == nil)
    }
}
