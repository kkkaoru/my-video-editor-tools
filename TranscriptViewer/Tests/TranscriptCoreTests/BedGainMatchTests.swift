import Testing
import TranscriptCore

/// `VideoBGMSetting.volume` is a `Float`, so `VideoBGMModel.bedGain` returns 0.3 as
/// 0.30000001192092896 once widened to `Double`. The Viewer's bed checks compared that with the
/// literal and failed on every group whose gain was set from a Float (`playback-bed`,
/// `playback-link-bed`); the comparison must tolerate the widening and still reject a real change.
@Test func aFloatStoredBedGainMatchesItsSetting() {
    let measured = Double(Float(0.3))
    #expect(measured != 0.3)
    #expect(measured.matchesBedGain(0.3))
    #expect(!measured.matchesBedGain(0.31))
}

@Test func aLinkedGroupsBedGainMatchesItsSetting() {
    #expect(Double(Float(0.7)).matchesBedGain(0.7))
    #expect(!Double(Float(0.7)).matchesBedGain(0.1))
    #expect(!Double.nan.matchesBedGain(0.7))
}
