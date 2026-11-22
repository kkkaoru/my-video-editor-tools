import AVKit
import AppKit
import CaptionRender
import SwiftUI
import Synchronization
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptViewer

/// A silent 1920×1080 30 fps colour movie (10 s: the fixture plan's length); never a recording.
@concurrent
func writeCaptionMovie(_ movie: URL, seconds: Int = 4) async throws {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
    process.arguments = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
        "color=c=gray:s=1920x1080:r=30:d=\(seconds)", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        movie.path,
    ]
    process.standardOutput = FileHandle.nullDevice
    process.standardError = FileHandle.nullDevice
    let status = try await withCheckedThrowingContinuation {
        (continuation: CheckedContinuation<Int32, any Error>) in
        process.terminationHandler = { continuation.resume(returning: $0.terminationStatus) }
        do {
            try process.run()
        } catch {
            process.terminationHandler = nil
            continuation.resume(throwing: error)
        }
    }
    #expect(status == 0)
}

@MainActor
struct CaptionsModelTests {
    private static func suite() throws -> (UserDefaults, String) {
        let name = "CaptionsModelTests-\(UUID().uuidString)"
        return (try #require(UserDefaults(suiteName: name)), name)
    }

    /// The model with `movie`'s plan opened and loaded.
    private static func opened(_ movie: URL, defaults: UserDefaults? = nil) async throws
        -> CaptionsModel
    {
        let model = CaptionsModel(defaults: defaults)
        model.open(movie)
        await model.loading?.value
        return model
    }

    @Test func captionsDefaultOnUnlessBurnedAndEachMovieKeepsItsChoice() async throws {
        let plain = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try plain.remove() } }
        let burned = try CaptionPlanFixture([("\"burned\": false", "\"burned\": true")])
        defer { #expect(throws: Never.self) { try burned.remove() } }
        let (defaults, name) = try Self.suite()
        defer { defaults.removePersistentDomain(forName: name) }
        let model = try await Self.opened(plain.movie, defaults: defaults)
        #expect(model.isShown)
        model.isShown = false
        model.open(burned.movie)
        #expect(!model.isShown)
        await model.loading?.value
        #expect(!model.isShown)
        model.isShown = true
        let reopened = try await Self.opened(plain.movie, defaults: defaults)
        #expect(!reopened.isShown)
        reopened.open(burned.movie)
        await reopened.loading?.value
        #expect(reopened.isShown)
        reopened.open(nil)
        #expect(reopened.captions == nil)
        reopened.isShown = true
        #expect(!reopened.isShown)
    }

