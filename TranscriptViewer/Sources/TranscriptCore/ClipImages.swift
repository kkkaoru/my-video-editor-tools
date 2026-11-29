import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

/// Where a clip's registered image sits on the frame (the clip group's own corner).
public typealias ImageAnchor = CaptionStandIn.Anchor

/// The images registered for a movie's clip ranges: one PNG per range, in a folder beside the
/// movie, named by the range's start so re-registering a range replaces its image (user,
/// 2026-11-22). Nothing is drawn from here; the export and the viewer read them back.
public enum ClipImages {
    public static let suffix = ".clip-images"

    public static func folder(beside movie: URL) -> URL {
        movie.deletingLastPathComponent().appending(
            path: movie.deletingPathExtension().lastPathComponent + suffix,
            directoryHint: .isDirectory)
    }

    /// The name an image registered for a range starting at `start` takes.
    public static func name(start: Double) -> String {
        "clip-\(Int((start * 1000).rounded()))ms.png"
    }

    public static func url(named name: String, beside movie: URL) -> URL {
        folder(beside: movie).appending(path: name)
    }

    /// Writes `image` as the range's own PNG, returning its file name.
    @discardableResult
    public static func register(image: CGImage, start: Double, beside movie: URL) throws -> String {
        let directory = folder(beside: movie)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let name = name(start: start)
        let target = url(named: name, beside: movie)
        guard
            let destination = CGImageDestinationCreateWithURL(
                target as CFURL, UTType.png.identifier as CFString, 1, nil)
        else { throw ClipImageError.unwritable(target) }
        CGImageDestinationAddImage(destination, image, nil)
        guard CGImageDestinationFinalize(destination) else {
            throw ClipImageError.unwritable(target)
        }
        return name
    }

    public static func image(named name: String, beside movie: URL) -> CGImage? {
        let target = url(named: name, beside: movie)
        guard let source = CGImageSourceCreateWithURL(target as CFURL, nil) else { return nil }
        return CGImageSourceCreateImageAtIndex(source, 0, nil)
    }

    /// What one registered image is, independent of its name: two ranges registered with the same
    /// picture hold two names for one image, and the export has to draw it straight through the
    /// cut between them (user, 2026-11-24). Nil when the file cannot be read.
    public static func digest(named name: String, beside movie: URL) -> String? {
        guard let data = try? Data(contentsOf: url(named: name, beside: movie)) else { return nil }
        return "\(data.count):\(data.hashValue)"
    }

    public enum ClipImageError: Error, Equatable {
        case unwritable(URL)
    }
}
