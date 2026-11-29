import Foundation
import Testing

@testable import TranscriptCore

@Suite struct BGMLeadInTests {
    @Test func aSilentOpeningEndsWhereTheTrackIsFirstAudible() {
        let levels = [-120.0, -120.0, -90.0, -12.0, -10.0, -11.0]
        #expect(BGMLeadIn.end(levels: levels, duration: 6) == 3)
    }

    @Test func aTrackThatStartsAudibleHasNoLeadIn() {
        #expect(BGMLeadIn.end(levels: [-9.0, -10.0, -120.0], duration: 3) == nil)
    }

    @Test func aTrackThatIsNeverAudibleHasNoStart() {
        #expect(BGMLeadIn.end(levels: [-120.0, -120.0], duration: 2) == nil)
        #expect(BGMLeadIn.end(levels: [], duration: 2) == nil)
    }

    @Test func withoutADurationTheBinsAreSeconds() {
        #expect(BGMLeadIn.end(levels: [-120.0, -120.0, -8.0], duration: nil) == 2)
    }

    @Test func theEndIsMeasuredInTheTracksOwnSeconds() {
        // 20 bins a second, as the levels are measured: half a second of silence ends at 0.5 s.
        let levels = Array(repeating: -120.0, count: 10) + Array(repeating: -12.0, count: 10)
        #expect(BGMLeadIn.end(levels: levels, duration: 1) == 0.5)
    }

    @Test func theSharedPauseFloorIsWhatCountsAsVolumeFree() {
        #expect(BGMLeadIn.quietDB == BGMLevel.silenceDB)
        #expect(BGMLeadIn.end(levels: [-50.0, -49.9], duration: 2) == 1)
    }

    @Test func theSettingSkipsNothingUnlessItIsOn() {
        var setting = VideoBGMSetting()
        #expect(setting.skipLeadIn == false)
        #expect(setting.startSeconds == 0)
        #expect(setting.startOffset(detected: 2.5) == 0)
        setting.skipLeadIn = true
        #expect(setting.startOffset(detected: 2.5) == 2.5)
        setting.startSeconds = 1.25
        #expect(setting.startOffset(detected: 2.5) == 1.25)
        #expect(setting.startOffset(detected: nil) == 1.25)
    }

    @Test func aSavedSettingWithoutTheLeadInKeysKeepsItsTiming() throws {
        let saved = try JSONEncoder().encode(VideoBGMSetting())
        var object = try #require(
            try JSONSerialization.jsonObject(with: saved) as? [String: Any])
        object["skipLeadIn"] = nil
        object["startSeconds"] = nil
        let decoded = try JSONDecoder().decode(
            VideoBGMSetting.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(decoded.skipLeadIn == false)
        #expect(decoded.startSeconds == 0)
        #expect(decoded.startOffset(detected: 9) == 0)
    }
}