    @Test func aFailedLoadIsReportedAndAStaleLoadIsDropped() async throws {
        let fixture = try CaptionPlanFixture([("synthetic-review.mp4", "other.mp4")])
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = try await Self.opened(fixture.movie)
        #expect(model.captions == nil)
        #expect(model.issue == "字幕プランが別の動画（other.mp4）のものです")
        model.report("描画失敗")
        #expect(model.issue == "描画失敗")
        let plain = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try plain.remove() } }
        model.open(plain.movie)
        let stale = model.loading
        model.open(nil)
        await stale?.value
        #expect(model.captions == nil)
        #expect(model.issue == nil)
    }

    @Test func theAlignButtonRunsTheFixerAndShowsTheRewrittenPlan() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = try await Self.opened(fixture.movie)
        let calls = Mutex([URL]())
        model.alignRows = { movie in
            calls.withLock { $0.append(movie) }
            return (0, "movie.captions.json: 3 captions, 3 aligned")
        }
        model.alignCaptions()
        #expect(model.aligningPlan)
        try await Self.waitUntil { !model.aligningPlan }
        #expect(calls.withLock { $0 } == [fixture.movie])
        #expect(model.issue == nil)
        model.alignCaptions()
        try await Self.waitUntil { !model.aligningPlan }
        #expect(calls.withLock { $0 }.count == 2)
    }

    @Test func aFailedAlignIsReportedAndLeavesThePlanAlone() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = try await Self.opened(fixture.movie)
        model.alignRows = { _ in (1, "replay.caption_rows: no icon spans\n") }
        model.alignCaptions()
        try await Self.waitUntil { !model.aligningPlan }
        #expect(model.issue == "replay.caption_rows: no icon spans")
        #expect(model.captions != nil)
        model.open(nil)
        model.alignCaptions()
        #expect(!model.aligningPlan)
    }

    @MainActor
    private static func waitUntil(
        _ condition: @MainActor () -> Bool
    ) async throws {
        for _ in 0..<400 where !condition() {
            try await Task.sleep(for: .milliseconds(5))
        }
    }

    @Test func aReloadReadsTheNewFileAndABadOneKeepsTheCaptionsShown() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = CaptionsModel(checkEvery: .seconds(3600))
        model.open(fixture.movie)
        await model.loading?.value
        #expect(model.captions?.plan.burned == false)
        let before = model.revision
        model.hiddenSpeakers = ["a"]
        let text = try String(contentsOf: fixture.plan, encoding: .utf8)
        try text.replacingOccurrences(of: "\"burned\": false", with: "\"burned\": true")
            .write(to: fixture.plan, atomically: true, encoding: .utf8)
        model.reload()
        await model.loading?.value
        #expect(model.captions?.plan.burned == true)
        #expect(model.hiddenSpeakers == ["a"])
        #expect(model.revision > before)
        try "not json".write(to: fixture.plan, atomically: true, encoding: .utf8)
        model.reload()
        await model.loading?.value
        #expect(model.captions?.plan.burned == true)
        #expect(model.issue?.hasPrefix("字幕プランを読み込めません") == true)
        try text.write(to: fixture.plan, atomically: true, encoding: .utf8)
        model.reload()
        await model.loading?.value
        #expect(model.captions?.plan.burned == false)
        #expect(model.issue == nil)
        try FileManager.default.removeItem(at: fixture.plan)
        model.reload()
        await model.loading?.value
        #expect(model.captions == nil)
        model.open(nil)
        model.reload()
        #expect(model.captions == nil)
    }

    @Test(.timeLimit(.minutes(1)))
    func aChangedPlanFileIsReadWithoutReopeningAndAMissingOneIsIgnored() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = CaptionsModel(checkEvery: .milliseconds(5))
        model.open(fixture.movie)
        await model.loading?.value
        #expect(model.captions?.plan.burned == false)
        let text = try String(contentsOf: fixture.plan, encoding: .utf8)
        try FileManager.default.removeItem(at: fixture.plan)
        try await Task.sleep(for: .milliseconds(50))
        #expect(model.captions?.plan.burned == false)
        try text.replacingOccurrences(of: "\"burned\": false", with: "\"burned\": true")
            .write(to: fixture.plan, atomically: true, encoding: .utf8)
        while model.captions?.plan.burned != true {
            try await Task.sleep(for: .milliseconds(5))
        }
        model.open(nil)
        try text.write(to: fixture.plan, atomically: true, encoding: .utf8)
        try await Task.sleep(for: .milliseconds(50))
        #expect(model.captions == nil)
    }

    @Test func aStampTellsVersionsApartAndIsNilWithoutAPlan() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let first = DeliveryCaptions.stamp(movie: fixture.movie)
        #expect(first != nil)
        #expect(DeliveryCaptions.stamp(movie: fixture.movie) == first)
        try "x".write(to: fixture.plan, atomically: true, encoding: .utf8)
        #expect(DeliveryCaptions.stamp(movie: fixture.movie) != first)
        try FileManager.default.removeItem(at: fixture.plan)
        #expect(DeliveryCaptions.stamp(movie: fixture.movie) == nil)
    }

    @Test func fillStaysThePlansUntilChangedAndResetsToIt() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let (defaults, name) = try Self.suite()
        defer { defaults.removePersistentDomain(forName: name) }
        let model = try await Self.opened(fixture.movie, defaults: defaults)
        #expect(model.fill == nil)
        #expect(model.top == "#97D8F7")
        #expect(model.bottom == "#2FB0EE")
        model.usesGradient = false
        #expect(model.fill == CaptionFill(top: "#97D8F7", bottom: "#2FB0EE", gradient: false))
        model.topColour = "#FF0000"
        model.showsNameplate = false
        let saved = try await Self.opened(fixture.movie, defaults: defaults)
        #expect(saved.topColour == "#FF0000")
        #expect(!saved.usesGradient)
        #expect(!saved.showsNameplate)
        #expect(
            model.overlaySettings.fill
                == CaptionFill(top: "#FF0000", bottom: "#2FB0EE", gradient: false))
        #expect(model.overlaySettings.showsCaptions)
        #expect(model.overlaySettings.underlay == nil)
        model.reset()
        #expect(model.fill == nil)
        #expect(model.showsNameplate)
        let reset = try await Self.opened(fixture.movie, defaults: defaults)
        #expect(reset.topColour == nil)
        model.open(nil)
        #expect(model.top == "#FFFFFF")
        #expect(model.bottom == "#FFFFFF")
    }

    @Test func theBorderColourIsThePlansUntilChangedThenSavedForTheVideo() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let (defaults, name) = try Self.suite()
        defer { defaults.removePersistentDomain(forName: name) }
        let model = try await Self.opened(fixture.movie, defaults: defaults)
        #expect(model.border == "#FFFFFF")
        model.borderColour = "#2DB84B"
        #expect(
            model.fill
                == CaptionFill(
                    top: "#97D8F7", bottom: "#2FB0EE", gradient: true, border: "#2DB84B"))
        let saved = try await Self.opened(fixture.movie, defaults: defaults)
        #expect(saved.borderColour == "#2DB84B")
        #expect(saved.border == "#2DB84B")
        model.reset()
        #expect(model.borderColour == nil)
        #expect(model.fill == nil)
    }

    @Test func gradientStopsAndSmoothnessAreThePlansUntilChangedThenSaved() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let (defaults, name) = try Self.suite()
        defer { defaults.removePersistentDomain(forName: name) }
        let model = try await Self.opened(fixture.movie, defaults: defaults)
        #expect(model.topLocation == 0.2688)
        #expect(model.bottomLocation == 0.3944)
        #expect(model.smoothness == 1)
        #expect(model.fill == nil)
        model.topLocation = 0.5
        #expect(model.bottomLocation == 0.5)
        model.bottomLocation = 0.2
        #expect(model.topLocation == 0.2)
        model.bottomLocation = 1.4
        model.smoothness = -1
        #expect(
            model.fill
                == CaptionFill(
                    top: "#97D8F7", bottom: "#2FB0EE", gradient: true, topLocation: 0.2,
                    bottomLocation: 1, smoothness: 0))
        let saved = try await Self.opened(fixture.movie, defaults: defaults)
        #expect(saved.topLocation == 0.2)
        #expect(saved.bottomLocation == 1)
        #expect(saved.smoothness == 0)
        model.reset()
        #expect(model.fill == nil)
        #expect(model.topLocation == 0.2688)
        let reset = try await Self.opened(fixture.movie, defaults: defaults)
        #expect(reset.smoothness == 1)
        model.open(nil)
        #expect(model.topLocation == 0)
        #expect(model.bottomLocation == 1)
    }

    @Test func shadowIsOnWithBlackDefaultsAndSavedPerVideo() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let (defaults, name) = try Self.suite()
        defer { defaults.removePersistentDomain(forName: name) }
        let model = try await Self.opened(fixture.movie, defaults: defaults)
        let style = try #require(model.captions?.plan.style)
        #expect(model.showsShadow)
        #expect(model.shadow == nil)
        #expect(model.shadowColourValue == "#000000")
        #expect(model.shadowOffsetY == style.shadowOffsetY)
        #expect(model.shadowSigma == style.shadowSigma)
        #expect(model.shadowOpacity == style.shadowOpacity)
        #expect(model.overlaySettings.shadow == nil)
        model.shadowColour = "#FFFF00"
        model.shadowOffsetY = 4
        model.shadowSigma = 2
        model.shadowOpacity = 0.5
        #expect(
            model.shadow == CaptionShadow(colour: "#FFFF00", offsetY: 4, sigma: 2, opacity: 0.5))
        #expect(model.overlaySettings.shadow == model.shadow)
        let saved = try await Self.opened(fixture.movie, defaults: defaults)
        #expect(saved.showsShadow)
        #expect(saved.shadowColour == "#FFFF00")
        #expect(saved.shadowOffsetY == 4)
        #expect(saved.shadowSigma == 2)
        #expect(saved.shadowOpacity == 0.5)
        saved.showsShadow = false
        #expect(saved.shadow == CaptionShadow(opacity: 0))
        #expect(saved.overlaySettings.shadow == CaptionShadow(opacity: 0))
        let hidden = try await Self.opened(fixture.movie, defaults: defaults)
        #expect(!hidden.showsShadow)
        hidden.open(URL(fileURLWithPath: "/v/other.mp4"))
        #expect(hidden.showsShadow && hidden.shadow == nil)
        hidden.open(fixture.movie)
        #expect(!hidden.showsShadow)
        hidden.reset()
        #expect(hidden.showsShadow)
        #expect(hidden.shadow == nil)
        #expect(hidden.shadowColour == nil)
        hidden.open(nil)
        #expect(hidden.shadowOffsetY == CaptionsModel.defaultShadowOffsetY)
        #expect(hidden.shadowSigma == CaptionsModel.defaultShadowSigma)
        #expect(hidden.shadowOpacity == CaptionsModel.defaultShadowOpacity)
    }

    @Test func shadowValuesAreClampedAndStoredOnesMustBeInRange() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let (defaults, name) = try Self.suite()
        defer { defaults.removePersistentDomain(forName: name) }
        let model = try await Self.opened(fixture.movie, defaults: defaults)
        model.shadowOffsetY = -5
        model.shadowSigma = 100
        model.shadowOpacity = 2
        #expect(model.shadowOffsetY == 0)
        #expect(model.shadowSigma == CaptionsModel.shadowSigmaRange.upperBound)
        #expect(model.shadowOpacity == 1)
        model.shadowOffsetY = .nan
        #expect(model.shadowOffsetY == 0)
        let movie = URL(fileURLWithPath: "/v/a.mp4")
        defaults.set(
            [
                PlaybackResume.key(for: movie): [
                    "shadow": false, "shadowColour": "red", "shadowOffsetY": -1,
                    "shadowSigma": 100, "shadowOpacity": 2,
                ]
            ], forKey: CaptionsModel.looksKey)
        let stored = CaptionsModel(defaults: defaults, load: { _ in nil }, stamp: { _ in nil })
        stored.open(movie)
        #expect(!stored.showsShadow)
        #expect(stored.shadowColour == nil)
        #expect(stored.shadowOffsetYOverride == nil)
        #expect(stored.shadowSigmaOverride == nil)
        #expect(stored.shadowOpacityOverride == nil)
    }

    @Test func storedStopsMustBeOrderedFractions() throws {
        let (defaults, name) = try Self.suite()
        defer { defaults.removePersistentDomain(forName: name) }
        let movie = URL(fileURLWithPath: "/v/a.mp4")
        defaults.set(
            [
                PlaybackResume.key(for: movie): [
                    "topLocation": 0.8, "bottomLocation": 0.2, "smoothness": 2.0,
                ]
            ], forKey: CaptionsModel.looksKey)
        let model = CaptionsModel(defaults: defaults, load: { _ in nil }, stamp: { _ in nil })
        model.open(movie)
        #expect(model.topLocationOverride == nil)
        #expect(model.bottomLocationOverride == nil)
        #expect(model.smoothnessOverride == nil)
        #expect(model.fill == nil)
    }

    @Test func typedColourCodesAreReadInAnyCaseWithOrWithoutTheHash() throws {
        #expect(CaptionsModel.typedHex("c0c4e1") == "#C0C4E1")
        #expect(CaptionsModel.typedHex(" #c0C4e1 ") == "#C0C4E1")
        #expect(CaptionsModel.typedHex("#C0C4E") == nil)
        #expect(CaptionsModel.typedHex("white") == nil)
        let format = HexColourFormat()
        #expect(format.format("#C0C4E1") == "#C0C4E1")
        #expect(try format.parseStrategy.parse("c0c4e1") == "#C0C4E1")
        #expect(throws: CocoaError.self) { try format.parseStrategy.parse("#XYZ") }
    }

    @Test func styleOptionsShowAndTakeColourCodesAndGradientFractions() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let (defaults, name) = try Self.suite()
        defer { defaults.removePersistentDomain(forName: name) }
        let model = try await Self.opened(fixture.movie, defaults: defaults)
        let options = try CaptionStyleOptions(model: model).inspect()
        let top = try options.find(viewWithAccessibilityLabel: "字幕の上の色のカラーコード（#RRGGBB）")
            .textField()
        #expect(try top.input() == "#97D8F7")
        try top.setInput("c0c4e1")
        #expect(model.topColour == "#C0C4E1")
        try top.setInput("not a colour")
        #expect(model.topColour == "#C0C4E1")
        try options.find(viewWithAccessibilityLabel: "字幕の下の色のカラーコード（#RRGGBB）").textField()
            .setInput("#ffffff")
        #expect(model.bottomColour == "#FFFFFF")
        try options.find(viewWithAccessibilityLabel: "グラデーションの上の位置").slider().setValue(0.1)
        #expect(model.topLocation == 0.1)
        let percent = try options.find(viewWithAccessibilityLabel: "グラデーションの下の位置（パーセント）")
            .textField()
        try percent.setInput("60")
        #expect(model.bottomLocation == 0.6)
        #expect(try percent.input() == "60")
        try options.find(viewWithAccessibilityLabel: "グラデーションのなめらかさ").slider().setValue(0.25)
        #expect(model.smoothness == 0.25)
    }

    @Test func styleOptionsEditAndResetTheShadow() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = CaptionsModel()
        model.open(fixture.movie)
        await model.loading?.value
        let options = CaptionStyleOptions(model: model)
        let view = try options.inspect()
        try view.find(viewWithAccessibilityLabel: "字幕の影の色のカラーコード（#RRGGBB）")
            .textField().setInput("#00ff00")
        #expect(model.shadowColour == "#00FF00")
        // The sliders carry the same binding; the number fields set exact values.
        _ = try view.find(viewWithAccessibilityLabel: "字幕の影のずらし").slider()
        _ = try view.find(viewWithAccessibilityLabel: "字幕の影のぼかし").slider()
        _ = try view.find(viewWithAccessibilityLabel: "字幕の影の濃さ").slider()
        try view.find(viewWithAccessibilityLabel: "字幕の影のずらし（数値）").textField()
            .setInput("20")
        #expect(model.shadowOffsetY == 20)
        try view.find(viewWithAccessibilityLabel: "字幕の影のぼかし（数値）").textField()
            .setInput("3")
        #expect(model.shadowSigma == 3)
        try view.find(viewWithAccessibilityLabel: "字幕の影の濃さ（数値）").textField()
            .setInput("0.4")
        #expect(model.shadowOpacity == 0.4)
        let picker = options.colour(\.shadowColourValue, \.shadowColour)
        #expect(CaptionsModel.hex(NSColor(picker.wrappedValue)) == "#00FF00")
        picker.wrappedValue = Color(nsColor: NSColor(srgbRed: 1, green: 0, blue: 0, alpha: 1))
        #expect(model.shadowColour == "#FF0000")
        try view.find(
            ViewType.Toggle.self, where: { try $0.labelView().text().string() == "影" }
        ).tap()
        #expect(!model.showsShadow)
        #expect(model.shadow == CaptionShadow(opacity: 0))
        try view.find(button: "リセット").tap()
        #expect(model.showsShadow)
        #expect(model.shadowColour == nil)
        #expect(model.shadow == nil)
        #expect(model.shadowOffsetY == (model.captions?.plan.style.shadowOffsetY ?? 0))
    }

    @Test func positionEditsAreSavedBesideTheMovieAndFailuresReported() async throws {
        let fixture = try CaptionPlanFixture(siblings: ["caption-faces-v1.json": ".faces.json"])
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = CaptionsModel()
        model.place(.bottom)
        #expect(model.layout == .plan)
        model.open(fixture.movie)
        await model.loading?.value
        #expect(model.hasFaces)
        model.place(.bottom)
        model.nudge(x: 10)
        model.nudge(y: -10)
        model.setOffset(y: 25)
        #expect(model.layout == CaptionLayout(mode: .bottom, offsetX: 10, offsetY: 25))
        #expect(model.overlaySettings.plan == model.placed)
        let saved = try CaptionLayout.decode(
            Data(contentsOf: CaptionLayoutFile.url(for: fixture.movie)))
        #expect(saved == model.layout)
        model.setOffset(x: -5)
        #expect(model.layout.offsetX == -5)
        model.resetPosition()
        #expect(model.layout == .plan)
        let reopened = CaptionsModel()
        reopened.open(fixture.movie)
        await reopened.loading?.value
        #expect(reopened.layout == .plan)
        // A folder that cannot be written keeps the position and says why.
        try FileManager.default.setAttributes(
            [.posixPermissions: 0o500], ofItemAtPath: fixture.folder.path)
        defer {
            #expect(throws: Never.self) {
                try FileManager.default.setAttributes(
                    [.posixPermissions: 0o700], ofItemAtPath: fixture.folder.path)
            }
        }
        reopened.place(.center)
        #expect(reopened.layout == .plan)
        #expect(reopened.issue?.hasPrefix("字幕位置を保存できません") == true)
    }

    @Test func eachVideoKeepsItsOwnLookAndTheSharedOneIsDropped() throws {
        let (defaults, name) = try Self.suite()
        defer { defaults.removePersistentDomain(forName: name) }
        defaults.set("#ABB4FC", forKey: "TranscriptViewer.captionsTop")
        defaults.set(false, forKey: "TranscriptViewer.captionsGradient")
        let model = CaptionsModel(defaults: defaults, load: { _ in nil }, stamp: { _ in nil })
        #expect(defaults.object(forKey: "TranscriptViewer.captionsTop") == nil)
        #expect(defaults.object(forKey: "TranscriptViewer.captionsGradient") == nil)
        let first = URL(fileURLWithPath: "/v/a.mp4")
        let second = URL(fileURLWithPath: "/v/b.mp4")
        model.topColour = "#000000"
        #expect(defaults.dictionary(forKey: CaptionsModel.looksKey) == nil)
        model.open(first)
        #expect(model.topColour == nil)
        #expect(model.usesGradient)
        model.topColour = "#ABB4FC"
        model.usesGradient = false
        model.smoothness = 0.5
        model.open(second)
        #expect(model.topColour == nil)
        #expect(model.usesGradient)
        #expect(model.smoothness == 1)
        model.open(first)
        #expect(model.topColour == "#ABB4FC")
        #expect(!model.usesGradient)
        #expect(model.smoothness == 0.5)
        let stored =
            defaults.dictionary(forKey: CaptionsModel.looksKey)?[PlaybackResume.key(for: first)]
            as? [String: Any]
        #expect(stored?.count == 3)
        #expect(stored?["top"] as? String == "#ABB4FC")
        #expect(stored?["gradient"] as? Bool == false)
        #expect(stored?["smoothness"] as? Double == 0.5)
        model.bottomColour = "#6974E7"
        model.topLocation = 0.4
        #expect(CaptionsModel(defaults: defaults).looksCount == 1)
        model.reset()
        #expect(defaults.dictionary(forKey: CaptionsModel.looksKey)?.isEmpty == true)
    }

    @Test func storedColoursMustBeHexAndRoundTripThroughThePicker() throws {
        let (defaults, name) = try Self.suite()
        defer { defaults.removePersistentDomain(forName: name) }
        let movie = URL(fileURLWithPath: "/v/a.mp4")
        defaults.set(
            [PlaybackResume.key(for: movie): ["top": "red", "bottom": "#00FF00"]],
            forKey: CaptionsModel.looksKey)
        let model = CaptionsModel(defaults: defaults, load: { _ in nil }, stamp: { _ in nil })
        model.open(movie)
        #expect(model.topColour == nil)
        #expect(model.bottomColour == "#00FF00")
        #expect(CaptionsModel.colour("#97D8F7").flatMap(CaptionsModel.hex) == "#97D8F7")
        #expect(CaptionsModel.colour("#2FB0EE").flatMap(CaptionsModel.hex) == "#2FB0EE")
        #expect(CaptionsModel.colour("97D8F7") == nil)
        #expect(CaptionsModel.colour("#GGGGGG") == nil)
        #expect(CaptionsModel.hex(NSColor(srgbRed: 2, green: -1, blue: 0.5, alpha: 1)) == "#FF0080")
        #expect(
            CaptionsModel.hex(NSColor(patternImage: NSImage(size: NSSize(width: 1, height: 1))))
                == nil)
    }
}

