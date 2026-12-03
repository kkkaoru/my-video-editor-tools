import AVFoundation
import CoreGraphics
import Foundation

/// The measured picture, and what the measurement saw.
struct PictureAreaReport {
  let rect: PictureProfile.Rect
  let size: (width: Int, height: Int)
  let samples: Int
  let duration: Double
  let spread: Double

  var json: [String: Any] {
    [
      "rect": rect.values,
      "size": [size.width, size.height],
      "samples": samples,
      "duration": duration,
      "spread": spread,
    ]
  }

  func data() throws -> Data {
    guard JSONSerialization.isValidJSONObject(json) else {
      throw PictureAreaError.unavailable("the report is not serializable")
    }
    return try JSONSerialization.data(
      withJSONObject: json, options: [.sortedKeys, .withoutEscapingSlashes])
  }
}

/// Sample the recording at instants spread over its length and measure where its picture is.
///
/// Frames are taken with `AVAssetImageGenerator` and a half-second tolerance: a two-hour
/// recording must be measured in seconds, not decoded end to end, and a half second of a
/// recording that barely changes cannot move the picture's edges.
enum PictureAreaRunner {
  static let toleranceSeconds = 0.5

  static func run(_ invocation: PictureInvocation) async throws -> PictureAreaReport {
    let source = try existingSource(invocation.source)
    let asset = AVURLAsset(url: source)
    let duration = try await asset.load(.duration)
    guard duration.isNumeric, duration.epoch == 0, duration.seconds.isFinite,
      duration.seconds > 0
    else {
      throw PictureAreaError.invalid("the source duration is invalid")
    }
    let tracks = try await asset.loadTracks(withMediaType: .video)
    guard tracks.count == 1, let track = tracks.first else {
      throw PictureAreaError.invalid("the source must have exactly one video track")
    }
    let natural = try await track.load(.naturalSize)
    let transform = try await track.load(.preferredTransform)
    let size = try displaySize(natural: natural, transform: transform)
    let generator = AVAssetImageGenerator(asset: asset)
    generator.appliesPreferredTrackTransform = true
    generator.requestedTimeToleranceBefore = CMTime(
      seconds: toleranceSeconds, preferredTimescale: 600)
    generator.requestedTimeToleranceAfter = CMTime(
      seconds: toleranceSeconds, preferredTimescale: 600)
    generator.maximumSize = CGSize(width: invocation.width, height: 0)

    let length = duration.seconds
    var frames: [PictureProfile.Frame] = []
    for index in 0..<invocation.samples {
      try Task.checkCancellation()
      let seconds = length * (Double(index) + 0.5) / Double(invocation.samples)
      let time = CMTime(seconds: seconds, preferredTimescale: 600)
      let image: CGImage
      do {
        image = try await generator.image(at: time).image
      } catch {
        throw PictureAreaError.unavailable(
          "cannot sample the source at \(seconds)s: \(error.localizedDescription)")
      }
      frames.append(try grey(image, width: invocation.width))
    }
    let change = try PictureProfile.spread(of: frames)
    let rect = PictureProfile.rect(
      change: change, width: frames[0].width, height: frames[0].height,
      size: (size.width, size.height))
    return PictureAreaReport(
      rect: rect, size: size, samples: frames.count, duration: length,
      spread: Double(change.max() ?? 0))
  }

  /// The size a viewer sees, after the track's preferred transform.
  private static func displaySize(natural: CGSize, transform: CGAffineTransform) throws -> (
    width: Int, height: Int
  ) {
    let rotated = natural.applying(transform)
    let width = abs(rotated.width).rounded()
    let height = abs(rotated.height).rounded()
    guard width >= 2, height >= 2, width <= 16384, height <= 16384 else {
      throw PictureAreaError.invalid("the source's display size is unsupported")
    }
    return (Int(width), Int(height))
  }

  /// One sampled image as a grey frame of `width` pixels wide, its height kept in proportion.
  static func grey(_ image: CGImage, width: Int) throws -> PictureProfile.Frame {
    let scaled = Double(width) * Double(image.height) / Double(image.width)
    let height = max(2, 2 * Int((scaled / 2).rounded()))
    var pixels = [UInt8](repeating: 0, count: width * height)
    let drawn = pixels.withUnsafeMutableBytes { buffer -> Bool in
      guard
        let context = CGContext(
          data: buffer.baseAddress, width: width, height: height, bitsPerComponent: 8,
          bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
          bitmapInfo: CGImageAlphaInfo.none.rawValue)
      else { return false }
      context.interpolationQuality = .medium
      context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
      return true
    }
    guard drawn else {
      throw PictureAreaError.unavailable("cannot read a sampled frame")
    }
    return try PictureProfile.Frame(width: width, height: height, pixels: pixels)
  }

  private static func existingSource(_ url: URL) throws -> URL {
    let resolved = url.resolvingSymlinksInPath()
    let values: URLResourceValues
    do {
      values = try resolved.resourceValues(forKeys: [.isRegularFileKey])
    } catch {
      throw PictureAreaError.invalid("the source is unreadable: \(error.localizedDescription)")
    }
    guard values.isRegularFile == true else {
      throw PictureAreaError.invalid("the source must be a regular file")
    }
    return resolved
  }
}
