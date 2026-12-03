import CoreGraphics
import Foundation

public enum LayerManifestError: Error, Equatable, LocalizedError {
    case unreadable(String)
    case invalid(String)

    public var errorDescription: String? {
        switch self {
        case .unreadable(let detail): "レイヤー情報を読み込めません: \(detail)"
        case .invalid(let detail): "レイヤー情報が不正です: \(detail)"
        }
    }
}

/// A delivery's separated layers (`layers.json`, written beside the movie by
/// `replay.source_layers`): the canvas, and each layer's file, place and size.
///
/// The character layer carries its mask in a second grayscale movie (`alpha`), because this
/// pipeline's HEVC encoder drops an alpha channel. Playing or exporting the layers stacks them
/// in order, background first, over the canvas; a layer hangs past the canvas edge where its
/// place says so, as the bust panel does at the bottom.
public struct LayerManifest: Sendable, Equatable {
    public struct Layer: Sendable, Equatable {
        /// `background` or `character`; the role a reader stacks by, not a filename.
        public let role: String
        /// The layer's movie, relative to the manifest.
        public let path: String
        /// The grayscale movie whose luma is this layer's alpha; nil for an opaque layer.
        public let alpha: String?
        /// The layer's top-left corner in canvas pixels, measured from the canvas' top-left.
        public let offset: CGPoint
        public let size: CGSize

        public init(role: String, path: String, alpha: String?, offset: CGPoint, size: CGSize) {
            self.role = role
            self.path = path
            self.alpha = alpha
            self.offset = offset
            self.size = size
        }

        /// The layer's place in Core Image's bottom-left origin, for the canvas' height.
        public func origin(canvasHeight: CGFloat) -> CGPoint {
            CGPoint(x: offset.x, y: canvasHeight - offset.y - size.height)
        }
    }

    /// The file `replay.source_layers` writes beside the movie it belongs to.
    public static let fileName = "layers.json"
    static let maximumBytes = 4 << 20

    public let canvas: CGSize
    /// Frames a second the layers are drawn at.
    public let rate: Double
    /// The layer whose audio the stack plays; nil for a silent stack.
    public let audio: String?
    /// The layers in stack order: the first is drawn under the last.
    public let layers: [Layer]

    public init(canvas: CGSize, rate: Double, audio: String?, layers: [Layer]) {
        self.canvas = canvas
        self.rate = rate
        self.audio = audio
        self.layers = layers
    }

    /// The manifest beside `movie`, or nil when the movie has no separated layers.
    public static func load(beside movie: URL) throws -> LayerManifest? {
        let url = movie.deletingLastPathComponent().appending(path: fileName)
        guard FileManager.default.fileExists(atPath: url.path(percentEncoded: false)) else {
            return nil
        }
        let data: Data
        do {
            data = try Data(contentsOf: url)
        } catch {
            throw LayerManifestError.unreadable(error.localizedDescription)
        }
        guard data.count <= maximumBytes else {
            throw LayerManifestError.invalid("layers.json is larger than \(maximumBytes) bytes")
        }
        let decoded: Any
        do {
            decoded = try JSONSerialization.jsonObject(with: data)
        } catch {
            throw LayerManifestError.unreadable(error.localizedDescription)
        }
        guard let root = decoded as? [String: Any] else {
            throw LayerManifestError.invalid("the manifest is not an object")
        }
        let canvas = try size(root["canvas"], "canvas")
        guard canvas.width > 0, canvas.height > 0 else {
            throw LayerManifestError.invalid("the canvas has no area")
        }
        guard let rows = root["layers"] as? [[String: Any]], rows.count >= 2 else {
            throw LayerManifestError.invalid("the manifest lists a background and a character")
        }
        let layers = try rows.map(layer)
        let roles = layers.map(\.role)
        guard roles.first == "background", Set(roles).count == roles.count else {
            throw LayerManifestError.invalid("the background is the first layer and each role once")
        }
        return LayerManifest(
            canvas: canvas,
            rate: try rate(root["rate"]),
            audio: root["audio"] as? String,
            layers: layers
        )
    }

    /// The file `layer` names, resolved beside the movie the manifest sits with.
    public func url(of layer: Layer, beside movie: URL) -> URL {
        movie.deletingLastPathComponent().appending(path: layer.path)
    }

    /// The audio layer, when the stack has one.
    public var audioLayer: Layer? {
        guard let audio else { return nil }
        return layers.first { $0.path == audio } ?? layers.first { $0.role == "background" }
    }

    private static func layer(_ row: [String: Any]) throws -> Layer {
        guard let role = row["role"] as? String, !role.isEmpty else {
            throw LayerManifestError.invalid("a layer has no role")
        }
        guard let path = row["path"] as? String, !path.isEmpty, !path.hasPrefix("/") else {
            throw LayerManifestError.invalid("layer \(role) has no file beside the manifest")
        }
        let alpha = row["alpha"] as? String
        if let alpha, alpha.isEmpty || alpha.hasPrefix("/") {
            throw LayerManifestError.invalid("layer \(role)'s alpha is not beside the manifest")
        }
        let area = try size(row["size"], "\(role).size")
        guard area.width > 0, area.height > 0 else {
            throw LayerManifestError.invalid("layer \(role) has no area")
        }
        let (x, y) = try numbers(row["offset"], "\(role).offset")
        return Layer(
            role: role, path: path, alpha: alpha, offset: CGPoint(x: x, y: y), size: area
        )
    }

    private static func numbers(_ value: Any?, _ name: String) throws -> (CGFloat, CGFloat) {
        guard let entries = value as? [Any], entries.count == 2 else {
            throw LayerManifestError.invalid("\(name) is [x, y] or [width, height]")
        }
        let values = try entries.map { number -> CGFloat in
            guard let raw = number as? NSNumber, raw.doubleValue.isFinite else {
                throw LayerManifestError.invalid("\(name) holds a number")
            }
            return CGFloat(raw.doubleValue)
        }
        return (values[0], values[1])
    }

    private static func size(_ value: Any?, _ name: String) throws -> CGSize {
        let (width, height) = try numbers(value, name)
        return CGSize(width: width, height: height)
    }

    private static func rate(_ value: Any?) throws -> Double {
        guard let text = value as? String else {
            throw LayerManifestError.invalid("rate is \"30/1\"")
        }
        let parts = text.split(separator: "/")
        guard parts.count == 2, let numerator = Double(parts[0]), let denominator = Double(parts[1]),
              numerator > 0, denominator > 0
        else {
            throw LayerManifestError.invalid("rate is \"30/1\"")
        }
        return numerator / denominator
    }
}
