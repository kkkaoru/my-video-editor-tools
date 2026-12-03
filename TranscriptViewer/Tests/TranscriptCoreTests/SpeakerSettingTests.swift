import CaptionRender
import Foundation
import Synchronization
import Testing
import TranscriptCore

@testable import TranscriptViewer

/// 話者: the fields hold the plan's speakers, and the names typed in them become the plan's table
/// through the checkout's writer (user, 2026-11-29).
@MainActor
struct SpeakerSettingTests {
    private static func opened(_ fixture: CaptionPlanFixture) async throws -> CaptionsModel {
        let model = CaptionsModel(checkEvery: .seconds(3600))
        model.open(fixture.movie)
        await model.loading?.value
        return model
    }

    @Test func thePlansSpeakersFillTheFields() async throws {
        let model = try await Self.opened(try CaptionPlanFixture(speakers: true))

        #expect(model.speakerNames == ["ひだり", "まんなか", "みぎ"])
        #expect(model.defaultSpeakerName == "みぎ")
    }

    @Test func twoNamesOfTheirOwnAndTheDefaultAmongThemAreNeeded() async throws {
        let model = try await Self.opened(try CaptionPlanFixture(speakers: true))

        model.speakerNames = ["みらいちゃ", "", ""]
        #expect(!model.canApplySpeakers)
        model.speakerNames = ["みらいちゃ", "みらいちゃ", ""]
        #expect(!model.canApplySpeakers)
        model.speakerNames = ["みらいちゃ", "かしすくみるく", ""]
        #expect(!model.canApplySpeakers)
        model.defaultSpeakerName = "かしすくみるく"
        #expect(model.canApplySpeakers)
    }

    @Test func applyingWritesTheTypedNamesInLaneOrder() async throws {
        let fixture = try CaptionPlanFixture(speakers: true)
        let model = try await Self.opened(fixture)
        let sent = Mutex<[(String, [String], String)]>([])
        model.writeSpeakers = { movie, names, speaker in
            sent.withLock { $0.append((movie.lastPathComponent, names, speaker)) }
            return (0, "")
        }
        model.speakerNames = ["みらいちゃ", "かしすくみるく", "熊童子かすみ"]
        model.defaultSpeakerName = "熊童子かすみ"

        model.applySpeakers()
        for _ in 0..<200 where model.applyingSpeakers || model.loading != nil {
            try await Task.sleep(for: .milliseconds(20))
        }

        let written = sent.withLock { $0 }
        #expect(written.count == 1)
        #expect(written.first?.0 == fixture.movie.lastPathComponent)
        #expect(written.first?.1 == ["みらいちゃ", "かしすくみるく", "熊童子かすみ"])
        #expect(written.first?.2 == "熊童子かすみ")
        #expect(model.issue == nil)
        // The fields hold what the plan now says, so the next edit starts from the saved speakers.
        #expect(model.speakerNames == ["ひだり", "まんなか", "みぎ"])
    }

    @Test func aWriterThatFailsSaysWhyAndKeepsTheNames() async throws {
        let model = try await Self.opened(try CaptionPlanFixture(speakers: true))
        model.writeSpeakers = { _, _, _ in (1, "The default speaker is one of the speakers") }
        model.speakerNames = ["あ", "い", ""]
        model.defaultSpeakerName = "い"

        model.applySpeakers()
        for _ in 0..<200 where model.applyingSpeakers {
            try await Task.sleep(for: .milliseconds(20))
        }

        #expect(model.issue == "The default speaker is one of the speakers")
        #expect(model.speakerNames == ["あ", "い", ""])
    }
}
