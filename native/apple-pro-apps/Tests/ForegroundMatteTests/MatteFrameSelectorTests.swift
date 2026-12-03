import CoreMedia
import Testing

@testable import foreground_matte

@Test func takesTheFirstFrameAtOrAfterEachSlot() throws {
  let schedule = try MatteSchedule(rate: 15, limitSeconds: 1, nominalFrameRate: 30)
  var selector = MatteFrameSelector(schedule: schedule)
  var frames: [Int] = []
  var slots: [Int] = []
  for frame in 0..<30 {
    if let slot = selector.select(frameTime: CMTime(value: CMTimeValue(frame), timescale: 30)) {
      frames.append(frame)
      slots.append(slot)
    }
  }
  #expect(frames == [0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28])
  #expect(slots == Array(0..<15))
}

@Test func oneFrameServesAtMostOneSlot() throws {
  let schedule = try MatteSchedule(rate: 15, limitSeconds: 4, nominalFrameRate: 1)
  var selector = MatteFrameSelector(schedule: schedule)
  var slots: [Int] = []
  for second in 0..<4 {
    if let slot = selector.select(frameTime: CMTime(value: CMTimeValue(second), timescale: 1)) {
      slots.append(slot)
    }
  }
  #expect(slots == [0, 1, 2, 3])
}

@Test func ignoresFramesBeforeASlotAndAfterExhaustion() throws {
  let schedule = try MatteSchedule(rate: 2, limitSeconds: 1, nominalFrameRate: 30)
  var selector = MatteFrameSelector(schedule: schedule)
  #expect(selector.select(frameTime: CMTime(value: -1, timescale: 30)) == nil)
  #expect(selector.select(frameTime: CMTime(value: 0, timescale: 30)) == 0)
  #expect(selector.select(frameTime: CMTime(value: 1, timescale: 30)) == nil)
  #expect(selector.select(frameTime: CMTime(value: 15, timescale: 30)) == 1)
  #expect(selector.select(frameTime: CMTime(value: 16, timescale: 30)) == nil)
  #expect(selector.nextIndex == 2)
}

@Test func consumesOneSlotPerDecodedFrameOnAVariableRateSource() throws {
  let schedule = try MatteSchedule(rate: 2, limitSeconds: 4, nominalFrameRate: 30)
  var selector = MatteFrameSelector(schedule: schedule)
  let presentationTimes = [
    CMTime(value: 0, timescale: 30),
    CMTime(value: 7, timescale: 30),
    CMTime(value: 8, timescale: 30),
    CMTime(value: 59, timescale: 30),
    CMTime(value: 60, timescale: 30),
    CMTime(value: 61, timescale: 30),
  ]
  var slots: [Int] = []
  for time in presentationTimes {
    if let slot = selector.select(frameTime: time) {
      slots.append(slot)
    }
  }
  #expect(slots == [0, 1, 2, 3])
  #expect(selector.nextIndex == 4)
}
