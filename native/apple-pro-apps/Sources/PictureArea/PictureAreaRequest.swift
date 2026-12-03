import Foundation

enum PictureAreaError: Error, CustomStringConvertible {
  case invalid(String)
  case unavailable(String)

  var description: String {
    switch self {
    case .invalid(let message): return "Invalid request: \(message)"
    case .unavailable(let message): return message
    }
  }
}

/// The request a caller writes: which recording to measure, and how densely.
struct PictureInvocation: Equatable {
  let source: URL
  /// Instants sampled across the recording.
  let samples: Int
  /// The width every sampled frame is scaled to for the measurement.
  let width: Int

  static let defaultSamples = 24
  static let defaultWidth = 480
  static let maximumSamples = 240
  static let minimumWidth = 160
  static let maximumWidth = 1920
  static let maximumRequestBytes = 64 * 1024

  init(source: URL, samples: Int = defaultSamples, width: Int = defaultWidth) {
    self.source = source
    self.samples = samples
    self.width = width
  }

  /// Read and validate a request file. A relative request path resolves against the cwd.
  static func read(_ argument: String) throws -> PictureInvocation {
    let url = URL(fileURLWithPath: argument).standardizedFileURL
    let data: Data
    do {
      data = try Data(contentsOf: url)
    } catch {
      throw PictureAreaError.invalid("cannot read the request: \(error.localizedDescription)")
    }
    guard data.count <= maximumRequestBytes else {
      throw PictureAreaError.invalid("the request is larger than \(maximumRequestBytes) bytes")
    }
    let parsed: Any
    do {
      parsed = try JSONSerialization.jsonObject(with: data)
    } catch {
      throw PictureAreaError.invalid("the request is not valid JSON")
    }
    guard let object = parsed as? [String: Any] else {
      throw PictureAreaError.invalid("the request must be a JSON object")
    }
    guard let path = object["path"] as? String, !path.isEmpty else {
      throw PictureAreaError.invalid("the request needs a path")
    }
    guard path.hasPrefix("/") else {
      throw PictureAreaError.invalid("path must be an absolute local path")
    }
    let samples = try integer(object["samples"], key: "samples", fallback: defaultSamples)
    guard (2...maximumSamples).contains(samples) else {
      throw PictureAreaError.invalid("samples must be between 2 and \(maximumSamples)")
    }
    let width = try integer(object["width"], key: "width", fallback: defaultWidth)
    guard (minimumWidth...maximumWidth).contains(width) else {
      throw PictureAreaError.invalid(
        "width must be between \(minimumWidth) and \(maximumWidth)")
    }
    return PictureInvocation(
      source: URL(fileURLWithPath: path).standardizedFileURL, samples: samples, width: width)
  }

  private static func integer(_ value: Any?, key: String, fallback: Int) throws -> Int {
    guard let value else { return fallback }
    guard let number = value as? NSNumber, Double(number.intValue) == number.doubleValue else {
      throw PictureAreaError.invalid("\(key) must be an integer")
    }
    return number.intValue
  }
}
