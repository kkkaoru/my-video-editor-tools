import Foundation

/// Typed failure for the matte export. Messages carry only local paths and
/// request fields; native framework descriptions are not forwarded.
enum ForegroundMatteError: Error, Equatable, Sendable, CustomStringConvertible {
  case invalid(String)
  case unavailable(String)
  /// A Vision pass the system cancelled while another model run held the GPU.
  case busy(String)

  /// Whether the same pass may be asked for again.
  var isBusy: Bool {
    if case .busy = self { return true }
    return false
  }

  var description: String {
    switch self {
    case .invalid(let reason): return "Invalid request: \(reason)"
    case .unavailable(let reason): return "Unavailable: \(reason)"
    case .busy(let reason): return "Busy: \(reason)"
    }
  }
}

/// Top-left pixel rectangle in the display-oriented frame. Every edge is even so
/// a 4:2:0 decode never needs a half-chroma sample.
struct MatteCrop: Decodable, Equatable, Sendable {
  let x: Int
  let y: Int
  let width: Int
  let height: Int
}

/// The complete request document. `seconds` is an optional source-window limit.
struct ForegroundMatteRequest: Decodable, Equatable, Sendable {
  static let maximumRate = 1000
  static let maximumSeconds = 86_400.0
  static let maximumCropDimension = 16_384
  static let maximumCropPixels = 16_777_216
  static let maximumPrefixBytes = 80
  static let maximumPathBytes = 4096

  let path: String
  let crop: MatteCrop
  let rate: Int
  let directory: String
  let prefix: String
  let seconds: Double?
  /// The first mask this run must write: the masks before it are already in `directory`.
  let start: Int?
  /// How many masks this run writes: several runs of one recording share the directory.
  let count: Int?
  /// The file this run keeps its union in, so concurrent runs do not overwrite each other.
  let bounds: String?
}

/// Syntax-validated request. Filesystem facts (existence, directory creation)
/// remain the runner's responsibility so this validation stays deterministic.
struct MatteInvocation: Equatable, Sendable {
  let source: URL
  let directory: URL
  let crop: MatteCrop
  let rate: Int
  let prefix: String
  let seconds: Double?
  /// The first mask this run must write; the masks before it are already on disk.
  let start: Int
  /// The number of masks this run writes, or nil for the rest of the sequence.
  let count: Int?
  /// The file this run keeps its union in.
  let bounds: String

  init(request: ForegroundMatteRequest) throws {
    let source = try Self.absolutePath(request.path, field: "path")
    let directory = try Self.absolutePath(request.directory, field: "directory")
    let crop = request.crop
    guard crop.width > 0, crop.height > 0,
      crop.width <= ForegroundMatteRequest.maximumCropDimension,
      crop.height <= ForegroundMatteRequest.maximumCropDimension,
      crop.width * crop.height <= ForegroundMatteRequest.maximumCropPixels,
      crop.x >= 0, crop.y >= 0,
      crop.x % 2 == 0, crop.y % 2 == 0, crop.width % 2 == 0, crop.height % 2 == 0,
      crop.x <= Int.max - crop.width, crop.y <= Int.max - crop.height
    else {
      throw ForegroundMatteError.invalid("crop must be a positive, even, bounded rectangle")
    }
    guard (1...ForegroundMatteRequest.maximumRate).contains(request.rate) else {
      throw ForegroundMatteError.invalid(
        "rate must be an integer between 1 and \(ForegroundMatteRequest.maximumRate)")
    }
    guard !request.prefix.isEmpty,
      request.prefix.utf8.count <= ForegroundMatteRequest.maximumPrefixBytes,
      !request.prefix.hasPrefix("."),
      request.prefix.unicodeScalars.allSatisfy(Self.allowedPrefixScalars.contains)
    else {
      throw ForegroundMatteError.invalid(
        "prefix must be 1-80 ASCII letters, digits, '-', '_' or '.', without a leading dot")
    }
    if let start = request.start {
      guard start >= 0, start <= 10_000_000 else {
        throw ForegroundMatteError.invalid("start must be a mask index the run can resume from")
      }
    }
    if let count = request.count {
      guard count > 0, count <= 10_000_000 else {
        throw ForegroundMatteError.invalid("count must be the number of masks a run writes")
      }
    }
    if let bounds = request.bounds {
      guard !bounds.hasPrefix("."), !bounds.contains("/"),
        bounds.utf8.count <= ForegroundMatteRequest.maximumPrefixBytes
      else {
        throw ForegroundMatteError.invalid("bounds must be a plain file name")
      }
    }
    if let seconds = request.seconds {
      guard seconds.isFinite, seconds > 0,
        seconds <= ForegroundMatteRequest.maximumSeconds
      else {
        throw ForegroundMatteError.invalid("seconds must be a finite positive source-window limit")
      }
    }
    self.source = source
    self.directory = directory
    self.crop = crop
    self.rate = request.rate
    self.prefix = request.prefix
    self.seconds = request.seconds
    self.start = request.start ?? 0
    self.count = request.count
    self.bounds = request.bounds ?? MatteOutput.boundsRecord
  }

  private static let allowedPrefixScalars = CharacterSet(
    charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")

  private static func absolutePath(_ value: String, field: String) throws -> URL {
    guard value.hasPrefix("/"), value.utf8.count <= ForegroundMatteRequest.maximumPathBytes,
      !value.contains("\0")
    else {
      throw ForegroundMatteError.invalid(
        "\(field) must be an absolute local path of at most \(ForegroundMatteRequest.maximumPathBytes) bytes")
    }
    return URL(fileURLWithPath: value).standardizedFileURL
  }
}
