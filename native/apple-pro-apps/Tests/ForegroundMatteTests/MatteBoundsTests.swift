import Testing

@testable import foreground_matte

/// The union of the masks: where she is over the whole recording.
struct MatteBoundsTests {
  private func plane(_ lit: [(Int, Int)], width: Int = 20, height: Int = 10) throws -> MattePlane {
    var pixels = [UInt8](repeating: 0, count: width * height)
    for (x, y) in lit { pixels[y * width + x] = 255 }
    return try MattePlane(width: width, height: height, pixels: pixels)
  }

  @Test func theUnionCoversEveryLitPixel() throws {
    var bounds = MatteBounds(width: 20, height: 10)
    bounds.add(try plane([(3, 2), (5, 2)]))
    bounds.add(try plane([(1, 7), (9, 4)]))
    #expect(bounds.values == [1, 2, 9, 6])
  }

  @Test func anEmptySequenceIsTheWholePlane() {
    var bounds = MatteBounds(width: 20, height: 10)
    #expect(bounds.values == [0, 0, 20, 10])
    bounds.add(try! plane([]))
    #expect(bounds.values == [0, 0, 20, 10])
  }

  @Test func aSinglePixelIsAOnePixelBox() throws {
    var bounds = MatteBounds(width: 20, height: 10)
    bounds.add(try plane([(4, 4)]))
    #expect(bounds.values == [4, 4, 1, 1])
  }
}

@Test func aSilhouetteFarLargerThanTheOnesAroundItIsNotHer() {
  // A reading of the window's background is much larger than her silhouette; framing the panel
  // by it would shrink her on the canvas for the whole recording.
  let usual = Array(repeating: 40_000, count: 40)
  #expect(!ForegroundMatteRunner.outlier(41_000, recent: usual))
  #expect(ForegroundMatteRunner.outlier(120_000, recent: usual))
  #expect(ForegroundMatteRunner.outlier(1_000, recent: usual))
  // Too few masks to know what her usual size is.
  #expect(!ForegroundMatteRunner.outlier(120_000, recent: Array(repeating: 40_000, count: 4)))
}
