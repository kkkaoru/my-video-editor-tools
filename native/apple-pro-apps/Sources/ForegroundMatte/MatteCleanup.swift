import Foundation

/// One foreground mask: 255 is the character, 0 is the background.
struct MattePlane: Equatable {
  let width: Int
  let height: Int
  let pixels: [UInt8]

  /// A mask is "on" above this grey level; the matte writes 0 and 255.
  static let lit: UInt8 = 128

  init(width: Int, height: Int, pixels: [UInt8]) throws {
    guard width > 0, height > 0, pixels.count == width * height else {
      throw ForegroundMatteError.invalid("the mask does not match its dimensions")
    }
    self.width = width
    self.height = height
    self.pixels = pixels
  }

  var on: [Bool] {
    pixels.map { $0 > Self.lit }
  }
}

/// The connected parts of a mask, numbered from 1; 0 is the background.
struct MatteParts {
  let labels: [Int32]
  let sizes: [Int]
  let main: Int32

  /// The label of the largest part (0 when the mask is empty).
  static func of(_ on: [Bool], width: Int, height: Int) -> MatteParts {
    let (labels, count) = MatteCleanup.labels(on, width: width, height: height)
    guard count > 0 else { return MatteParts(labels: labels, sizes: [], main: 0) }
    var sizes = [Int](repeating: 0, count: count + 1)
    for label in labels { sizes[Int(label)] += 1 }
    var main: Int32 = 0
    var largest = 0
    for label in 1...count where sizes[label] > largest {
      largest = sizes[label]
      main = Int32(label)
    }
    return MatteParts(labels: labels, sizes: Array(sizes.dropFirst()), main: main)
  }

  func size(_ label: Int32) -> Int {
    guard label >= 1, Int(label) <= sizes.count else { return 0 }
    return sizes[Int(label) - 1]
  }
}

/// The character's own parts, kept across a short window of foreground masks.
///
/// Vision's instance mask is a per-frame reading. A part that is detached from the body — a pair
/// of animal ears above the head — drops out of some frames and returns in others, so a copy
/// composed from the raw masks makes it flicker; the page behind her can also survive as a patch
/// beside the body. Each mask is therefore composed from its own reading plus the parts of its
/// neighbours that reach it:
///
/// * a part of a neighbouring mask that reaches this frame's body comes back, so a part Vision
///   sometimes misses stays in place instead of blinking;
/// * a part that does not touch the body is dropped, so the wallpaper, the chat column and the
///   game's own frame art do not travel with her;
/// * the body's holes are filled, so the picture does not show through her clothes.
///
/// Nothing is invented: every kept pixel came from a mask of this window.
enum MatteCleanup {
  /// Masks either side that may offer a part back: at five masks per second this is a second of
  /// the character's motion. Vision loses an animal ear for longer runs than a couple of masks —
  /// the mask either side of a lost ear can be missing it too — so the window has to be long
  /// enough to reach a mask that still has it, and short enough that a moved part is not dragged.
  static let neighbours = 5
  /// A recovered part must come this close to this frame's body: the ears touch the head, the
  /// page behind her does not.
  static let reach = 6
  /// Below this many pixels a blob is noise from the matte's own edge, not a part of her.
  static let smallest = 12
  /// Pixels taken off the silhouette's edge. The mask's edge lands on the page beside her, so a
  /// copy composed from it carries a rim of the page's colour along her outline; one pixel of
  /// choke moves the blend inside her own pixels instead.
  static let choke = 2

  /// The cleaned mask: `plane` plus the parts of `around` that reach it, minus what does not.
  static func cleaned(
    _ plane: MattePlane, around: [MattePlane], reach: Int = reach
  ) throws -> MattePlane {
    let current = plane.on
    let parts = MatteParts.of(current, width: plane.width, height: plane.height)
    guard parts.main > 0 else { return plane }
    let body = parts.labels.map { $0 == parts.main }
    let near = grown(body, width: plane.width, height: plane.height, reach: reach)
    // The neighbours are read as one plane: a part is looked for in all of them at once, so a
    // long window costs one labelling rather than one per neighbour.
    var union = [Bool](repeating: false, count: current.count)
    var any = false
    for other in around where other.width == plane.width && other.height == plane.height {
      let theirs = other.on
      for index in 0..<union.count where theirs[index] {
        union[index] = true
        any = true
      }
    }
    var keep = body
    if any {
      let theirs = MatteParts.of(union, width: plane.width, height: plane.height)
      let touching = touchingLabels(theirs, near: near, smallest: smallest)
      if !touching.isEmpty {
        for index in 0..<keep.count where touching.contains(theirs.labels[index]) {
          keep[index] = true
        }
      }
    }
    // A part of this frame that does not reach the body is the page beside her.
    keep = bodyAndNear(keep, width: plane.width, height: plane.height, reach: reach)
    let solid = filled(keep, width: plane.width, height: plane.height)
    let tight = eroded(solid, width: plane.width, height: plane.height, by: choke)
    return try MattePlane(
      width: plane.width, height: plane.height,
      pixels: tight.map { $0 ? 255 : 0 })
  }

