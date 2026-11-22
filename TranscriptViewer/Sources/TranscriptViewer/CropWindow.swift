import AVFoundation
import CaptionRender
import Foundation

/// The 9:16 window a landscape movie is written as: pixels of the movie's own frame, kept beside
/// the movie so the export and another group's reference of it agree (user, 2026-11-21).
struct CropWindow: Codable, Equatable, Sendable {
    var x: Int
    var y: Int
    var width: Int
    var height: Int

    /// The window's shape, width over height: the shape of the movie written from it.
    static let aspect = 9.0 / 16.0

    var crop: CaptionCropRect {
        CaptionCropRect(x: x, y: y, width: width, height: height)
    }

    var isNarrow: Bool { Double(width) / Double(max(height, 1)) < 1 }

    /// The largest 9:16 window centred in a `width` × `height` frame; nil unless it is landscape
    /// (a portrait movie is already 9:16 or narrower and needs no crop).
    static func centered(width frameWidth: Int, height frameHeight: Int) -> CropWindow? {
        guard frameWidth > frameHeight, frameHeight >= 2 else { return nil }
        return window(
            width: Int((Double(frameHeight) * aspect).rounded()), centerX: frameWidth / 2,
            centerY: frameHeight / 2, frameWidth: frameWidth, frameHeight: frameHeight)
    }

    /// A 9:16 window of `width` pixels around (centerX, centerY), kept inside the frame.
    static func window(
        width wanted: Int, centerX: Int, centerY: Int, frameWidth: Int, frameHeight: Int
    ) -> CropWindow? {
        guard frameWidth > 2, frameHeight > 2 else { return nil }
        let width = max(2, min(even(wanted), even(frameWidth), even(frameHeight * 9 / 16)))
        let height = max(2, min(even(Int((Double(width) / aspect).rounded())), even(frameHeight)))
        let x = min(max(0, centerX - width / 2), frameWidth - width)
        let y = min(max(0, centerY - height / 2), frameHeight - height)
        return CropWindow(x: x, y: y, width: width, height: height)
    }

    /// The same window moved by a drag in pixels, kept inside the frame.
    func moved(dx: Int, dy: Int, frameWidth: Int, frameHeight: Int) -> CropWindow {
        CropWindow(
            x: min(max(0, x + dx), max(0, frameWidth - width)),
            y: min(max(0, y + dy), max(0, frameHeight - height)),
            width: width, height: height)
    }

    /// The same window resized to `width` pixels, keeping its centre and its 9:16 shape.
    func resized(width wanted: Int, frameWidth: Int, frameHeight: Int) -> CropWindow {
        Self.window(
            width: wanted, centerX: x + width / 2, centerY: y + height / 2,
            frameWidth: frameWidth, frameHeight: frameHeight) ?? self
    }

    private static func even(_ value: Int) -> Int { max(2, value - value % 2) }
}

/// The movie's crop sidecar, `<stem>.crop.json`, beside it like its groups and its BGM mark.
enum CropSettings {
    static let filename = ".crop.json"

    static func url(of movie: URL) -> URL { LoopClipFiles.sidecar(of: movie, filename) }

    static func load(_ movie: URL) -> CropWindow? {
        guard let data = try? Data(contentsOf: url(of: movie)) else { return nil }
        return try? JSONDecoder().decode(CropWindow.self, from: data)
    }

    /// Writes the window, or removes the sidecar when the movie is not cropped.
    static func save(_ window: CropWindow?, for movie: URL) throws {
        let url = url(of: movie)
        guard let window else {
            try? FileManager.default.removeItem(at: url)
            return
        }
        let data = try JSONEncoder().encode(window)
        try data.write(to: url, options: .atomic)
    }

    /// The frame size a movie is cropped on: its first video track, upright.
    static func frameSize(of movie: URL) async -> (width: Int, height: Int)? {
        guard let track = try? await AVURLAsset(url: movie).loadTracks(withMediaType: .video).first,
            let size = try? await track.load(.naturalSize),
            let transform = try? await track.load(.preferredTransform)
        else { return nil }
        let upright = size.applying(transform)
        return (
            Int(abs(upright.width).rounded()), Int(abs(upright.height).rounded())
        )
    }
}
