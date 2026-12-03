import CoreGraphics
import CoreFoundation
import Foundation
import ImageIO
import UniformTypeIdentifiers

/// Eight-bit greyscale mask images. 255 is the character, 0 is background, so
/// the PNG is a straight alpha matte.
enum ForegroundMaskImage {
  static func pngData(_ image: CGImage) throws -> Data {
    let data = NSMutableData()
    guard
      let destination = CGImageDestinationCreateWithData(
        data as CFMutableData, UTType.png.identifier as CFString, 1, nil)
    else {
      throw ForegroundMatteError.unavailable("cannot create a PNG destination")
    }
    CGImageDestinationAddImage(destination, image, nil)
    guard CGImageDestinationFinalize(destination) else {
      throw ForegroundMatteError.unavailable("cannot encode the mask PNG")
    }
    return data as Data
  }

  /// A frame where Vision finds no instance keeps a fully transparent mask
  /// rather than an invented silhouette.
  static func blackPNG(width: Int, height: Int) throws -> Data {
    guard width > 0, height > 0,
      width <= ForegroundMatteRequest.maximumCropDimension,
      height <= ForegroundMatteRequest.maximumCropDimension,
      width * height <= ForegroundMatteRequest.maximumCropPixels
    else {
      throw ForegroundMatteError.invalid("black mask dimensions are invalid")
    }
    let bytes = Data(count: width * height)
    guard let provider = CGDataProvider(data: bytes as CFData),
      let image = CGImage(
        width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 8, bytesPerRow: width,
        space: CGColorSpaceCreateDeviceGray(),
        bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
        provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
    else {
      throw ForegroundMatteError.unavailable("cannot build a transparent mask bitmap")
    }
    return try pngData(image)
  }

  /// The rendered mask's bytes, so the cleanup can read and rewrite the silhouette.
  static func plane(from image: CGImage, width: Int, height: Int) throws -> MattePlane {
    var pixels = [UInt8](repeating: 0, count: width * height)
    let drawn = pixels.withUnsafeMutableBytes { buffer -> Bool in
      guard
        let context = CGContext(
          data: buffer.baseAddress, width: width, height: height, bitsPerComponent: 8,
          bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
          bitmapInfo: CGImageAlphaInfo.none.rawValue)
      else { return false }
      context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
      return true
    }
    guard drawn else {
      throw ForegroundMatteError.unavailable("cannot read the Vision mask")
    }
    return try MattePlane(width: width, height: height, pixels: pixels)
  }

  /// The same mask as a PNG, after the cleanup has rewritten it.
  static func pngData(_ plane: MattePlane) throws -> Data {
    guard let provider = CGDataProvider(data: Data(plane.pixels) as CFData),
      let image = CGImage(
        width: plane.width, height: plane.height, bitsPerComponent: 8, bitsPerPixel: 8,
        bytesPerRow: plane.width, space: CGColorSpaceCreateDeviceGray(),
        bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
        provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
    else {
      throw ForegroundMatteError.unavailable("cannot build a mask bitmap")
    }
    return try pngData(image)
  }
}
