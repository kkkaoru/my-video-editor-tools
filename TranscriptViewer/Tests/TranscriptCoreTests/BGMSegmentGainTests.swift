import Foundation
import Testing

@testable import TranscriptViewer

/// The bed at a playhead position, by the rule the mixer schedules: the viewer's playback and the
/// export must not disagree about where the BGM stops, resumes or fades (user, 2026-11-26).
struct BGMSegmentGainTests {
    /// Ten-second segments, so a fade is read against a length a listener can place.
    private func ranges(
        _ settings: [(muted: Bool, level: Double?, fadeIn: Double?, fadeOut: Double?)]
    ) -> [ExportRange] {
        settings.enumerated().map { index, setting in
            ExportRange(
                start: Double(index) * 10, end: Double(index) * 10 + 10,
                bgmMuted: setting.muted, bgmLevel: setting.level,
                bgmFadeIn: setting.fadeIn, bgmFadeOut: setting.fadeOut)
        }
    }

    private func factor(
        _ settings: [(muted: Bool, level: Double?, fadeIn: Double?, fadeOut: Double?)],
        at seconds: Double, groupFade: Double = 0.35
    ) -> Double {
        ExportGroup.bgmFactor(
            ranges: ranges(settings), groupFade: groupFade, at: seconds)
    }

    @Test func aSegmentMarkedOffIsSilentThroughout() {
        let settings: [(Bool, Double?, Double?, Double?)] = [
            (false, nil, nil, nil), (true, nil, nil, nil), (false, nil, nil, nil),
        ]
        for seconds in [10.0, 12, 15, 19.9] {
            #expect(factor(settings, at: seconds) == 0)
        }
        #expect(factor(settings, at: 5) == 1)
        #expect(factor(settings, at: 25) == 1)
    }

    @Test func aSegmentLevelScalesTheBed() {
        let settings: [(Bool, Double?, Double?, Double?)] = [
            (false, nil, nil, nil), (false, 0.5, nil, nil), (false, nil, nil, nil),
        ]
        #expect(abs(factor(settings, at: 15) - 0.5) < 0.0001)
        #expect(factor(settings, at: 5) == 1)
    }

    @Test func aFadeRampsInWhereTheNeighbourDiffers() {
        let settings: [(Bool, Double?, Double?, Double?)] = [
            (false, nil, nil, 0), (false, nil, 2, 0), (false, nil, 0, nil),
        ]
        // Silent on the far side of the join, so this segment's own fade in is heard.
        let muted: [(Bool, Double?, Double?, Double?)] = [
            (true, nil, nil, nil), (false, nil, 2, 0), (false, nil, 0, nil),
        ]
        #expect(factor(muted, at: 10) == 0)
        #expect(abs(factor(muted, at: 11) - 0.5) < 0.0001)
        #expect(factor(muted, at: 12) == 1)
        // A fade of 0 is a hard edge, never a hidden smoothing.
        #expect(factor(settings, at: 10.001) == 1)
    }

    @Test func aFadeRampsOutTowardsASilentNeighbour() {
        let settings: [(Bool, Double?, Double?, Double?)] = [
            (false, nil, 0, 2), (true, nil, nil, nil),
        ]
        #expect(factor(settings, at: 8) == 1)
        #expect(abs(factor(settings, at: 9) - 0.5) < 0.0001)
        #expect(abs(factor(settings, at: 9.5) - 0.25) < 0.0001)
        #expect(factor(settings, at: 10) == 0)
    }

    @Test func aContinuousBedNeverDipsAtAJoin() {
        let settings: [(Bool, Double?, Double?, Double?)] = [
            (false, nil, nil, nil), (false, nil, nil, nil), (false, nil, nil, nil),
        ]
        for seconds in [9.999, 10, 10.001, 19.999, 20, 20.001] {
            #expect(factor(settings, at: seconds) == 1)
        }
    }

    @Test func outsideEverySegmentTheBedPlays() {
        let settings: [(Bool, Double?, Double?, Double?)] = [(true, nil, nil, nil)]
        #expect(factor(settings, at: 30) == 1)
        #expect(ExportGroup.bgmFactor(ranges: [], groupFade: 0.35, at: 3) == 1)
    }

    @Test func aSegmentWithNoSettingsPlaysTheBed() {
        // Nothing configured means BGM on: a brand-new range, a segment saved before the setting
        // existed and a group with no saved bed settings all play the track (user, 2026-11-26).
        let plain = ExportRange(start: 0, end: 10)
        #expect(plain.bgmMuted == false)
        #expect(plain.bgmSegment(groupFade: 0.35).gain == 1)
        #expect(ExportGroup.bgmFactor(ranges: [plain], groupFade: 0.35, at: 5) == 1)
    }

    @Test func theGroupFadeAppliesWhenASegmentSaysNothing() {
        let settings: [(Bool, Double?, Double?, Double?)] = [
            (true, nil, nil, nil), (false, nil, nil, nil),
        ]
        #expect(abs(factor(settings, at: 10.35, groupFade: 0.35) - 1) < 0.0001)
        #expect(abs(factor(settings, at: 10.175, groupFade: 0.35) - 0.5) < 0.01)
        #expect(factor(settings, at: 10, groupFade: 0) == 1)
    }
}
