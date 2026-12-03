import CoreMedia
import Testing

@testable import foreground_matte

@Test func schedulesSamplesOnTheRequestRateGrid() throws {
  let schedule = try MatteSchedule(rate: 2, limitSeconds: 3, nominalFrameRate: 30)
  #expect(schedule.count == 6)
  #expect((0..<6).map(schedule.seconds(at:)) == [0, 0.5, 1, 1.5, 2, 2.5])
  #expect(schedule.time(at: 3) == CMTime(value: 3, timescale: 2))
  #expect(schedule.limitTime == CMTime(seconds: 3, preferredTimescale: 1_000_000))
  #expect(schedule.maximumDecodedFrames == 1384)
}

@Test func roundsPartialSampleSlotsUp() throws {
  let schedule = try MatteSchedule(rate: 2, limitSeconds: 3.35, nominalFrameRate: 30)
  #expect(schedule.count == 7)
  #expect(schedule.seconds(at: 6) == 3)
}

@Test func excludesSlotsAtOrAfterTheLimit() throws {
  let schedule = try MatteSchedule(rate: 1, limitSeconds: 3, nominalFrameRate: 30)
  #expect(schedule.count == 3)
  #expect(schedule.seconds(at: 2) == 2)
}

@Test func keepsAtLeastOneSlotForASubSlotWindow() throws {
  let schedule = try MatteSchedule(rate: 15, limitSeconds: 0.01, nominalFrameRate: 30)
  #expect(schedule.count == 1)
  #expect(schedule.seconds(at: 0) == 0)
}

@Test func budgetsDecodedFramesFromTheNominalRate() throws {
  let schedule = try MatteSchedule(rate: 2, limitSeconds: 12, nominalFrameRate: 30)
  #expect(schedule.count == 24)
  #expect(schedule.maximumDecodedFrames == 2464)
}

@Test(arguments: [0, -1, 1001])
func rejectsUnsupportedScheduleRates(_ rate: Int) {
  #expect(throws: ForegroundMatteError.self) {
    try MatteSchedule(rate: rate, limitSeconds: 3, nominalFrameRate: 30)
  }
}

@Test(arguments: [0.0, -1.0, Double.nan, Double.infinity])
func rejectsInvalidSampledWindows(_ limitSeconds: Double) {
  #expect(throws: ForegroundMatteError.self) {
    try MatteSchedule(rate: 2, limitSeconds: limitSeconds, nominalFrameRate: 30)
  }
}

@Test(arguments: [0.0, -1.0, Double.nan])
func rejectsSourcesWithoutAPositiveNominalRate(_ nominalFrameRate: Double) {
  #expect(throws: ForegroundMatteError.self) {
    try MatteSchedule(rate: 2, limitSeconds: 3, nominalFrameRate: nominalFrameRate)
  }
}

@Test func aResumedSelectorStartsWhereTheReaderDoes() throws {
  // The reader of a resumed run starts at its first missing mask; a selector counting from zero
  // would label those frames with the indices of the recording's beginning.
  let schedule = try MatteSchedule(rate: 5, limitSeconds: 100, nominalFrameRate: 30)
  var resumed = MatteFrameSelector(schedule: schedule, start: 400)
  let time = schedule.time(at: 400)
  #expect(resumed.select(frameTime: time) == 400)
  #expect(resumed.select(frameTime: schedule.time(at: 401)) == 401)
  // A start past the schedule is the end of it.
  var late = MatteFrameSelector(schedule: schedule, start: 99_999)
  #expect(late.select(frameTime: schedule.time(at: 0)) == nil)
}
