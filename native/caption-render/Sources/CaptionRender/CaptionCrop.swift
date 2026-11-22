import Foundation

/// The window of the source picture an export writes, in pixels with a top-left origin on the
/// movie's own canvas: the 9:16 window a landscape movie is cropped to (user, 2026-11-21).
public struct CaptionCropRect: Equatable, Sendable {
  public let x: Int
  public let y: Int
  public let width: Int
  public let height: Int

  public init(x: Int, y: Int, width: Int, height: Int) {
    self.x = x
    self.y = y
    self.width = width
    self.height = height
  }

  /// Whether the window has an area and sits inside a `width` × `height` canvas.
  public func fits(width canvasWidth: Int, height canvasHeight: Int) -> Bool {
    x >= 0 && y >= 0 && width >= 2 && height >= 2
      && x + width <= canvasWidth && y + height <= canvasHeight
  }
}
