import Foundation
import Testing

@testable import TranscriptViewer

/// The 9:16 window a landscape movie is written as: its shape, its bounds and its sidecar
/// (user, 2026-11-21).
struct CropWindowTests {
    let frame = (width: 1920, height: 1080)

    /// Even pixels and 9:16 to within the rounding of whole pixels.
    func isNarrow(_ window: CropWindow) -> Bool {
        window.width % 2 == 0 && window.height % 2 == 0
            && abs(Double(window.width) / Double(window.height) - CropWindow.aspect) < 0.01
    }

    @Test func theCentredWindowIsNineBySixteenInsideTheFrame() throws {
        let window = try #require(CropWindow.centered(width: frame.width, height: frame.height))
        #expect(isNarrow(window))
        #expect(window.crop.fits(width: frame.width, height: frame.height))
        // Centred: as much picture on either side as the pixels allow.
        #expect(abs(window.x - (frame.width - window.width) / 2) <= 1)
        #expect(abs(window.y - (frame.height - window.height) / 2) <= 1)
    }

    @Test func aPortraitOrSquareFrameNeedsNoCrop() {
        #expect(CropWindow.centered(width: 1080, height: 1920) == nil)
        #expect(CropWindow.centered(width: 1080, height: 1080) == nil)
        #expect(CropWindow.centered(width: 0, height: 0) == nil)
    }

    @Test func movingTheWindowKeepsItInsideTheFrame() {
        let window = CropWindow(x: 656, y: 0, width: 608, height: 1080)
        #expect(window.moved(dx: -1000, dy: 0, frameWidth: 1920, frameHeight: 1080).x == 0)
        #expect(window.moved(dx: 5000, dy: 0, frameWidth: 1920, frameHeight: 1080).x == 1312)
        // A window as tall as the frame cannot move down.
        #expect(window.moved(dx: 0, dy: 100, frameWidth: 1920, frameHeight: 1080).y == 0)
        let short = CropWindow(x: 656, y: 100, width: 608, height: 800)
        #expect(short.moved(dx: 0, dy: 40, frameWidth: 1920, frameHeight: 1080).y == 140)
        #expect(short.moved(dx: 0, dy: 900, frameWidth: 1920, frameHeight: 1080).y == 280)
    }

    @Test func resizingKeepsTheNineBySixteenShapeAndTheCentre() {
        let window = CropWindow(x: 656, y: 0, width: 608, height: 1080)
        let smaller = window.resized(width: 300, frameWidth: 1920, frameHeight: 1080)
        #expect(smaller.width == 300)
        #expect(isNarrow(smaller))
        #expect(abs((smaller.x + smaller.width / 2) - (window.x + window.width / 2)) <= 2)
        // Never wider than the frame allows, and never below a couple of pixels.
        let widest = window.resized(width: 4000, frameWidth: 1920, frameHeight: 1080)
        #expect(widest.width < 1920)
        #expect(isNarrow(widest))
        #expect(window.resized(width: 2, frameWidth: 1920, frameHeight: 1080).width == 2)
    }

    @Test func theWindowMustSitInsideItsFrame() {
        let window = CropWindow(x: 656, y: 0, width: 608, height: 1080)
        #expect(window.crop.fits(width: 1920, height: 1080))
        #expect(!window.crop.fits(width: 1200, height: 1080))
        #expect(!window.crop.fits(width: 1920, height: 1000))
        #expect(window.isNarrow)
        #expect(!CropWindow(x: 0, y: 0, width: 1080, height: 1080).isNarrow)
    }

    @Test func theSidecarIsWrittenBesideTheMovieAndRemovedWhenUncropped() throws {
        let folder = FileManager.default.temporaryDirectory
            .appending(path: "crop-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let movie = folder.appending(path: "2026-10-16_10-59-17_JST_x-Tesla-1.mp4")
        try Data().write(to: movie)
        #expect(CropSettings.load(movie) == nil)
        let window = CropWindow(x: 656, y: 0, width: 608, height: 1080)
        try CropSettings.save(window, for: movie)
        #expect(
            CropSettings.url(of: movie).lastPathComponent
                == "2026-10-16_10-59-17_JST_x-Tesla-1.crop.json")
        #expect(CropSettings.load(movie) == window)
        try CropSettings.save(nil, for: movie)
        #expect(CropSettings.load(movie) == nil)
        #expect(!FileManager.default.fileExists(atPath: CropSettings.url(of: movie).path))
    }
}
