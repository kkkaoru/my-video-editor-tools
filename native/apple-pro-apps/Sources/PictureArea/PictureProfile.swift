import Foundation

/// Where the picture is: the part of a wide source that actually changes.
///
/// A recording can put its game inside a decorated page — a wallpaper, a lace border under the
/// character, a chat column beside the game — and the portrait canvas must carry the game, not the
/// page. The measurement is how much each pixel changes between frames sampled across the whole
/// recording: a decorated page is still, the game moves. The rows and columns that change enough
/// bound the picture, and only the longest run of each is taken, so a chat column that updates
/// beside the game cannot widen it.
enum PictureProfile {
  /// Grey levels of change between samples that mark a pixel as picture.
  static let change: Float = 6
  /// The share of a row or column that must change for it to be part of the picture.
  static let floor: Float = 0.5
  /// A picture smaller than this share of the frame is a moving object, not the picture.
  static let minimum: Float = 0.4

  /// A frame scaled for the measurement: one grey byte per pixel.
  struct Frame: Equatable {
    let width: Int
    let height: Int
    let pixels: [UInt8]

    init(width: Int, height: Int, pixels: [UInt8]) throws {
      guard width > 0, height > 0, pixels.count == width * height else {
        throw PictureAreaError.invalid("a sampled frame does not match its dimensions")
      }
      self.width = width
      self.height = height
      self.pixels = pixels
    }
  }

  struct Rect: Equatable {
    let x: Int
    let y: Int
    let width: Int
    let height: Int

    var values: [Int] { [x, y, width, height] }
  }

  /// How much each pixel changes over the samples.
  static func spread(of frames: [Frame]) throws -> [Float] {
    guard frames.count >= 2, let first = frames.first else {
      throw PictureAreaError.invalid("a picture area needs at least two samples")
    }
    guard frames.allSatisfy({ $0.width == first.width && $0.height == first.height }) else {
      throw PictureAreaError.invalid("the sampled frames differ in size")
    }
    let count = Float(frames.count)
    var total = [Float](repeating: 0, count: first.pixels.count)
    var squares = [Float](repeating: 0, count: first.pixels.count)
    for frame in frames {
      for index in 0..<frame.pixels.count {
        let value = Float(frame.pixels[index])
        total[index] += value
        squares[index] += value * value
      }
    }
    var change = [Float](repeating: 0, count: first.pixels.count)
    for index in 0..<change.count {
      let mean = total[index] / count
      let variance = max(0, squares[index] / count - mean * mean)
      change[index] = variance.squareRoot()
    }
    return change
  }

  /// The longest contiguous stretch of `profile` at or above `floor`, as `[start, end)`.
  static func run(_ profile: [Float], floor: Float = floor) -> (start: Int, end: Int)? {
    var best: (start: Int, end: Int)?
    var start: Int?
    for (index, value) in profile.enumerated() {
      if value >= floor {
        if start == nil { start = index }
      } else if let begun = start {
        if best == nil || index - begun > best!.end - best!.start { best = (begun, index) }
        start = nil
      }
    }
    if let begun = start, best == nil || profile.count - begun > best!.end - best!.start {
      best = (begun, profile.count)
    }
    return best
  }

  /// The picture inside a `size` display frame, from the per-pixel change of the samples.
  static func rect(change values: [Float], width sampled: Int, height rows: Int, size: (Int, Int))
    -> Rect
  {
    // A frame of odd size keeps its largest even part: the rectangle must stay inside it.
    let whole = Rect(x: 0, y: 0, width: size.0 - size.0 % 2, height: size.1 - size.1 % 2)
    guard sampled > 0, rows > 0, values.count == sampled * rows else { return whole }
    var active = [Bool](repeating: false, count: values.count)
    for index in 0..<values.count { active[index] = values[index] > change }
    var rowProfile = [Float](repeating: 0, count: rows)
    var columnProfile = [Float](repeating: 0, count: sampled)
    for y in 0..<rows {
      var lit = 0
      for x in 0..<sampled where active[y * sampled + x] { lit += 1 }
      rowProfile[y] = Float(lit) / Float(sampled)
    }
    for x in 0..<sampled {
      var lit = 0
      for y in 0..<rows where active[y * sampled + x] { lit += 1 }
      columnProfile[x] = Float(lit) / Float(rows)
    }
    guard let band = run(rowProfile), let span = run(columnProfile) else { return whole }
    let top = Float(band.start) / Float(rows) * Float(size.1)
    let bottom = Float(band.end) / Float(rows) * Float(size.1)
    let left = Float(span.start) / Float(sampled) * Float(size.0)
    let right = Float(span.end) / Float(sampled) * Float(size.0)
    if bottom - top < minimum * Float(size.1) || right - left < minimum * Float(size.0) {
      return whole
    }
    let x = even(Int(left.rounded()))
    let y = even(Int(top.rounded()))
    return Rect(
      x: x, y: y,
      width: min(even(Int(right.rounded())) - x, whole.width - x),
      height: min(even(Int(bottom.rounded())) - y, whole.height - y))
  }

  /// The nearest even integer: a 4:2:0 crop needs even offsets and sizes.
  static func even(_ value: Int) -> Int {
    max(0, 2 * ((value + 1) / 2))
  }
}
