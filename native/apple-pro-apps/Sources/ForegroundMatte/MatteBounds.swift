import Foundation

/// The union of the written masks: the rectangle the character occupies over the recording.
///
/// A bust window is measured from her face, so it carries margin on every side. The union of the
/// masks says where she actually is, which is what frames a panel tight to her: a window that is
/// generous to her left and right would otherwise leave her small in the middle of the canvas.
struct MatteBounds {
  private let width: Int
  private let height: Int
  private var left: Int
  private var top: Int
  private var right: Int
  private var bottom: Int

  init(width: Int, height: Int) {
    self.width = width
    self.height = height
    self.left = width
    self.top = height
    self.right = 0
    self.bottom = 0
  }

  /// A union read back from a previous run.
  init(width: Int, height: Int, box: [Int]) {
    self.init(width: width, height: height)
    guard box.count == 4, box[2] > 0, box[3] > 0 else { return }
    left = box[0]
    top = box[1]
    right = box[0] + box[2] - 1
    bottom = box[1] + box[3] - 1
  }

  /// Every lit pixel of `plane` widens the union.
  mutating func add(_ plane: MattePlane) {
    for y in 0..<plane.height {
      let row = y * plane.width
      var first = -1
      var last = -1
      for x in 0..<plane.width where plane.pixels[row + x] != 0 {
        if first < 0 { first = x }
        last = x
      }
      guard first >= 0 else { continue }
      left = min(left, first)
      right = max(right, last)
      top = min(top, y)
      bottom = max(bottom, y)
    }
  }

  /// `[x, y, width, height]`, or the whole plane when nothing was lit.
  var values: [Int] {
    guard left < width, top < height else { return [0, 0, width, height] }
    return [left, top, right - left + 1, bottom - top + 1]
  }
}
