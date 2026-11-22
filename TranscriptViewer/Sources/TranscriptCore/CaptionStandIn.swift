import CoreGraphics
import Foundation

/// An image shown in the caption column while no caption is on screen.
public enum CaptionStandIn {
    public static let suffix = ".caption-stand-in.png"
    public static let marshmallowSuffix = ".marshmallow.png"
    public static let marshmallowSidecarSuffix = ".marshmallow.json"
    /// How long the image fades in and out.
    public static let fadeSeconds = 0.35

    /// Interval and layout metadata written beside a delivery by `python -m replay.marshmallow`.
    public struct MarshmallowSidecar: Codable, Equatable, Sendable {
        public struct Interval: Codable, Equatable, Sendable {
            public var startFrame: Int
            public var endFrame: Int
            public var hidesCaptions: Bool?

            public init(startFrame: Int, endFrame: Int, hidesCaptions: Bool? = true) {
                self.startFrame = startFrame
                self.endFrame = endFrame
                self.hidesCaptions = hidesCaptions
            }
        }

        public var version: Int
        public var movie: String
        public var image: String
        public var text: String?
        public var textShare: Double?
        public var spacing: Double?
        public var textInset: Double?
        public var enabled: Bool?
        public var width: Int
        public var height: Int
        public var rate: Int
        public var safeLeft: Int
        public var safeRight: Int
        public var safeTop: Int
        public var intervals: [Interval]
    }

    public static func url(beside movie: URL) -> URL {
        movie.deletingLastPathComponent().appending(
            path: movie.deletingPathExtension().lastPathComponent + suffix)
    }

    public static func marshmallowURL(beside movie: URL) -> URL {
        movie.deletingLastPathComponent().appending(
            path: movie.deletingPathExtension().lastPathComponent + marshmallowSuffix)
    }

    public static func marshmallowSidecarURL(beside movie: URL) -> URL {
        movie.deletingLastPathComponent().appending(
            path: movie.deletingPathExtension().lastPathComponent + marshmallowSidecarSuffix)
    }

    /// Places an image of `(imageWidth, imageHeight)` at the top safe zone (`safeTop`),
    /// spanning 100% of the inside of the left and right safe zones (`width - safeLeft - safeRight`),
    /// centred horizontally between them, while preserving its aspect ratio.
    public static func topSafeZoneSlot(
        width: Int, height: Int, safeLeft: Int, safeRight: Int, safeTop: Int,
        imageWidth: Int, imageHeight: Int
    ) -> CGRect {
        let left = Double(max(0, safeLeft))
        let right = Double(max(0, safeRight))
        let top = Double(max(0, safeTop))
        let safeWidth = max(1, Double(width) - left - right)
        let wantedHeight =
            (safeWidth * Double(max(1, imageHeight)) / Double(max(1, imageWidth))).rounded()
        let maxHeight = max(1, Double(height) - top)
        if wantedHeight <= maxHeight {
            return CGRect(x: left, y: top, width: safeWidth, height: wantedHeight)
        }
        let cardWidth =
            (maxHeight * Double(max(1, imageWidth)) / Double(max(1, imageHeight))).rounded()
        return CGRect(
            x: left + (safeWidth - cardWidth) / 2, y: top, width: cardWidth, height: maxHeight)
    }

    /// The open area between the title logo and the characters, in top-left canvas pixels.
    /// The image is drawn aspect-fit in this rect, so it stays centred and as large as that gap.
    public static func slot(width: Int, height: Int, logoBox: [Int]?) -> CGRect {
        let logoBottom =
            logoBox.flatMap { box -> Double? in
                guard box.count == 4 else { return nil }
                return Double(box[1] + box[3])
            } ?? Double(height) * 24 / 100
        let top = logoBottom + 16
        let bottom = Double(height) * 2 / 3 - 16
        let side = 24.0
        return CGRect(
            x: side, y: top, width: max(1, Double(width) - side * 2), height: max(1, bottom - top))
    }
}
