import AppKit
import CaptionRender
import Foundation
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptViewer

@MainActor
struct CaptionEditorTests {
    @Test func savesTheEditsBesideThePlanAndTheViewerDrawsThem() throws {
        let fixture = try CaptionPlanFixture(speakers: true)
        defer { try? fixture.remove() }
        let before = DeliveryCaptions.stamp(movie: fixture.movie)
        let draft = try CaptionEditDraft(movie: fixture.movie, seconds: 35.0 / 30)
        #expect(draft.lines.map(\.title.text) == ["こんにちは", "やっほー"])
        draft.lines[0].text = "やあ"
        draft.lines[1].speaker = "right"
        draft.edits.offsetY = 8
        draft.setIcon("left") { $0.scale = 2 }
        #expect(draft.save())  // right already speaks then; that caption yields
        draft.lines[1].speaker = "middle"
        #expect(draft.save())
        let saved = try CaptionEdits.decode(Data(contentsOf: draft.url))
        #expect(
            saved.titles == [.init(startFrame: 10, speaker: "left", text: "こんにちは", newText: "やあ")])
        #expect(saved.icons == ["left": .init(scale: 2)])
        let loaded = try #require(try DeliveryCaptions.load(movie: fixture.movie))
        #expect(loaded.plan.titles[0].text == "やあ")
        #expect(DeliveryCaptions.stamp(movie: fixture.movie) != before)
        let again = try CaptionEditDraft(movie: fixture.movie, seconds: 35.0 / 30)
        #expect(again.lines[0].text == "やあ")
        again.lines[0].text = "こんにちは"
        again.edits = CaptionEdits()
        #expect(again.save())
        #expect(!FileManager.default.fileExists(atPath: again.url.path))
    }

    @Test func splitsATitleAndInsertsOneAtThePlayheadAndReadsThemBack() throws {
        let fixture = try CaptionPlanFixture(speakers: true)
        defer { try? fixture.remove() }
        let draft = try CaptionEditDraft(movie: fixture.movie, seconds: 35.0 / 30)
        let sheet = { try CaptionEditSheet(draft: draft) {}.content.inspect() }
        try sheet().find(button: "再生位置で分割").tap()  // the first line, after 2 of 5 graphemes
        #expect(
            draft.lines[0].parts == [
                .init(text: "こん", speaker: "left", startFrame: 10, endFrame: 35),
                .init(text: "にちは", speaker: "left", startFrame: 35, endFrame: 60),
            ])
        draft.lines[0].parts?[1].speaker = "right"
        draft.lines[0].parts?[1].dy = 12
        #expect(draft.save())  // right's own title starts at 50; this part yields
        try sheet().find(viewWithAccessibilityLabel: "分割 2の表示終了").stepper().decrement()
        #expect(draft.lines[0].parts?[1].endFrame == 57)
        draft.lines[0].parts?[1].endFrame = 45
        try sheet().find(button: "再生位置に字幕を挿入").tap()
        #expect(draft.added == [.init(text: "", speaker: "left", startFrame: 35, endFrame: 95)])
        #expect(!draft.save())
        #expect(draft.issue == "保存できません: 分割・挿入した字幕に文字を入れてください")
        try sheet().find(viewWithAccessibilityLabel: "挿入の文字").textField().setInput(" ここ ")
        #expect(draft.save())
        let loaded = try #require(try DeliveryCaptions.load(movie: fixture.movie))
        #expect(
            loaded.plan.titles.prefix(4).map { [$0.text, $0.speaker ?? "", "\($0.startFrame)"] }
                == [
                    ["こん", "left", "10"], ["やっほー", "middle", "30"], ["にちは", "right", "35"],
                    ["ここ", "left", "35"],
                ])
        // Opened again (as after a restart) at the playhead, the saved split and insert return.
        let again = try CaptionEditDraft(movie: fixture.movie, seconds: 40.0 / 30)
        #expect(again.lines[0].parts?.map(\.text) == ["こん", "にちは"])
        #expect(again.shownAdded == [0])
        #expect(again.added.first?.text == "ここ")
        // 編集をすべて消す also drops them, including inserts away from the playhead.
        let elsewhere = try CaptionEditDraft(movie: fixture.movie, seconds: 5)
        #expect(elsewhere.shownAdded.isEmpty && elsewhere.added.count == 1)
        elsewhere.clear()
        #expect(elsewhere.merged().isEmpty)
        try CaptionEditSheet(draft: again) {}.content.inspect().find(button: "分割を戻す").tap()
        try CaptionEditSheet(draft: again) {}.content.inspect().find(button: "この字幕を削除").tap()
        #expect(again.shownAdded.isEmpty)
        #expect(again.save())
        #expect(!FileManager.default.fileExists(atPath: again.url.path))
    }

    @Test func deletesAShownCaptionAndKeepsItHidden() throws {
        let fixture = try CaptionPlanFixture(speakers: true)
        defer { try? fixture.remove() }
        let draft = try CaptionEditDraft(movie: fixture.movie, seconds: 20.0 / 30)
        draft.deleteLine(draft.lines[0].id)
        #expect(draft.save())
        let loaded = try #require(try DeliveryCaptions.load(movie: fixture.movie))
        #expect(loaded.plan.titles.allSatisfy { $0.text != "こんにちは" })
        let again = try CaptionEditDraft(movie: fixture.movie, seconds: 20.0 / 30)
        #expect(again.lines.allSatisfy { $0.title.text != "こんにちは" })
    }

    @Test func movesOneCaptionAndKeepsTheMove() throws {
        let fixture = try CaptionPlanFixture(speakers: true)
        defer { try? fixture.remove() }
        let draft = try CaptionEditDraft(movie: fixture.movie, seconds: 20.0 / 30)
        let before = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan.titles[0]
        let sheet = { try CaptionEditSheet(draft: draft) {}.content.inspect() }
        try sheet().find(viewWithAccessibilityLabel: "字幕の左右").stepper().increment()
        try sheet().find(viewWithAccessibilityLabel: "字幕の上下（下へ +）").stepper().decrement()
        #expect(draft.save())
        let moved = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan.titles[0]
        #expect(moved.x == before.x + 4)
        #expect(moved.y == before.y + 4)
        let again = try CaptionEditDraft(movie: fixture.movie, seconds: 20.0 / 30)
        #expect(again.lines[0].dx == 4)
        #expect(again.lines[0].dy == -4)
        again.clear()
        #expect(again.merged().isEmpty)
    }

    @Test func typingTurnsOffPerMovieAtOnceAndIsSaved() async throws {
        let fixture = try CaptionPlanFixture(speakers: true)
        defer { try? fixture.remove() }
        let captions = CaptionsModel(checkEvery: .seconds(3600))
        captions.open(fixture.movie)
        await captions.loading?.value
        #expect(captions.typesOn)  // the plan's own onsets type on
        try CaptionStyleOptions(model: captions).inspect()
            .find(viewWithAccessibilityLabel: "字幕アニメーション").toggle().tap()
        await captions.loading?.value
        #expect(!captions.typesOn)
        #expect(captions.captions?.plan.titles[0].graphemeFrames == [10, 10, 10, 10, 10])
        let draft = try CaptionEditDraft(movie: fixture.movie, seconds: 0)
        #expect(draft.edits.typeOn == false)
        draft.clear()
        #expect(draft.edits.typeOn == false)  // kept like the margins
        captions.setTypeOn(true)
        await captions.loading?.value
        #expect(captions.captions?.plan.titles[0].graphemeFrames == [10, 13, 16, 19, 22])
    }

    @Test func aSplitCanHandTheRestToTheOtherSpeakerAndSaveStaysBelow() throws {
        let fixture = try CaptionPlanFixture(speakers: true)
        defer { try? fixture.remove() }
        let draft = try CaptionEditDraft(movie: fixture.movie, seconds: 35.0 / 30)
        let sheet = CaptionEditSheet(draft: draft) {}
        try sheet.content.inspect().find(button: "後ろを別の話者に").tap()
        #expect(
            draft.lines[0].parts == [
                .init(text: "こん", speaker: "left", startFrame: 10, endFrame: 35),
                .init(text: "にちは", speaker: "middle", startFrame: 35, endFrame: 60),
            ])
        #expect(throws: (any Error).self) { try sheet.content.inspect().find(button: "保存") }
        #expect(try sheet.footer.inspect().find(button: "保存").isDisabled() == false)
        #expect(CaptionEditSheet.height > 360)
    }

    @Test func nothingIsInsertedAtTheEndOfTheMovie() throws {
        let fixture = try CaptionPlanFixture(speakers: true)
        defer { try? fixture.remove() }
        let draft = try CaptionEditDraft(movie: fixture.movie, seconds: 10)
        draft.insert()
        #expect(draft.added.isEmpty)
        #expect(draft.issue == "ここには字幕を挿入できません（動画の終わりか次の字幕の直前）")
        #expect(CaptionEditSheet.clock(1234, rate: 30) == "0:41.1")
        #expect(CaptionEditSheet.clock(1867, rate: 30) == "1:02.2")
    }

    /// A 40x20 PNG in `folder`, as a chosen image.
    private static func picture(in folder: URL) throws -> URL {
        let bitmap = try #require(
            NSBitmapImageRep(
                bitmapDataPlanes: nil, pixelsWide: 40, pixelsHigh: 20, bitsPerSample: 8,
                samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                bytesPerRow: 0, bitsPerPixel: 0))
        let url = folder.appending(path: "chosen.png")
        try #require(bitmap.representation(using: .png, properties: [:])).write(to: url)
        return url
    }

    @Test func chosenImagesAreCopiedBesideTheMovieAndClearKeepsTheLogoAndNames() throws {
        let fixture = try CaptionPlanFixture(speakers: true)
        defer { try? fixture.remove() }
        let draft = try CaptionEditDraft(movie: fixture.movie, seconds: 35.0 / 30)
        let chosen = try Self.picture(in: fixture.folder)
        try draft.replaceLogo(with: chosen)
        let logo = try #require(draft.edits.logo)
        #expect(logo.box == [384, 27, 1152, 576])
        #expect(logo.image.hasPrefix("synthetic-multi.logo-") && logo.image.hasSuffix(".png"))
        #expect(
            FileManager.default.fileExists(
                atPath: fixture.movie.deletingLastPathComponent().appending(path: logo.image).path))
        draft.scaleLogo(to: 576)
        #expect(draft.edits.logo?.box == [672, 27, 576, 288])
        try draft.replaceIcon("left", with: chosen)
        #expect(draft.icon("left").image?.hasPrefix("synthetic-multi.speaker-left-") == true)
        draft.label.share = 0.25
        draft.label.fontName = "NoSuchFont-Bold"
        #expect(!draft.save())
        #expect(draft.issue?.contains("NoSuchFont-Bold") == true)
        draft.label.fontName = nil
        #expect(draft.save())
        let loaded = try #require(try DeliveryCaptions.load(movie: fixture.movie))
        #expect(loaded.plan.logo?.box == [672, 27, 576, 288])
        #expect(loaded.plan.label?.share == 0.25)
        #expect(loaded.speakerIcons.keys.sorted() == ["#logo", "left", "right"])
        draft.clear()
        #expect(draft.edits == CaptionEdits(logo: draft.edits.logo, label: .init(share: 0.25)))
        #expect(draft.edits.logo != nil)
        let text = fixture.folder.appending(path: "chosen.txt")
        try Data("not a picture".utf8).write(to: text)
        #expect(throws: CaptionEditError.self) { try draft.replaceIcon("left", with: text) }
    }

    @Test func aOneSpeakerMovieTakesTextATextLogoAndSafeZones() async throws {
        let fixture = try CaptionPlanFixture()
        defer { try? fixture.remove() }
        let draft = try CaptionEditDraft(movie: fixture.movie, seconds: 20.0 / 30)
        #expect(draft.speakers.isEmpty)
        #expect(draft.lines.map(\.title.text) == ["ふぅ"])
        draft.lines[0].text = "ふう"
        draft.addBanner()
        draft.edits.banner?.text = "お泊り"
        let style = try #require(draft.edits.banner?.style)
        draft.setBannerSize(style.fontSize * 2)
        draft.setBannerStyle("gradientTop", "#4A1766")
        let banner = try #require(draft.edits.banner)
        #expect(banner.top == 27)
        #expect(banner.style.fontSize == style.fontSize * 2)
        #expect(banner.style.rim == style.rim * 2)
        #expect(banner.style.gradientTop == "#4A1766")
        draft.setBannerStyle("fontName", "NoSuchFont-Bold")
        #expect(!draft.save())
        draft.setBannerStyle("fontName", style.fontName)
        #expect(draft.save())
        draft.clear()
        #expect(draft.edits.banner == banner)
        // No file watch: its reload would cancel the awaited one.
        let captions = CaptionsModel(checkEvery: .seconds(3600))
        captions.open(fixture.movie)
        await captions.loading?.value
        #expect(captions.captions?.plan.titles[0].text == "ふう")
        #expect(captions.hasIcons)
        #expect(captions.safePercents == nil)  // the version 1 fixture has no margins
        captions.setSafeZone(.init(left: 5, right: 50, top: 10, bottom: 41))
        await captions.loading?.value
        let percents = try #require(captions.safePercents)
        #expect(percents == .init(left: 5, right: 40, top: 10, bottom: 40))
        captions.showsSafeZone = true
        #expect(captions.underlay != nil)
        let saved = try CaptionEdits.decode(Data(contentsOf: draft.url))
        #expect((saved.safeLeftPercent, saved.safeRightPercent) == (5, 40))
        #expect((saved.safeTopPercent, saved.safeBottomPercent) == (10, 40))
        #expect(saved.banner?.text == "お泊り")
    }

    /// 2026-11-12 (user): the safe zone is drawn over the movie and its captions, on or off by
    /// a saved switch; off, the captions still keep out of it, and it is never exported.
    /// 2026-11-13 (user): shown by default for a movie with captions, switched per movie.
    @Test func theSafeZoneOverlaysTheMovieBySavedSwitchAndHiddenStillHoldsTheCaptions()
        async throws
    {
        let fixture = try CaptionPlanFixture()
        defer { try? fixture.remove() }
        let name = "CaptionEditorTests.safeZone.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let captions = CaptionsModel(defaults: defaults, checkEvery: .seconds(3600))
        captions.open(fixture.movie)
        await captions.loading?.value
        #expect(captions.showsSafeZone)  // on by default
        #expect(captions.safeZone == nil)  // the version 1 fixture has no margins to draw
        captions.showsSafeZone = false
        captions.setSafeZone(.init(left: 10, right: 20, top: 0, bottom: 0))
        await captions.loading?.value
        #expect(captions.safeZone == nil)
        let hidden = try #require(captions.placed)
        #expect((hidden.safeLeft, hidden.safeRight) == (192, 384))  // held while not drawn
        #expect(captions.underlay == nil)  // no nameplate or icons
        captions.showsSafeZone = true
        let bands = try #require(captions.overlaySettings.safeZone?.bitmap)
        #expect((bands.width, bands.height) == (1920, 1080))
        let row = { (x: Int) in Array(bands.rgba[(x * 4)..<(x * 4 + 4)]) }
        #expect(row(0) == [255, 80, 80, 64])
        #expect(row(191) == [255, 80, 80, 220])
        #expect(row(193) == [0, 0, 0, 0])
        #expect(row(1536) == [255, 80, 80, 220])
        #expect(row(1919) == [255, 80, 80, 64])
        // The bands are not in the exported nameplate and icons.
        #expect(captions.underlay == nil)
        // A changed margin moves them at once.
        captions.setSafeZone(.init(left: 5, right: 20, top: 10, bottom: 0))
        await captions.loading?.value
        let moved = try #require(captions.safeZone?.bitmap.rgba)
        let pixel = { (x: Int, y: Int) in
            Array(moved[((y * 1920 + x) * 4)..<((y * 1920 + x) * 4 + 4)])
        }
        #expect(pixel(150, 200) == [0, 0, 0, 0])
        // The top band runs between the sides down to 10% of the height, its edge a line.
        #expect(pixel(150, 0) == [255, 80, 80, 64])
        #expect(pixel(150, 107) == [255, 80, 80, 220])
        #expect(pixel(150, 1079) == [0, 0, 0, 0])
        let reopen = { () async -> CaptionsModel in
            let model = CaptionsModel(defaults: defaults, checkEvery: .seconds(3600))
            model.open(fixture.movie)
            await model.loading?.value
            return model
        }
        #expect(await reopen().showsSafeZone)
        captions.showsSafeZone = false
        #expect(captions.safeZone == nil)
        #expect(!(await reopen().showsSafeZone))
        // 左右を連動 is on until switched off, then off for every movie.
        #expect(await reopen().linksSafeSides)
        captions.linksSafeSides = false
        #expect(!(await reopen().linksSafeSides))
        // Another movie keeps its own switch: on by default.
        let other = try CaptionPlanFixture()
        defer { try? other.remove() }
        let elsewhere = CaptionsModel(defaults: defaults, checkEvery: .seconds(3600))
        elsewhere.open(other.movie)
        await elsewhere.loading?.value
        #expect(elsewhere.showsSafeZone)
    }

    /// 2026-11-12: the text logo's rows pushed the safe zone below the popover's fold, where it
    /// looked gone. It is a slider and a number per side, above the look, on any movie.
    @Test func theSafeZoneLeadsThePanelWithASliderAndANumberPerSide() async throws {
        let fixture = try CaptionPlanFixture()
        defer { try? fixture.remove() }
        let captions = CaptionsModel(checkEvery: .seconds(3600))
        captions.open(fixture.movie)
        await captions.loading?.value
        #expect(captions.speakers.isEmpty)
        let panel = { try CaptionStyleOptions(model: captions).inspect() }
        let toggles = try panel().findAll(ViewType.Toggle.self).map {
            try $0.accessibilityLabel().string()
        }
        #expect(toggles.prefix(2) == ["セーフゾーンを画面に重ねて表示", "アイコン表示"])
        try panel().find(button: "既定値で設定").tap()
        await captions.loading?.value
        let defaults = CaptionsModel.defaultSafeZone
        let set = try #require(captions.safePercents)
        #expect(abs(set.top - defaults.top) < 0.05 && set.bottom == defaults.bottom)
        // Linked (the default), one side moves the other.
        try panel().find(viewWithAccessibilityLabel: "セーフゾーンの左（%、数値）").textField()
            .setInput("10")
        await captions.loading?.value
        #expect((captions.safePercents?.left, captions.safePercents?.right) == (10, 10))
        captions.linksSafeSides = false
        try panel().find(viewWithAccessibilityLabel: "セーフゾーンの左（%、数値）").textField()
            .setInput("7.5")
        await captions.loading?.value
        #expect((captions.safePercents?.left, captions.safePercents?.right) == (7.5, 10))
        try panel().find(viewWithAccessibilityLabel: "セーフゾーンの上（高さに対する割合）").slider()
            .setValue(0.25)
        await captions.loading?.value
        #expect(captions.safePercents?.top == 10)
        try panel().find(viewWithAccessibilityLabel: "セーフゾーンの右（幅に対する割合）").slider()
            .setValue(0.3)  // SwiftUI keeps a slider's value as a share of its range: 12 of 40
        await captions.loading?.value
        // Drawn back from the plan's whole pixels: 12% of the fixture's width rounds to 11.98.
        #expect(abs((captions.safePercents?.right ?? 0) - 12) < 0.05)
        let saved = try CaptionEdits.decode(
            Data(contentsOf: DeliveryCaptions.sibling(of: fixture.movie, CaptionEdits.suffix)))
        #expect((saved.safeLeftPercent, saved.safeRightPercent) == (7.5, 12))
    }

    @Test func theTextLogosLookChangesAtOnceAndIsSaved() async throws {
        let fixture = try CaptionPlanFixture()
        defer { try? fixture.remove() }
        let draft = try CaptionEditDraft(movie: fixture.movie, seconds: 0)
        draft.addBanner()
        #expect(draft.save())
        let captions = CaptionsModel(checkEvery: .seconds(3600))
        captions.open(fixture.movie)
        await captions.loading?.value
        let style = try #require(captions.bannerStyle)
        let before = captions.revision
        captions.setBannerStyle("gradientTop", "#112233")
        captions.setBannerStyle("whiteBorder", style.keyline)
        captions.setBannerStyle("shadowOpacity", 0.0)
        captions.setBannerStyle("rim", -1.0)  // not a valid style: ignored
        #expect(captions.revision == before + 3)  // redrawn at once, before any reload
        #expect(captions.bannerStyle?.gradientTop == "#112233")
        #expect(captions.underlay != nil)
        let saved = try #require(try CaptionEdits.decode(Data(contentsOf: draft.url)).banner)
        #expect(saved.style.gradientTop == "#112233")
        #expect(saved.style.whiteBorder == style.keyline)
        #expect(saved.style.shadowOpacity == 0)
        #expect(saved.style.rim == style.rim)
        captions.reload()
        await captions.loading?.value
        #expect(captions.pendingBannerStyle == nil)
        #expect(captions.bannerStyle == saved.style)
        // The look panel's own controls, the same kind as the captions'; each step reads the
        // panel anew, as the window does after a change.
        let panel = { try CaptionStyleOptions(model: captions).inspect() }
        try panel().find(viewWithAccessibilityLabel: "文字ロゴの下の色のカラーコード（#RRGGBB）")
            .textField().setInput("#445566")
        #expect(captions.bannerStyle?.gradientBottom == "#445566")
        let rim = try #require(captions.bannerStyle?.rim)
        try panel().find(viewWithAccessibilityLabel: "文字ロゴの太さ（数値）").textField()
            .setInput("4")
        #expect(captions.bannerStyle?.faceGrow == 4)
        #expect(captions.bannerStyle?.rim == rim + 4 - style.faceGrow)
        let heavy = try #require(captions.bannerStyle)
        try panel().find(viewWithAccessibilityLabel: "文字ロゴの内側の縁の幅（数値）").textField()
            .setInput("6")
        #expect(captions.bannerStyle?.whiteBorder == heavy.keyline + 6)
        #expect(captions.bannerStyle?.rim == heavy.keyline + 6 + heavy.rim - heavy.whiteBorder)
        try panel().find(viewWithAccessibilityLabel: "文字ロゴの外側の縁の幅（数値）").textField()
            .setInput("3")
        #expect(captions.bannerStyle?.rim == heavy.keyline + 6 + 3)
        try panel().find(viewWithAccessibilityLabel: "文字ロゴの外側の縁の色のカラーコード（#RRGGBB）")
            .textField().setInput("#aa0000")
        #expect(captions.bannerStyle?.rimColor == "#AA0000")
        _ = try panel().find(viewWithAccessibilityLabel: "文字ロゴの内側の縁の色").colorPicker()
        _ = try panel().find(viewWithAccessibilityLabel: "文字ロゴの内側の縁の幅").slider()
        let coloured = try CaptionEdits.decode(Data(contentsOf: draft.url)).banner?.style
        #expect(coloured?.rimColor == "#AA0000")
        _ = try panel().find(viewWithAccessibilityLabel: "文字ロゴの上の色").colorPicker()
    }
}