  /// The labels of `parts` that come within `near` and are big enough to be a part of her.
  static func touchingLabels(
    _ parts: MatteParts, near: [Bool], smallest: Int
  ) -> Set<Int32> {
    var touching = Set<Int32>()
    for index in 0..<near.count where near[index] {
      let label = parts.labels[index]
      if label > 0, parts.size(label) >= smallest { touching.insert(label) }
    }
    return touching
  }

  /// The largest part of `on` plus every part that reaches it.
  static func bodyAndNear(_ on: [Bool], width: Int, height: Int, reach: Int) -> [Bool] {
    let parts = MatteParts.of(on, width: width, height: height)
    guard parts.main > 0 else { return on }
    let body = parts.labels.map { $0 == parts.main }
    let near = grown(body, width: width, height: height, reach: reach)
    var keep = body
    for index in 0..<keep.count where !keep[index] && near[index] {
      let label = parts.labels[index]
      if label > 0, parts.size(label) >= smallest { keep[index] = true }
    }
    return keep
  }

  /// `on` with the holes it encloses filled: the picture must not show through her.
  static func filled(_ on: [Bool], width: Int, height: Int) -> [Bool] {
    let inverse = on.map { !$0 }
    let parts = MatteParts.of(inverse, width: width, height: height)
    guard parts.main > 0 else { return on }
    var outside = Set<Int32>()
    for x in 0..<width {
      outside.insert(parts.labels[x])
      outside.insert(parts.labels[(height - 1) * width + x])
    }
    for y in 0..<height {
      outside.insert(parts.labels[y * width])
      outside.insert(parts.labels[y * width + width - 1])
    }
    var out = on
    for index in 0..<out.count where !out[index] {
      let label = parts.labels[index]
      if label > 0, !outside.contains(label) { out[index] = true }
    }
    return out
  }

  /// `on` narrowed by `by` pixels: the silhouette's edge moves inside the character.
  static func eroded(_ on: [Bool], width: Int, height: Int, by amount: Int) -> [Bool] {
    guard amount > 0 else { return on }
    let outside = grown(on.map { !$0 }, width: width, height: height, reach: amount)
    return (0..<on.count).map { on[$0] && !outside[$0] }
  }

  /// `on` widened by `reach` pixels, as a square: the two are only ever intersected.
  static func grown(_ on: [Bool], width: Int, height: Int, reach: Int) -> [Bool] {
    guard reach > 0 else { return on }
    var horizontal = [Bool](repeating: false, count: on.count)
    for y in 0..<height {
      let row = y * width
      var count = 0
      for x in 0...min(reach, width - 1) where on[row + x] { count += 1 }
      for x in 0..<width {
        horizontal[row + x] = count > 0
        let add = x + 1 + reach
        if add < width, on[row + add] { count += 1 }
        let remove = x - reach
        if remove >= 0, on[row + remove] { count -= 1 }
      }
    }
    var out = [Bool](repeating: false, count: on.count)
    for x in 0..<width {
      var count = 0
      for y in 0...min(reach, height - 1) where horizontal[y * width + x] { count += 1 }
      for y in 0..<height {
        out[y * width + x] = count > 0
        let add = y + 1 + reach
        if add < height, horizontal[add * width + x] { count += 1 }
        let remove = y - reach
        if remove >= 0, horizontal[remove * width + x] { count -= 1 }
      }
    }
    return out
  }

  /// Eight-connected components of `on`, numbered from 1 (0 is the background).
  static func labels(_ on: [Bool], width: Int, height: Int) -> (labels: [Int32], count: Int) {
    var labels = [Int32](repeating: 0, count: width * height)
    var parent: [Int32] = [0]
    var total = 0

    func root(_ start: Int32) -> Int32 {
      var label = start
      while parent[Int(label)] != label {
        parent[Int(label)] = parent[Int(parent[Int(label)])]
        label = parent[Int(label)]
      }
      return label
    }

    var previous: [(start: Int, end: Int, label: Int32)] = []
    for y in 0..<height {
      let row = y * width
      var current: [(start: Int, end: Int, label: Int32)] = []
      var x = 0
      while x < width {
        guard on[row + x] else {
          x += 1
          continue
        }
        let start = x
        while x < width, on[row + x] { x += 1 }
        let end = x
        var label: Int32 = 0
        for other in previous where other.start <= end && start <= other.end {
          let found = root(other.label)
          if label == 0 {
            label = found
          } else if found != label {
            parent[Int(found)] = label
          }
        }
        if label == 0 {
          total += 1
          label = Int32(total)
          parent.append(label)
        }
        for column in start..<end { labels[row + column] = label }
        current.append((start, end, label))
      }
      previous = current
    }
    guard total > 0 else { return (labels, 0) }
    var roots = [Int32](repeating: 0, count: total + 1)
    for label in 1...total { roots[label] = root(Int32(label)) }
    var renumbered = [Int32](repeating: 0, count: total + 1)
    var count = 0
    for label in 1...total {
      let canonical = roots[label]
      if renumbered[Int(roots[Int(canonical)])] == 0 {
        count += 1
        renumbered[Int(canonical)] = Int32(count)
      }
      renumbered[label] = renumbered[Int(canonical)]
    }
    for index in 0..<labels.count where labels[index] > 0 {
      labels[index] = renumbered[Int(labels[index])]
    }
    return (labels, count)
  }
}