@MainActor
struct CaptionOverlayViewTests {
    private static func loaded(_ fixture: CaptionPlanFixture) throws -> DeliveryCaptions {
        try #require(
            try DeliveryCaptions.load(
                movie: fixture.movie,
                fontRoots: [CaptionPlanFixture.font.deletingLastPathComponent()]))
    }

    /// What the captions model hands the player: the plan placed by `layout`.
    private static func settings(
        _ captions: DeliveryCaptions, layout: CaptionLayout = .plan, shows: Bool = true,
        underlay: Bool = true, fill: CaptionFill? = nil, shadow: CaptionShadow? = nil,
        revision: Int = 0
    ) throws -> CaptionOverlaySettings {
        CaptionOverlaySettings(
            captions: captions,
            plan: try CaptionPlacement.resolve(
                plan: captions.plan, layout: layout, faces: captions.faces),
            revision: revision, fill: fill, shadow: shadow, showsCaptions: shows,
            underlay: underlay ? try captions.nameplate.map(CaptionUnderlayImage.init) : nil)
    }

    @Test func layersFollowTheVisibleTitlesOnTheVideoAndNeverTakeClicks() throws {
        let fixture = try CaptionPlanFixture(try CaptionPlanFixture.realFont())
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let captions = try Self.loaded(fixture)
        let player = AVPlayer()
        let overlay = CaptionOverlayView(frame: NSRect(x: 0, y: 0, width: 960, height: 540))
        #expect(overlay.hitTest(NSPoint(x: 10, y: 10)) == nil)
        overlay.apply(
            try Self.settings(captions), player: player)
        // Frame 0: only the nameplate.
        #expect(overlay.placed.count == 1)
        overlay.draw(atSeconds: 60.0 / 30)
        #expect(overlay.placed.count == 2)
        let caption = try #require(overlay.placed.last)
        // A 1920×1080 canvas fills the 960×540 view.
        let video = CGRect(x: 0, y: 0, width: 960, height: 540)
        #expect(
            caption.layer.frame
                == CaptionGeometry.frame(
                    of: caption.rect, canvas: CGSize(width: 1920, height: 1080), in: video,
                    flipped: overlay.isFlipped))
        let image = try #require(overlay.images.last)
        overlay.draw(atSeconds: 61.0 / 30)
        #expect(overlay.images.last === image)
        // A wider view pillarboxes the canvas, centred.
        overlay.setFrameSize(NSSize(width: 1200, height: 540))
        #expect(caption.layer.frame.minX == 120 + caption.rect.minX / 2)
        overlay.draw(atSeconds: 200.0 / 30)
        #expect(overlay.placed.count == 1)
        overlay.apply(try Self.settings(captions, underlay: false), player: player)
        #expect(overlay.placed.isEmpty)
        overlay.apply(try Self.settings(captions, shows: false), player: player)
        #expect(overlay.placed.isEmpty)
        overlay.draw(atSeconds: 2)
        #expect(overlay.placed.isEmpty)
        overlay.stopObserving()
    }

    @Test func aLayerTakesItsNewBitmapsFrameAtOnce() throws {
        let fixture = try CaptionPlanFixture(try CaptionPlanFixture.realFont())
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let captions = try Self.loaded(fixture)
        let overlay = CaptionOverlayView(frame: NSRect(x: 0, y: 0, width: 960, height: 540))
        overlay.apply(try Self.settings(captions), player: AVPlayer())
        let image = try #require(overlay.images.first)
        let blank = try #require(
            CGContext(
                data: nil, width: 2, height: 2, bitsPerComponent: 8, bytesPerRow: 0,
                space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)?.makeImage())
        // Without a later `place()`: the old frame stretched the new bitmap for a moment.
        overlay.show([
            (image, CGRect(x: 0, y: 0, width: 1920, height: 1080)),
            (blank, CGRect(x: 200, y: 100, width: 400, height: 60)),
        ])
        #expect(
            overlay.placed.last?.layer.frame
                == CaptionGeometry.frame(
                    of: CGRect(x: 200, y: 100, width: 400, height: 60),
                    canvas: CGSize(width: 1920, height: 1080),
                    in: CGRect(x: 0, y: 0, width: 960, height: 540), flipped: overlay.isFlipped))
        overlay.stopObserving()
    }

    @Test func theSafeZoneIsDrawnOverTheCaptions() throws {
        let fixture = try CaptionPlanFixture(try CaptionPlanFixture.realFont())
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let captions = try Self.loaded(fixture)
        let overlay = CaptionOverlayView(frame: NSRect(x: 0, y: 0, width: 960, height: 540))
        var settings = try Self.settings(captions, underlay: false)
        let bands = try CaptionUnderlayImage(try #require(captions.nameplate))  // any canvas image
        settings.safeZone = bands
        overlay.apply(settings, player: AVPlayer())
        overlay.draw(atSeconds: 60.0 / 30)
        #expect(overlay.placed.count == 2)
        #expect(overlay.images.last === bands.image)
        #expect(overlay.placed.last?.rect == CGRect(x: 0, y: 0, width: 1920, height: 1080))
        overlay.stopObserving()
    }

    @Test(.timeLimit(.minutes(1)))
    func aPlayingMovieDrivesTheCaptionsFrameByFrame() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.movie)
        let captions = try Self.loaded(fixture)
        let item = AVPlayerItem(url: fixture.movie)
        let player = AVPlayer(playerItem: item)
        let overlay = CaptionOverlayView(frame: NSRect(x: 0, y: 0, width: 480, height: 270))
        overlay.apply(try Self.settings(captions), player: player)
        // Frame 60 shows the second title; the seek fires the frame observer.
        _ = await player.seek(
            to: CMTime(value: 2, timescale: 1), toleranceBefore: .zero, toleranceAfter: .zero)
        while item.presentationSize == .zero { await Task.yield() }
        for _ in 0..<100 where overlay.placed.isEmpty { await Task.yield() }
        #expect(overlay.placed.count == 1)
        #expect(overlay.placed.first?.rect.minX ?? 0 > 0)
        overlay.stopObserving()
    }

    @Test func aNewPlacementRebuildsTheCaptionsAndNoPlanDrawsNothing() throws {
        let fixture = try CaptionPlanFixture(try CaptionPlanFixture.realFont())
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let captions = try Self.loaded(fixture)
        let overlay = CaptionOverlayView(frame: NSRect(x: 0, y: 0, width: 1920, height: 1080))
        overlay.apply(try Self.settings(captions, underlay: false), player: AVPlayer())
        overlay.draw(atSeconds: 2)
        let planned = try #require(overlay.placed.first?.rect)
        let moved = CaptionLayout(mode: .plan, offsetX: 30, offsetY: 40)
        overlay.apply(
            try Self.settings(captions, layout: moved, underlay: false, revision: 1),
            player: AVPlayer())
        overlay.draw(atSeconds: 2)
        let shifted = try #require(overlay.placed.first?.rect)
        #expect(abs(shifted.minX - planned.minX - 30) < 1)
        // This title's block already sits at the top margin, so the vertical offset stays clamped
        // there and only x can move.
        #expect(abs(shifted.minY - planned.minY) < 1)
        // The model could not place the plan: nothing is drawn.
        var unplaced = try Self.settings(captions, revision: 2)
        unplaced.plan = nil
        overlay.apply(unplaced, player: AVPlayer())
        #expect(overlay.placed.isEmpty)
        overlay.stopObserving()
    }

    @Test func aShadowOnlyChangeRebuildsTheDrawnCaptions() throws {
        let fixture = try CaptionPlanFixture(try CaptionPlanFixture.realFont())
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let captions = try Self.loaded(fixture)
        let overlay = CaptionOverlayView(frame: NSRect(x: 0, y: 0, width: 1920, height: 1080))
        overlay.apply(try Self.settings(captions, underlay: false), player: AVPlayer())
        overlay.draw(atSeconds: 2)
        let plain = try #require(overlay.images.last)
        let shadow = CaptionShadow(colour: "#FFFF00", offsetY: 24, sigma: 0, opacity: 1)
        // No revision change: the shadow alone replaces the renderer.
        overlay.apply(
            try Self.settings(captions, underlay: false, shadow: shadow), player: AVPlayer())
        #expect(overlay.settings.shadow == shadow)
        overlay.draw(atSeconds: 2)
        #expect(overlay.images.last !== plain)
        overlay.stopObserving()
    }

    @Test func aTitleThatCannotBeDrawnIsReportedAndHidden() throws {
        let fixture = try CaptionPlanFixture([
            ("\"fontName\": \"NotoSansJP-Thin_Bold\"", "\"fontName\": \"NoSuchCaptionFont-Bold\"")
        ])
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let captions = try Self.loaded(fixture)
        var reported: [String] = []
        let overlay = CaptionOverlayView(frame: .zero)
        CaptionOverlayView(frame: .zero).report("ignored")
        overlay.report = { reported.append($0) }
        overlay.apply(
            try Self.settings(captions, underlay: false), player: AVPlayer())
        overlay.draw(atSeconds: 2)
        #expect(reported.count == 1)
        #expect(overlay.placed.isEmpty)
        overlay.draw(atSeconds: 2.1)
        #expect(reported.count == 1)
    }

    @Test func anUndrawableFillIsReportedAndShowsNothing() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let captions = try Self.loaded(fixture)
        var reported: [String] = []
        let overlay = CaptionOverlayView(frame: .zero)
        overlay.report = { reported.append($0) }
        overlay.apply(
            try Self.settings(
                captions, fill: CaptionFill(top: "red", bottom: "#000000", gradient: true)),
            player: AVPlayer())
        #expect(reported.count == 1)
        #expect(overlay.placed.isEmpty)
        let archiver = NSKeyedArchiver(requiringSecureCoding: false)
        archiver.finishEncoding()
        #expect(
            CaptionOverlayView(coder: try NSKeyedUnarchiver(forReadingFrom: archiver.encodedData))
                == nil)
    }

    @Test func thePlayerSurfaceHostsTheOverlayAboveTheVideoAndBelowTheControls() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let captions = try Self.loaded(fixture)
        let player = AVPlayer()
        let host = NSHostingView(
            rootView: PlayerSurface(
                player: player,
                captions: try Self.settings(captions)))
        host.setFrameSize(NSSize(width: 320, height: 180))
        host.layoutSubtreeIfNeeded()
        let native = try #require(find(AVPlayerView.self, in: host))
        let content = try #require(native.contentOverlayView)
        let overlay = try #require(content.subviews.first as? CaptionOverlayView)
        #expect(overlay.frame == content.bounds)
        #expect(overlay.settings.captions === captions)
        host.rootView = PlayerSurface(player: player)
        host.layoutSubtreeIfNeeded()
        #expect(overlay.settings.captions == nil)
        host.rootView = PlayerSurface(
            player: player,
            captions: try Self.settings(captions))
        host.layoutSubtreeIfNeeded()
        let coordinator = PlayerSurface.Coordinator()
        PlayerSurface.dismantleNSView(NSStackView(), coordinator: coordinator)
    }

    private func find<View: NSView>(_ type: View.Type, in root: NSView) -> View? {
        if let view = root as? View { return view }
        return root.subviews.lazy.compactMap { find(type, in: $0) }.first
    }
}

