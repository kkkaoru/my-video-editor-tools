import CoreGraphics
import Foundation

/// Display-oriented source dimensions derived from the track's natural size and
/// preferred transform. Crop coordinates are top-left pixels of this frame.
struct MatteFrameGeometry: Equatable, Sendable {
  let width: Int
  let height: Int

  init(naturalSize: CGSize, transform: CGAffineTransform) throws {
    guard naturalSize.width.isFinite, naturalSize.height.isFinite,
      naturalSize.width > 0, naturalSize.height > 0,
      naturalSize.width.rounded() == naturalSize.width,
      naturalSize.height.rounded() == naturalSize.height
    else {
      throw ForegroundMatteError.invalid("source natural size is invalid")
    }
    let bounds = CGRect(origin: .zero, size: naturalSize).applying(transform)
    let width = Int(abs(bounds.width).rounded())
    let height = Int(abs(bounds.height).rounded())
    guard width > 0, height > 0, width <= 65_536, height <= 65_536 else {
      throw ForegroundMatteError.invalid("source display size is invalid")
    }
    self.width = width
    self.height = height
  }

  func validate(_ crop: MatteCrop) throws {
    guard crop.x + crop.width <= width, crop.y + crop.height <= height else {
      throw ForegroundMatteError.invalid("crop lies outside the \(width)x\(height) display frame")
    }
  }
}
