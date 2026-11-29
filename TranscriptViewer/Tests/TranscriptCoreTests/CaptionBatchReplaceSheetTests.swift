import CaptionRender
import Foundation
import SwiftUI
import Testing
import ViewInspector

@testable import TranscriptViewer

/// The sheet's draft: each 適用 is one step written beside the movie, and 元に戻す walks back
/// through them restoring the exact earlier texts (user, 2026-11-26).
@MainActor
struct CaptionBatchReplaceSheetTests {
    private func opened() throws -> (CaptionPlanFixture, CaptionBatchDraft) {
        let fixture = try CaptionPlanFixture()
        return (fixture, try CaptionBatchDraft(movie: fixture.movie))
    }

    /// The sheet shows what 適用 will do — each cue's timecode and its text before and after,
    /// with the count — and, once applied, the state each step left and an enabled 元に戻す.
    @Test func theSheetPreviewsEachCueWithItsTimecodeAndBothTextsThenTheStep() throws {
        let (fixture, draft) = try opened()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        draft.find = "ミス"
        draft.replace = "失敗"
        let sheet = CaptionBatchReplaceSheet(draft: draft)
        #expect(try sheet.inspect().find(text: "置換前 → 置換後（1件）").string() == "置換前 → 置換後（1件）")
        #expect(try sheet.inspect().find(text: "0:01.333–0:04.000").string() == "0:01.333–0:04.000")
        #expect(try sheet.inspect().find(text: "なんかミスっ\nてないかなぁ").string() == "なんかミスっ\nてないかなぁ")
        #expect(try sheet.inspect().find(text: "なんか失敗っ\nてないかなぁ").string() == "なんか失敗っ\nてないかなぁ")
        #expect(try !sheet.inspect().find(button: "適用").isDisabled())
        #expect(try sheet.inspect().find(button: "元に戻す").isDisabled())

        try sheet.inspect().find(button: "適用").tap()
        #expect(try sheet.inspect().find(text: "置換の記録（1回）").string() == "置換の記録（1回）")
        // The step itself: what it searched for and the rows it left behind.
        let step = try #require(draft.steps.first)
        let header =
            "「ミス」→「失敗」 1件 " + step.at.formatted(date: .omitted, time: .standard)
        #expect(try sheet.inspect().find(text: header).string() == header)
        // The step's own rows: the text it wrote, now that nothing else matches ミス.
        #expect(
            try sheet.inspect().findAll(ViewType.Text.self)
                .filter { try $0.string() == "なんか失敗っ\nてないかなぁ" }.count == 1)
        #expect(throws: Never.self) { try sheet.inspect().find(text: "この文字を含む字幕はありません") }
        #expect(try !sheet.inspect().find(button: "元に戻す").isDisabled())

