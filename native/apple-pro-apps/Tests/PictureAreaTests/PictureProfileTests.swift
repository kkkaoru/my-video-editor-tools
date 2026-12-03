import Testing

@testable import source_picture

/// The measurement of a picture: where the changing part of a frame is.
struct PictureProfileTests {
  /// A frame whose left half changes between samples and whose right half never does.
  private func halfMoving(width: Int, height: Int, frames: Int) throws -> [PictureProfile.Frame] {
    try (0..<frames).map { index in
      var pixels = [UInt8](repeating: 10, count: width * height)
      for y in 0..<height {
        for x in 0..<(width / 2) { pixels[y * width + x] = UInt8((index * 40) % 256) }
      }
      return try PictureProfile.Frame(width: width, height: height, pixels: pixels)
    }
  }

  @Test func theChangingHalfOfAFrameIsThePicture() throws {
    let frames = try halfMoving(width: 100, height: 100, frames: 6)
    let change = try PictureProfile.spread(of: frames)
    let rect = PictureProfile.rect(change: change, width: 100, height: 100, size: (1920, 1080))
    #expect(rect.x == 0)
    #expect(rect.y == 0)
    #expect(rect.width == 960)
    #expect(rect.height == 1080)
  }

  @Test func aFrameThatNeverChangesKeepsTheWholePicture() throws {
    let still = try (0..<4).map { _ in
      try PictureProfile.Frame(width: 20, height: 10, pixels: [UInt8](repeating: 7, count: 200))
    }
    let change = try PictureProfile.spread(of: still)
    let rect = PictureProfile.rect(change: change, width: 20, height: 10, size: (1920, 1080))
    #expect(rect.values == [0, 0, 1920, 1080])
  }

  @Test func aSmallMovingCornerIsNotThePicture() throws {
    // A tenth of the width and height moving is an object on the page, not the page.
    let frames = try (0..<5).map { index in
      var pixels = [UInt8](repeating: 4, count: 100 * 100)
      for y in 0..<10 {
        for x in 0..<10 { pixels[y * 100 + x] = UInt8(index * 50 % 256) }
      }
      return try PictureProfile.Frame(width: 100, height: 100, pixels: pixels)
    }
    let change = try PictureProfile.spread(of: frames)
    let rect = PictureProfile.rect(change: change, width: 100, height: 100, size: (1920, 1080))
    #expect(rect.values == [0, 0, 1920, 1080])
  }

  @Test func aGapInTheMiddleIsNotBridged() throws {
    let frames = try (0..<5).map { index in
      var pixels = [UInt8](repeating: 0, count: 100 * 100)
      // Two moving bands separated by a still one: the longest run wins, not both.
      for y in 0..<100 where y < 50 || y >= 70 {
        for x in 0..<100 { pixels[y * 100 + x] = UInt8((index * 60 + y) % 256) }
      }
      return try PictureProfile.Frame(width: 100, height: 100, pixels: pixels)
    }
    let change = try PictureProfile.spread(of: frames)
    let rect = PictureProfile.rect(change: change, width: 100, height: 100, size: (1000, 1000))
    #expect(rect.y == 0)
    #expect(rect.height == 500)
  }

  @Test func theRectangleIsEvenAndInsideTheFrame() throws {
    let frames = try halfMoving(width: 100, height: 100, frames: 5)
    let change = try PictureProfile.spread(of: frames)
    let rect = PictureProfile.rect(change: change, width: 100, height: 100, size: (1919, 1079))
    #expect(rect.x % 2 == 0)
    #expect(rect.y % 2 == 0)
    #expect(rect.width % 2 == 0)
    #expect(rect.height % 2 == 0)
    #expect(rect.x + rect.width <= 1919)
    #expect(rect.y + rect.height <= 1079)
  }

  @Test func aRunIsTheLongestStretchAtOrAboveTheFloor() {
    #expect(PictureProfile.run([0, 1, 1, 1, 0, 1])?.start == 1)
    #expect(PictureProfile.run([0, 1, 1, 1, 0, 1])?.end == 4)
    #expect(PictureProfile.run([0, 0, 0]) == nil)
    #expect(PictureProfile.run([1, 1])?.end == 2)
  }

  @Test func aSpreadNeedsTwoFramesOfOneSize() throws {
    let one = try PictureProfile.Frame(width: 4, height: 4, pixels: [UInt8](repeating: 0, count: 16))
    #expect(throws: PictureAreaError.self) { try PictureProfile.spread(of: [one]) }
    let other = try PictureProfile.Frame(width: 8, height: 4, pixels: [UInt8](repeating: 0, count: 32))
    #expect(throws: PictureAreaError.self) { try PictureProfile.spread(of: [one, other]) }
  }
}