@MainActor
struct CaptionControlsTests {
    @Test func controlsAppearOnlyWithAPlanAndBindItsSettings() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        // No file watch: its reload would cancel the awaited load under a busy full run.
        let model = CaptionsModel(checkEvery: .seconds(3600))
        #expect(throws: (any Error).self) {
            try CaptionControls(model: model).inspect().find(ViewType.Toggle.self)
        }
        model.open(fixture.movie)
        await model.loading?.value
        let controls = CaptionControls(model: model)
        let toggle = try controls.inspect().find(ViewType.Toggle.self)
        #expect(try toggle.accessibilityLabel().string() == "字幕表示")
        try toggle.tap()
        #expect(!model.isShown)
        // セーフゾーン表示 sits in the same row once the plan has margins, on by default.
        #expect(throws: (any Error).self) {
            try controls.inspect().find(viewWithAccessibilityLabel: "セーフゾーン表示")
        }
        model.setSafeZone(CaptionsModel.defaultSafeZone)
        await model.loading?.value
        #expect(model.showsSafeZone)
        try controls.inspect().find(viewWithAccessibilityLabel: "セーフゾーン表示").toggle().tap()
        #expect(!model.showsSafeZone)
        try controls.inspect().find(button: "字幕の見た目").tap()
        try controls.inspect().find(button: "字幕を読み込み直す").tap()
        await model.loading?.value
        #expect(model.captions != nil)
        // The fixture's placeholder font digest leaves an icon problem to show.
        #expect(throws: Never.self) {
            try controls.inspect().find(ViewType.Image.self) {
                try $0.accessibilityLabel().string().hasPrefix("字幕の問題")
            }
        }
    }

    @Test func positionControlsMoveNudgeTypeAndResetTheCaptions() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = CaptionsModel()
        model.open(fixture.movie)
        await model.loading?.value
        let options = CaptionStyleOptions(model: model)
        let view = try options.inspect()
        #expect(throws: Never.self) {
            try view.find(text: "顔の位置データ（faces.json）がないため「顔の上」は使えません")
        }
        try view.find(ViewType.Picker.self).select(value: CaptionLayout.Mode.top)
        #expect(model.layout.mode == .top)
        for label in ["字幕を右へ10px", "字幕を下へ10px", "字幕を下へ10px", "字幕を左へ10px", "字幕を上へ10px"] {
            try view.find(viewWithAccessibilityLabel: label).button().tap()
        }
        #expect(model.layout.offsetX == 0)
        #expect(model.layout.offsetY == 10)
        options.offsetX.wrappedValue = 30
        options.offsetY.wrappedValue = -20
        #expect(options.offsetX.wrappedValue == 30)
        #expect(options.offsetY.wrappedValue == -20)
        try view.find(button: "位置をリセット").tap()
        #expect(model.layout == .plan)
        #expect(options.offsetX.wrappedValue == 0)
        #expect(CaptionStyleOptions.modes.map(\.id) == ["今の位置", "顔の上", "下部", "上部", "中央"])
        #expect(CaptionStyleOptions.nudges.map(\.id).count == 4)
    }

    @Test func styleOptionsEditAndResetTheLook() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = CaptionsModel()
        model.open(fixture.movie)
        await model.loading?.value
        #expect(throws: Never.self) {
            try CaptionControls(model: model).styleOptions().inspect().find(
                CaptionStyleOptions.self)
        }
        let options = CaptionStyleOptions(model: model)
        let view = try options.inspect()
        try view.find(
            ViewType.Toggle.self, where: { try $0.labelView().text().string() == "グラデーション" }
        )
        .tap()
        #expect(!model.usesGradient)
        let top = options.colour(\.top, \.topColour)
        #expect(CaptionsModel.hex(NSColor(top.wrappedValue)) == "#97D8F7")
        top.wrappedValue = Color(nsColor: NSColor(srgbRed: 1, green: 0, blue: 0, alpha: 1))
        #expect(model.topColour == "#FF0000")
        top.wrappedValue = Color(
            nsColor: NSColor(patternImage: NSImage(size: NSSize(width: 1, height: 1))))
        #expect(model.topColour == "#FF0000")
        model.bottomColour = "invalid"
        #expect(
            CaptionsModel.hex(NSColor(options.colour(\.bottom, \.bottomColour).wrappedValue))
                == "#FFFFFF")
        try view.find(button: "リセット").tap()
        #expect(model.topColour == nil)
        #expect(model.usesGradient)
        #expect(try view.find(ViewType.ColorPicker.self).accessibilityLabel().string() == "字幕の上の色")
    }
}

@MainActor
struct CaptionsSessionTests {
    @Test func selectionOpensThePlanAndALostVolumeOrOriginalClearsIt() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let session = PlaybackSession(isMountPoint: { _ in true })
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let video = VideoTranscript(
            title: "t", movieURL: fixture.movie, transcriptURL: fixture.plan, cues: [])
        let original = VideoTranscript(
            title: "o", movieURL: fixture.folder.appending(path: "o.mp4"),
            transcriptURL: fixture.plan, cues: [], isOriginalOnly: true)
        session.videos = [video, original]
        session.selectedVideoID = video.id
        session.openSelection()
        #expect(session.captions.movie == fixture.movie)
        session.volumeUnmounted(fixture.folder)
        #expect(session.captions.movie == nil)
        session.openSelection()
        #expect(session.captions.movie == nil)
        session.volumeMounted(fixture.folder)
        session.selectedVideoID = original.id
        session.openSelection()
        #expect(session.captions.movie == nil)
    }
}
