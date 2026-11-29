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

    /// Where a clip's registered image sits on the frame: the clip group's own corner, centred
    /// until the user moves it (user, 2026-11-22).
    public enum Anchor: String, CaseIterable, Codable, Sendable {
        case topLeft, top, topRight, left, center, right, bottomLeft, bottom, bottomRight

        public enum Horizontal: String, CaseIterable, Sendable {
            case left, center, right

            public var label: String {
                switch self {
                case .left: "左"
                case .center: "中央"
                case .right: "右"
                }
            }
        }

        public enum Vertical: String, CaseIterable, Sendable {
            case top, center, bottom

            public var label: String {
                switch self {
                case .top: "上"
                case .center: "中央"
                case .bottom: "下"
                }
            }
        }

        public var horizontal: Horizontal {
            switch self {
            case .topLeft, .left, .bottomLeft: .left
            case .top, .center, .bottom: .center
            case .topRight, .right, .bottomRight: .right
            }
        }

        public var vertical: Vertical {
            switch self {
            case .topLeft, .top, .topRight: .top
            case .left, .center, .right: .center
            case .bottomLeft, .bottom, .bottomRight: .bottom
            }
        }

        public init(horizontal: Horizontal, vertical: Vertical) {
            self =
                Self.allCases.first {
                    $0.horizontal == horizontal && $0.vertical == vertical
                } ?? .center
        }

        public var label: String {
            switch self {
            case .topLeft: "左上"
            case .top: "上"
            case .topRight: "右上"
            case .left: "左"
            case .center: "中央"
            case .right: "右"
            case .bottomLeft: "左下"
            case .bottom: "下"
            case .bottomRight: "右下"
            }
        }
    }

    /// The rect an image of `(imageWidth, imageHeight)` occupies on a `width`x`height` canvas:
    /// fitted, in aspect, inside the safe area, placed at `anchor`, then scaled about its centre
    /// and nudged by `offsetX`/`offsetY` (fractions of the canvas). Centred by default.
    public static func imageSlot(
        width: Int, height: Int, imageWidth: Int, imageHeight: Int,
        anchor: Anchor = .center, scale: Double = 1, offsetX: Double = 0, offsetY: Double = 0
    ) -> CGRect {
        let canvasWidth = Double(max(1, width))
        let canvasHeight = Double(max(1, height))
        let inset = 0.04
        let area = CGRect(
            x: canvasWidth * inset, y: canvasHeight * inset,
            width: canvasWidth * (1 - inset * 2), height: canvasHeight * (1 - inset * 2))
        // The image is fitted into a share of the area, not all of it: an image that filled one
        // side could not be moved to a corner, and the group's position picker would do nothing
        // (user, 2026-11-22).
        let share = 0.6
        let fitArea = CGRect(
            x: area.midX - area.width * share / 2, y: area.midY - area.height * share / 2,
            width: area.width * share, height: area.height * share)
        let ratio = Double(max(1, imageWidth)) / Double(max(1, imageHeight))
        var fitted = CGSize(
            width: fitArea.width, height: (fitArea.width / ratio).rounded())
        if fitted.height > fitArea.height {
            fitted = CGSize(width: (fitArea.height * ratio).rounded(), height: fitArea.height)
        }
        let chosen = min(max(scale.isFinite ? scale : 1, 0.1), 2)
        let size = CGSize(
            width: max(1, fitted.width * chosen), height: max(1, fitted.height * chosen))
        let x: Double =
            switch anchor.horizontal {
            case .left: area.minX
            case .center: area.midX - size.width / 2
            case .right: area.maxX - size.width
            }
        let y: Double =
            switch anchor.vertical {
            case .top: area.minY
            case .center: area.midY - size.height / 2
            case .bottom: area.maxY - size.height
            }
        let nudgeX = (offsetX.isFinite ? offsetX : 0) * canvasWidth
        let nudgeY = (offsetY.isFinite ? offsetY : 0) * canvasHeight
        return CGRect(
            x: (x + nudgeX).rounded(), y: (y + nudgeY).rounded(),
            width: size.width.rounded(), height: size.height.rounded())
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
