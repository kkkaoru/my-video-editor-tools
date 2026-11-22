import AppKit
import CoreGraphics
import Foundation
import Testing

@testable import TranscriptViewer

/// The crop window applied to playback: the player shows the window alone, enlarged and centred
/// (user, 2026-11-21).
@MainActor
struct CropZoomTests {
    let frame = (width: 3840, height: 2160)
    let size = CGSize(width: 800, height: 600)

    /// Where the window lands in the box once the player is enlarged and placed.
    func windowInBox(_ window: CropWindow) -> CGRect {
        let player = CropZoom.playerFrame(window: window, frame: frame, in: size)
        let shown = CropZoom.displayRect(frame: frame, in: size)
        let scale = shown.width / CGFloat(frame.width)
        let factor = player.width / size.width
        return CGRect(
            x: player.minX + (shown.minX + CGFloat(window.x) * scale) * factor,
            y: player.minY + (shown.minY + CGFloat(window.y) * scale) * factor,
            width: CGFloat(window.width) * scale * factor,
            height: CGFloat(window.height) * scale * factor)
    }

    @Test func theWholeFrameIsLetteredIntoTheBox() {
        let shown = CropZoom.displayRect(frame: frame, in: size)
        #expect(abs(shown.width - 800) < 0.5)
        #expect(abs(shown.height - 450) < 0.5)
        #expect(abs(shown.midY - 300) < 0.5)
        #expect(CropZoom.displayRect(frame: frame, in: .zero) == .zero)
    }

    @Test func thePlayerIsEnlargedSoTheWindowFillsTheBox() throws {
        let window = try #require(CropWindow.centered(width: frame.width, height: frame.height))
        let player = CropZoom.playerFrame(window: window, frame: frame, in: size)
        // The window is 9:16, so it fills the box's height and the player is enlarged past it.
        #expect(player.width > size.width)
        #expect(player.height > size.height)
        let box = windowInBox(window)
        #expect(abs(box.midX - size.width / 2) < 0.5)
        #expect(abs(box.midY - size.height / 2) < 0.5)
        #expect(abs(box.height - size.height) < 0.5)
        #expect(abs(box.width / box.height - CropWindow.aspect) < 0.01)
    }

    @Test func aNarrowWindowIsEnlargedMoreThanAWideOne() throws {
        let widest = try #require(
            CropWindow.centered(width: frame.width, height: frame.height))
        let narrow = widest.resized(width: 300, frameWidth: frame.width, frameHeight: frame.height)
        let wide = windowInBox(widest)
        let small = windowInBox(narrow)
        // Both fill the box and sit centred: the same shape, so the same box, from fewer pixels.
        #expect(abs(small.midX - size.width / 2) < 0.5)
        #expect(abs(small.height - size.height) < 0.5)
        #expect(abs(wide.height - size.height) < 0.5)
        let narrowPlayer = CropZoom.playerFrame(window: narrow, frame: frame, in: size)
        let widePlayer = CropZoom.playerFrame(window: widest, frame: frame, in: size)
        #expect(narrowPlayer.width > widePlayer.width)
    }

    @Test func theWindowDrawnWhileAdjustingIsTheMoviesPixels() throws {
        let window = CropWindow(x: 0, y: 0, width: 608, height: 1080)
        let rect = CropZoom.windowRect(
            window: window, frame: (width: 1920, height: 1080),
            in: CGSize(width: 960, height: 540))
        #expect(abs(rect.minX) < 0.5)
        #expect(abs(rect.minY) < 0.5)
        #expect(abs(rect.width - 304) < 0.5)
        #expect(abs(rect.height - 540) < 0.5)
    }

    @Test func aWindowOnTheSideIsShownCentredToo() throws {
        let centred = try #require(
            CropWindow.centered(width: frame.width, height: frame.height))
        let left = centred.moved(
            dx: -10_000, dy: 0, frameWidth: frame.width, frameHeight: frame.height)
        let box = windowInBox(left)
        #expect(abs(box.midX - size.width / 2) < 0.5)
        #expect(abs(box.midY - size.height / 2) < 0.5)
    }

    @Test func thePlayerShowsTheWholeFrameWhileTheRangeIsAdjusted() {
        let content = NSView(frame: CGRect(origin: .zero, size: size))
        let zoom = CropZoomView(content: content)
        zoom.frame = CGRect(origin: .zero, size: size)
        zoom.frameSize = frame
        zoom.cropWindow = nil
        zoom.layout()
        #expect(content.frame == zoom.bounds)
    }

    @Test func theOverlayTakesTheMouseInsideTheWindowOnly() throws {
        let window = try #require(CropWindow.centered(width: frame.width, height: frame.height))
        let overlay = CropOverlayView(frame: CGRect(origin: .zero, size: size))
        overlay.frameSize = frame
        overlay.cropWindow = window
        let box = CropZoom.windowRect(window: window, frame: frame, in: size)
        #expect(overlay.hitTest(NSPoint(x: box.midX, y: box.midY)) === overlay)
        #expect(overlay.hitTest(NSPoint(x: box.minX - 4, y: box.midY)) !== overlay)
        overlay.isHidden = true
        #expect(overlay.hitTest(NSPoint(x: box.midX, y: box.midY)) !== overlay)
    }

    @Test func aDragMovesTheWindowInMoviePixels() throws {
        let window = try #require(CropWindow.centered(width: frame.width, height: frame.height))
        let overlay = CropOverlayView(frame: CGRect(origin: .zero, size: size))
        overlay.frameSize = frame
        overlay.cropWindow = window
        var moved: CropWindow?
        overlay.moved = { moved = $0 }
        // The picture is 800 points wide for 3840 pixels: 40 points are 192 pixels.
        overlay.mouseDown(with: mouse(.leftMouseDown, at: NSPoint(x: 400, y: 300)))
        overlay.mouseDragged(with: mouse(.leftMouseDragged, at: NSPoint(x: 440, y: 300)))
        overlay.mouseUp(with: mouse(.leftMouseUp, at: NSPoint(x: 440, y: 300)))
        let result = try #require(moved)
        #expect(abs(result.x - (window.x + 192)) <= 2)
        #expect(result.width == window.width)
    }

    /// A mouse event at `point`, in the overlay's own (flipped) coordinates.
    private func mouse(_ type: NSEvent.EventType, at point: NSPoint) -> NSEvent {
        NSEvent.mouseEvent(
            with: type, location: point, modifierFlags: [], timestamp: 0,
            windowNumber: 0, context: nil, eventNumber: 0, clickCount: 1, pressure: 1)!
    }
}
