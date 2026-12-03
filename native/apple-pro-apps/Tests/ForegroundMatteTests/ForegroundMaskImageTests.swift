import CoreGraphics
import Foundation
import ImageIO
import Testing

@testable import foreground_matte

private func grayImage(width: Int, height: Int, pixels: [UInt8]) throws -> CGImage {
  let provider = try #require(CGDataProvider(data: Data(pixels) as CFData))
  return try #require(
    CGImage(
      width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 8, bytesPerRow: width,
      space: CGColorSpaceCreateDeviceGray(),
      bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
      provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent))
}

private func decodedGray(_ data: Data) throws -> (width: Int, height: Int, pixels: [UInt8]) {
  let source = try #require(CGImageSourceCreateWithData(data as CFData, nil))
  let image = try #require(CGImageSourceCreateImageAtIndex(source, 0, nil))
  let width = image.width
  let height = image.height
  var pixels = [UInt8](repeating: 0, count: width * height)
  try pixels.withUnsafeMutableBytes { buffer in
    let context = try #require(
      CGContext(
        data: buffer.baseAddress, width: width, height: height, bitsPerComponent: 8,
        bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
        bitmapInfo: CGImageAlphaInfo.none.rawValue))
    context.interpolationQuality = .none
    context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
  }
  return (width, height, pixels)
}

@Test func encodesAnEightBitGreyscalePNG() throws {
  let image = try grayImage(width: 2, height: 2, pixels: [0, 255, 255, 0])
  let data = try ForegroundMaskImage.pngData(image)
  #expect(data.prefix(8) == Data([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]))
  let decoded = try decodedGray(data)
  #expect(decoded.width == 2)
  #expect(decoded.height == 2)
  #expect(decoded.pixels == [0, 255, 255, 0])
}

@Test func encodesAMaskAtTheCropSizeWithStraightAlphaValues() throws {
  let pixels: [UInt8] = [0, 0, 0, 255, 255, 255, 0, 0, 0]
  let image = try grayImage(width: 3, height: 3, pixels: pixels)
  let decoded = try decodedGray(try ForegroundMaskImage.pngData(image))
  #expect(decoded.width == 3)
  #expect(decoded.height == 3)
  #expect(decoded.pixels == pixels)
}

@Test func writesAFullyBlackMaskWhenVisionFindsNoInstance() throws {
  let data = try ForegroundMaskImage.blackPNG(width: 8, height: 6)
  let decoded = try decodedGray(data)
  #expect(decoded.width == 8)
  #expect(decoded.height == 6)
  #expect(decoded.pixels.allSatisfy { $0 == 0 })
}

@Test(arguments: [0, -1, 16_384 + 2])
func rejectsInvalidBlackMaskWidths(_ width: Int) {
  #expect(throws: ForegroundMatteError.self) {
    try ForegroundMaskImage.blackPNG(width: width, height: 2)
  }
}

@Test func rejectsABlackMaskBeyondThePixelBudget() {
  #expect(throws: ForegroundMatteError.self) {
    try ForegroundMaskImage.blackPNG(width: 8192, height: 8192)
  }
}

@Test func encodesTheReportWithMaskPathsAndCounts() throws {
  let report = ForegroundMatteReport(
    masks: [
      MatteMask(seconds: 0, path: "/abs/out/mask-00000.png"),
      MatteMask(seconds: 0.5, path: "/abs/out/mask-00001.png"),
    ],
    width: 520, height: 520, frames: 2, duration: 12, bounds: [10, 20, 30, 40])
  let encoder = JSONEncoder()
  encoder.outputFormatting = [.sortedKeys]
  let data = try encoder.encode(report)
  let object = try #require(
    JSONSerialization.jsonObject(with: data) as? [String: Any])
  #expect(object["width"] as? Int == 520)
  #expect(object["height"] as? Int == 520)
  #expect(object["frames"] as? Int == 2)
  #expect(object["bounds"] as? [Int] == [10, 20, 30, 40])
  #expect(object["duration"] as? Double == 12)
  let masks = try #require(object["masks"] as? [[String: Any]])
  #expect(masks.count == 2)
  #expect(masks[0]["seconds"] as? Double == 0)
  #expect(masks[0]["path"] as? String == "/abs/out/mask-00000.png")
  #expect(masks[1]["seconds"] as? Double == 0.5)
  #expect(masks[1]["path"] as? String == "/abs/out/mask-00001.png")
}
