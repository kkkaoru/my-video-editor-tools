import Foundation
import Testing

@testable import CaptionRender

@Suite struct FitProbeTests {
  static func repeating(period: Int, frames: Int) -> [Float] {
    var values = [Float](repeating: 0, count: frames * MusicLoopFit.bands)
    for frame in 0..<frames {
      values[frame * MusicLoopFit.bands + frame % period % MusicLoopFit.bands] = 1
    }
    return values
  }

  @Test func probe() throws {
    let step = Double(MusicLoopFit.hop) / Double(MusicLoopFit.rate)
    let features = Self.repeating(period: 500, frames: 3_000)
    let seconds = 500 * step * 1.02
    let fit = try #require(MusicLoopFit.fit(features: features, seconds: seconds))
    print("PROBE seconds=\(seconds) length=\(fit.length) lag=\(fit.length / step) start=\(fit.start) sim=\(fit.similarity)")
  }
}