        try sheet.inspect().find(button: "元に戻す").tap()
        #expect(throws: (any Error).self) { try sheet.inspect().find(text: "置換の記録（1回）") }
        #expect(try sheet.inspect().find(button: "元に戻す").isDisabled())
    }

    @Test func theSheetSaysWhatToTypeAndWhenNothingMatches() throws {
        let (fixture, draft) = try opened()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let sheet = CaptionBatchReplaceSheet(draft: draft)
        #expect(throws: Never.self) { try sheet.inspect().find(text: "検索する文字を入力してください") }
        #expect(try sheet.inspect().find(button: "適用").isDisabled())
        draft.find = "どこにもない"
        #expect(throws: Never.self) { try sheet.inspect().find(text: "この文字を含む字幕はありません") }
        #expect(try sheet.inspect().find(button: "適用").isDisabled())
    }

    /// A write that fails says why in the footer, so the texts on screen are not taken for saved.
    @Test func theSheetShowsWhyASaveFailed() throws {
        let (fixture, draft) = try opened()
        defer {
            #expect(throws: Never.self) {
                try FileManager.default.setAttributes(
                    [.posixPermissions: 0o755], ofItemAtPath: fixture.folder.path)
                try fixture.remove()
            }
        }
        try FileManager.default.setAttributes(
            [.posixPermissions: 0o555], ofItemAtPath: fixture.folder.path)
        let sheet = CaptionBatchReplaceSheet(draft: draft)
        draft.find = "ミス"
        draft.replace = "失敗"
        try sheet.inspect().find(button: "適用").tap()
        let shown = try sheet.inspect().findAll(ViewType.Text.self)
            .map { try $0.string() }
        #expect(shown.contains { $0.hasPrefix("保存できません") })
    }

    @Test func anApplyWritesTheNewTextsBesideTheMovieAsOneStep() throws {
        let (fixture, draft) = try opened()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        var reloads = 0
        draft.reload = { reloads += 1 }
        draft.find = "ミス"
        draft.replace = "失敗"
        #expect(draft.changes.count == 1)
        #expect(!draft.canUndo)
        draft.apply()
        #expect(reloads == 1)
        #expect(draft.canUndo)
        #expect(draft.steps.count == 1)
        let saved = try CaptionEdits.load(beside: fixture.movie)
        #expect(saved.titles.first?.newText == "なんか失敗っ\nてないかなぁ")
    }

    @Test func eachApplyChainsAndEachUndoRestoresTheExactEarlierTexts() throws {
        let (fixture, draft) = try opened()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        var reloads = 0
        draft.reload = { reloads += 1 }
        draft.find = "ミス"
        draft.replace = "失敗"
        draft.apply()
        let afterFirst = try CaptionEdits.load(beside: fixture.movie)

        // The second replace reads the text the first one wrote.
        draft.find = "失敗"
        draft.replace = "ミス"
        #expect(draft.changes.first?.before == "なんか失敗っ\nてないかなぁ")
        draft.apply()
        #expect(draft.steps.count == 2)

        draft.undo()
        #expect(try CaptionEdits.load(beside: fixture.movie) == afterFirst)
        #expect(draft.steps.count == 1)
        #expect(draft.canUndo)

        // The first step undone too: no edits left, so the file is gone and the plan reads as written.
        draft.undo()
        #expect(!draft.canUndo)
        #expect(draft.steps.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: draft.url.path))
        #expect(reloads == 4)
    }

    @Test func anEmptyFindOrOneThatMatchesNothingWritesNothing() throws {
        let (fixture, draft) = try opened()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        draft.apply()
        draft.find = "どこにもない"
        draft.replace = "x"
        draft.apply()
        #expect(draft.steps.isEmpty)
        #expect(draft.issue == nil)
        #expect(!FileManager.default.fileExists(atPath: draft.url.path))
    }

    @Test func aWriteFailureSaysWhyAndKeepsNoStep() throws {
        let (fixture, draft) = try opened()
        defer {
            #expect(throws: Never.self) {
                try FileManager.default.setAttributes(
                    [.posixPermissions: 0o755], ofItemAtPath: fixture.folder.path)
                try fixture.remove()
            }
        }
        try FileManager.default.setAttributes(
            [.posixPermissions: 0o555], ofItemAtPath: fixture.folder.path)
        draft.find = "ミス"
        draft.replace = "失敗"
        draft.apply()
        #expect(draft.issue?.hasPrefix("保存できません") == true)
        #expect(draft.steps.isEmpty)
        #expect(!draft.canUndo)
    }

    /// The way in: the caption editor of a movie with captions offers 字幕を一括置換 beside
    /// 字幕を編集, and offers neither without a movie (user, 2026-11-26).
    @Test func theEditorOffersBatchReplaceForAMovieWithCaptions() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = CaptionsModel(checkEvery: .seconds(3600))
        model.open(fixture.movie)
        await model.loading?.value
        let editor = CaptionEditButton(captions: model, seconds: 0)
        #expect(
            throws: Never.self
        ) { try editor.inspect().find(viewWithAccessibilityIdentifier: "captions-batch-replace") }
        model.open(nil)
        #expect(
            throws: (any Error).self
        ) { try editor.inspect().find(viewWithAccessibilityIdentifier: "captions-batch-replace") }
    }
}
