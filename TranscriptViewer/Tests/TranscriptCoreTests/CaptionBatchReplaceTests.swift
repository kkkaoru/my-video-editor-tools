import CaptionRender
import Foundation
import Testing

@testable import TranscriptCore

/// Find → replace over one movie's captions: which titles change, where they are, and that a
/// second replace reads the text the first one wrote (user, 2026-11-26).
struct CaptionBatchReplaceTests {
    static let fixture = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .appendingPathComponent("tests/fixtures/caption-plan-v1.json")

    private func plan() throws -> CaptionPlan {
        try CaptionPlan.decode(Data(contentsOf: Self.fixture))
    }

    @Test func findsTheTitlesHoldingTheTextWithTheirPositions() throws {
        let plan = try plan()
        let changes = CaptionBatchReplace.changes(
            plan: plan, edits: CaptionEdits(), find: "ありがとう", replace: "ありがと")
        #expect(changes.count == 1)
        let change = try #require(changes.first)
        #expect(change.before == "来てくれてありがとう\nございます")
        #expect(change.after == "来てくれてありがと\nございます")
        #expect(change.position(rate: plan.rate) == "0:04.000–0:05.233")
        // The preview rows are keyed by the plan's title index.
        #expect(change.id == change.index)
    }

    @Test func anEmptyFindMatchesNothing() throws {
        let plan = try plan()
        #expect(
            CaptionBatchReplace.changes(plan: plan, edits: CaptionEdits(), find: "", replace: "x")
                .isEmpty)
    }

    @Test func aSecondReplaceReadsTheTextTheFirstWrote() throws {
        let plan = try plan()
        let first = CaptionBatchReplace.changes(
            plan: plan, edits: CaptionEdits(), find: "ミス", replace: "失敗")
        let edits = CaptionBatchReplace.applying(first, to: CaptionEdits(), plan: plan)
        let saved = try #require(edits.titles.first)
        // The plan's own text still identifies the title; the new text is the edit.
        #expect(saved.text == "なんかミスっ\nてないかなぁ")
        #expect(saved.newText == "なんか失敗っ\nてないかなぁ")
        let second = CaptionBatchReplace.changes(
            plan: plan, edits: edits, find: "失敗", replace: "誤り")
        #expect(second.map(\.before) == ["なんか失敗っ\nてないかなぁ"])
        let twice = CaptionBatchReplace.applying(second, to: edits, plan: plan)
        #expect(twice.titles.first?.newText == "なんか誤りっ\nてないかなぁ")
        #expect(twice.titles.count == 1)
    }

    @Test func returningATitleToItsPlanTextDropsTheEdit() throws {
        let plan = try plan()
        let changed = CaptionBatchReplace.applying(
            CaptionBatchReplace.changes(
                plan: plan, edits: CaptionEdits(), find: "ミス", replace: "失敗"),
            to: CaptionEdits(), plan: plan)
        let back = CaptionBatchReplace.applying(
            CaptionBatchReplace.changes(plan: plan, edits: changed, find: "失敗", replace: "ミス"),
            to: changed, plan: plan)
        #expect(back.isEmpty)
    }

    @Test func everyOccurrenceInATitleIsReplaced() throws {
        #expect(
            CaptionBatchReplace.replacing("あああ", find: "あ", replace: "い") == "いいい")
        #expect(CaptionBatchReplace.replacing("aAa", find: "a", replace: "b") == "bbb")
        #expect(
            CaptionBatchReplace.replacing("aAa", find: "a", replace: "b", caseSensitive: true)
                == "bAb")
        // Deleting is a replacement too, and an empty find never loops.
        #expect(CaptionBatchReplace.replacing("かな", find: "な", replace: "") == "か")
        #expect(CaptionBatchReplace.replacing("かな", find: "", replace: "x") == "かな")
    }

    @Test func aRemovedTitleIsLeftAlone() throws {
        let plan = try plan()
        let title = try #require(plan.titles.first)
        let edits = CaptionEdits(
            titles: [
                .init(
                    startFrame: title.startFrame, speaker: title.speaker, text: title.text,
                    removed: true)
            ])
        #expect(
            CaptionBatchReplace.changes(plan: plan, edits: edits, find: "ふぅ", replace: "ふう")
                .isEmpty)
    }

    @Test func theClockReadsFramesAsTime() {
        #expect(CaptionBatchReplace.clock(frame: 0, rate: 30) == "0:00.000")
        #expect(CaptionBatchReplace.clock(frame: 372, rate: 30) == "0:12.400")
        #expect(CaptionBatchReplace.clock(frame: 30 * 61, rate: 30) == "1:01.000")
        #expect(CaptionBatchReplace.clock(frame: 30 * 3725, rate: 30) == "1:02:05.000")
        #expect(CaptionBatchReplace.clock(frame: 5, rate: 0) == "0:00.000")
    }
}
