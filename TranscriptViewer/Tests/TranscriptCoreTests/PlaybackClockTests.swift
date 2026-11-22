import SwiftUI
import Synchronization
import Testing
import ViewInspector

@testable import TranscriptCore
@testable import TranscriptViewer

struct PlaybackClockTests {
    @Test(arguments: [
        (0.0, "00:00.000"), (1.25, "00:01.250"), (62.3, "01:02.300"), (599.9994, "09:59.999"),
        (599.9996, "10:00.000"), (3599.999, "59:59.999"), (3600, "1:00:00.000"),
        (3723.456, "1:02:03.456"), (36_000.5, "10:00:00.500"), (-3, "00:00.000"),
        (.nan, "00:00.000"), (.infinity, "00:00.000"),
    ])
    func labelsShowMilliseconds(seconds: Double, expected: String) {
        #expect(PlaybackClock.label(seconds) == expected)
    }

    @Test func rangesJoinBothEnds() {
        #expect(PlaybackClock.range(1, 2.5) == "00:01.000 – 00:02.500")
    }

    @Test(arguments: [
        (0.0, "00:00"), (1.99, "00:01"), (62.3, "01:02"), (599.999, "09:59"),
        (3599.999, "59:59"), (3600, "1:00:00"), (3723.456, "1:02:03"),
        (36_000.5, "10:00:00"), (-3, "00:00"), (.nan, "00:00"), (.infinity, "00:00"),
    ])
    func shortLabelsDropMillisecondsFromLengths(seconds: Double, expected: String) {
        #expect(PlaybackClock.shortLabel(seconds) == expected)
    }
}

@MainActor
struct PlaybackTimeReadoutTests {
    @Test(.timeLimit(.minutes(1)))
    func aPausedReadoutRedrawsOnceTheLengthIsKnown() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.movie)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let video = VideoTranscript(
            title: "t", movieURL: fixture.movie, transcriptURL: fixture.movie, cues: [])
        session.videos = [video]
        session.selectedVideoID = video.id
        session.openSelection()
        let changed = Mutex(false)
        withObservationTracking {
            _ = session.duration
        } onChange: {
            changed.withLock { $0 = true }
        }
        for _ in 0..<500 where !changed.withLock({ $0 }) {
            try await Task.sleep(for: .milliseconds(10))
        }
        #expect(changed.withLock { $0 })
        #expect(session.duration > 0)
    }

    @Test func readoutShowsThePlayheadWithMillisecondsAndTheLengthWithout() throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.videos = [fixture.video]
        session.selectedVideoID = fixture.video.id
        session.openSelection()
        session.updateCue(at: 0.25)
        #expect(session.displaySeconds == 0.25)
        let copied = Mutex<[String]>([])
        let confirmation = PlaybackTimeConfirmation()
        let readout = PlaybackTimeReadout(
            session: session,
            copy: { text in copied.withLock { $0.append(text) } },
            confirmation: confirmation)
        let inspected = try readout.inspect()
        #expect(try inspected.find(text: "00:00.250 / 00:01").string() == "00:00.250 / 00:01")
        let button = try inspected.find(viewWithAccessibilityIdentifier: "playback-time").button()
        #expect(try button.accessibilityLabel().string() == "再生位置 00:00.250 / 00:01")
        try button.tap()
        #expect(copied.withLock { $0 } == ["00:00.250"])
        #expect(confirmation.copied)
        #expect(
            try readout.inspect().find(text: "コピーしました").string() == "コピーしました")
        let root = try TranscriptRootView(session: session).inspect()
        #expect(throws: Never.self) {
            try root.find(viewWithAccessibilityIdentifier: "playback-time")
        }
    }

    @Test func theCopiedConfirmationHidesItselfAgain() async throws {
        let confirmation = PlaybackTimeConfirmation()
        confirmation.show(hideAfter: .milliseconds(10))
        #expect(confirmation.copied)
        for _ in 0..<100 where confirmation.copied {
            try await Task.sleep(for: .milliseconds(5))
        }
        #expect(!confirmation.copied)
        confirmation.cancel()
        confirmation.show(hideAfter: .seconds(5))
        confirmation.cancel()
    }
}

@MainActor
struct ClipTimeLabelTests {
    @Test func clipRowsShowMillisecondRangesAndKeepTheirDefaultActionsInert() {
        let panel = ClipsPanel(model: ClipsModel(api: nil)) { _, _, _ in }
        panel.seek(1)
        let row = ClipRow(clip: twoRangeClip, cursor: nil) { _, _, _ in }
        row.select()
        #expect(row.rangeLabel(1, twoRangeClip.ranges[1]) == "2. 05:00.000〜（20.0秒）")
    }
}
