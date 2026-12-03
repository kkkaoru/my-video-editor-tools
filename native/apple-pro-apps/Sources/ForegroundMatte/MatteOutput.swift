import Foundation

enum MatteNaming {
  static func fileName(prefix: String, index: Int) throws -> String {
    guard index >= 0, index <= 9_999_999 else {
      throw ForegroundMatteError.invalid("mask index is out of range")
    }
    return prefix + "-" + String(format: "%05d", index) + ".png"
  }

  static func maskURL(directory: URL, prefix: String, index: Int) throws -> URL {
    directory.appendingPathComponent(try fileName(prefix: prefix, index: index))
  }
}

enum MatteOutput {
  /// Create the caller's output directory when missing; an existing file at the
  /// same path is an error rather than a replacement target.
  static func prepare(_ directory: URL) throws {
    var isDirectory: ObjCBool = false
    if FileManager.default.fileExists(atPath: directory.path, isDirectory: &isDirectory) {
      guard isDirectory.boolValue else {
        throw ForegroundMatteError.invalid("output path exists and is not a directory")
      }
      return
    }
    do {
      try FileManager.default.createDirectory(
        at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
    } catch {
      throw ForegroundMatteError.unavailable(
        "cannot create output directory \(directory.path): \(error.localizedDescription)")
    }
  }

  /// The union a previous run left in `directory`, so a resumed run reports the box for the
  /// whole recording rather than only the masks it read itself.
  static func bounds(directory: URL) -> MatteBounds? {
    let file = directory.appendingPathComponent(boundsRecord)
    guard let data = try? Data(contentsOf: file),
      let record = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
      let values = record["bounds"] as? [Int], values.count == 4,
      let width = record["width"] as? Int, let height = record["height"] as? Int
    else { return nil }
    return MatteBounds(width: width, height: height, box: values)
  }

  /// Record the union after a run so the next one can resume from these masks.
  static func write(
    bounds: MatteBounds, directory: URL, width: Int, height: Int, count: Int,
    record name: String = boundsRecord
  ) throws {
    let record: [String: Any] = [
      "width": width, "height": height, "count": count, "bounds": bounds.values,
    ]
    let data = try JSONSerialization.data(withJSONObject: record, options: [.sortedKeys])
    try data.write(to: directory.appendingPathComponent(name), options: .atomic)
  }

  /// Where the union of a run's masks is kept between runs.
  static let boundsRecord = "masks-bounds.json"

  /// Publish one mask through a private staging file and a hard link. An
  /// existing destination is refused, so a longer previous run cannot silently
  /// mix stale masks into this report.
  static func publish(_ data: Data, to url: URL) throws {
    let staging = url.deletingLastPathComponent().appendingPathComponent(
      ".foreground-matte-\(UUID().uuidString)")
    guard !FileManager.default.fileExists(atPath: url.path) else {
      throw ForegroundMatteError.invalid(
        "mask already exists: \(url.path); choose a new directory or prefix")
    }
    try data.write(to: staging, options: .withoutOverwriting)
    defer { removeStaging(staging) }
    do {
      try FileManager.default.linkItem(at: staging, to: url)
    } catch {
      throw ForegroundMatteError.unavailable(
        "cannot publish mask \(url.lastPathComponent): \(error.localizedDescription)")
    }
  }

  private static func removeStaging(_ url: URL) {
    do {
      try FileManager.default.removeItem(at: url)
    } catch {
      FileHandle.standardError.write(
        Data("foreground-matte: warning: cannot remove staging file \(url.lastPathComponent)\n".utf8))
    }
  }
}
