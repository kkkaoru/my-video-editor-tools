import CoreGraphics
import Foundation
import Testing

@testable import foreground_matte

@Test func computesDisplaySizeForAnIdentityTransform() throws {
  let geometry = try MatteFrameGeometry(
    naturalSize: CGSize(width: 1920, height: 1080), transform: .identity)
  #expect(geometry.width == 1920)
  #expect(geometry.height == 1080)
}

@Test func swapsDisplaySizeForAQuarterTurn() throws {
  let transform = CGAffineTransform(a: 0, b: 1, c: -1, d: 0, tx: 1080, ty: 0)
  let geometry = try MatteFrameGeometry(
    naturalSize: CGSize(width: 1920, height: 1080), transform: transform)
  #expect(geometry.width == 1080)
  #expect(geometry.height == 1920)
}

@Test(arguments: [
  CGSize(width: 0, height: 1080),
  CGSize(width: 1920, height: 0),
  CGSize(width: 1920.5, height: 1080),
  CGSize(width: 1920, height: 1080.5),
  CGSize(width: -1920, height: 1080),
])
func rejectsInvalidNaturalSizes(_ naturalSize: CGSize) {
  #expect(throws: ForegroundMatteError.self) {
    try MatteFrameGeometry(naturalSize: naturalSize, transform: .identity)
  }
}

@Test func acceptsACropInsideTheDisplayFrame() throws {
  let geometry = try MatteFrameGeometry(
    naturalSize: CGSize(width: 1920, height: 1080), transform: .identity)
  try geometry.validate(MatteCrop(x: 1400, y: 540, width: 520, height: 520))
  try geometry.validate(MatteCrop(x: 0, y: 0, width: 1920, height: 1080))
}

@Test(arguments: [
  MatteCrop(x: 1402, y: 540, width: 520, height: 520),
  MatteCrop(x: 1400, y: 562, width: 520, height: 520),
  MatteCrop(x: 1920, y: 0, width: 2, height: 2),
  MatteCrop(x: 0, y: 1080, width: 2, height: 2),
])
func rejectsACropOutsideTheDisplayFrame(_ crop: MatteCrop) throws {
  let geometry = try MatteFrameGeometry(
    naturalSize: CGSize(width: 1920, height: 1080), transform: .identity)
  #expect(throws: ForegroundMatteError.self) {
    try geometry.validate(crop)
  }
}

@Test func namesMasksInIncreasingTimeOrder() throws {
  #expect(try MatteNaming.fileName(prefix: "mask", index: 0) == "mask-00000.png")
  #expect(try MatteNaming.fileName(prefix: "m", index: 42) == "m-00042.png")
  #expect(try MatteNaming.fileName(prefix: "mask", index: 12_345) == "mask-12345.png")
  #expect(try MatteNaming.fileName(prefix: "mask", index: 123_456) == "mask-123456.png")
}

@Test(arguments: [-1, 10_000_000])
func rejectsOutOfRangeMaskIndexes(_ index: Int) {
  #expect(throws: ForegroundMatteError.self) {
    try MatteNaming.fileName(prefix: "mask", index: index)
  }
}

@Test func joinsTheMaskURLUnderTheOutputDirectory() throws {
  let url = try MatteNaming.maskURL(
    directory: URL(fileURLWithPath: "/abs/out"), prefix: "mask", index: 7)
  #expect(url.path == "/abs/out/mask-00007.png")
}
