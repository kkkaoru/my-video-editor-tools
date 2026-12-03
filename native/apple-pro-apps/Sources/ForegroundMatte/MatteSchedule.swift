import CoreMedia
import Foundation

/// Sample slots at `index / rate` seconds. Sample times are exact rational
/// values on the request's rate clock, never rounded seconds or frame numbers.
/// The nominal source frame rate only bounds the runaway decode budget; the
/// actual frame choice is made from decoded presentation times, so a
/// variable-rate source is sampled by its real clock and never interpolated.
struct MatteSchedule: Equatable, Sendable {
  static let frameBudgetFactor = 4
  static let frameBudgetSlack = 1024

  let rate: Int
  let limitSeconds: Double
  let count: Int
  let maximumDecodedFrames: Int

  init(rate: Int, limitSeconds: Double, nominalFrameRate: Double) throws {
    guard (1...ForegroundMatteRequest.maximumRate).contains(rate) else {
      throw ForegroundMatteError.invalid("rate must be an integer between 1 and 1000")
    }
    guard limitSeconds.isFinite, limitSeconds > 0 else {
      throw ForegroundMatteError.invalid("the sampled window must be positive and finite")
    }
    guard nominalFrameRate.isFinite, nominalFrameRate > 0 else {
      throw ForegroundMatteError.invalid("the source reports no positive nominal frame rate")
    }
    let scaled = limitSeconds * Double(rate)
    guard scaled.isFinite, scaled < Double(Int.max - 1) else {
      throw ForegroundMatteError.invalid("the sampled window is too large for this rate")
    }
    let whole = Int(scaled)
    let frames = limitSeconds * nominalFrameRate
    guard frames.isFinite,
      frames <= Double(Int.max / Self.frameBudgetFactor - Self.frameBudgetSlack)
    else {
      throw ForegroundMatteError.invalid("the sampled window is too large for this source")
    }
    self.rate = rate
    self.limitSeconds = limitSeconds
    self.count = whole + (Double(whole) < scaled ? 1 : 0)
    self.maximumDecodedFrames =
      Int(frames.rounded(.up)) * Self.frameBudgetFactor + Self.frameBudgetSlack
  }

  func time(at index: Int) -> CMTime {
    CMTime(value: CMTimeValue(index), timescale: CMTimeScale(rate))
  }

  func seconds(at index: Int) -> Double {
    Double(index) / Double(rate)
  }

  /// Frames at or after this presentation time belong to the optional window's
  /// successor and are not read for masks.
  var limitTime: CMTime {
    CMTime(seconds: limitSeconds, preferredTimescale: 1_000_000)
  }
}

/// One decoded frame serves at most one slot: a frame at or after the next
/// scheduled time is taken for that slot and the following slot waits for a
/// later frame. A sparse or variable-rate source therefore yields fewer masks
/// than `schedule.count` instead of reusing or inventing frames.
struct MatteFrameSelector: Equatable, Sendable {
  private let schedule: MatteSchedule
  private(set) var nextIndex = 0

  /// A selector that starts at `start` reads the frames of a resumed run: the ones before it are
  /// already on disk, and the reader was told to start there.
  init(schedule: MatteSchedule, start: Int = 0) {
    self.schedule = schedule
    self.nextIndex = min(max(0, start), schedule.count)
  }

  mutating func select(frameTime: CMTime) -> Int? {
    guard nextIndex < schedule.count else { return nil }
    guard frameTime >= schedule.time(at: nextIndex) else { return nil }
    let index = nextIndex
    nextIndex += 1
    return index
  }
}
