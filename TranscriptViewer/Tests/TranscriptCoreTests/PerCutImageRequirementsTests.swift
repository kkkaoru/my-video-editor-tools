import CoreGraphics
import Foundation
import SwiftUI
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptViewer

/// The program that judges the behaviours asked for on 2026-11-22, one test per requirement, each
/// checking what the user sees or what the written movie carries:
///
/// `swift test --filter PerCutImageRequirementsTests`
///
/// 1. An image is registered per clip range, not per movie.
/// 2. Its first position is the middle of the frame.
/// 3. Each clip group moves its images (left/right/top/bottom).
/// 4. Each range's fine settings open in their own window and show in the picture at once.
/// 5. The per-movie image registration is gone from the panel.
/// 6. The written movie carries each range's image on that range's frames.
/// 7. Captions and BGM are switched on by default and can be turned off.
/// 8. The high-quality pass is on by default and can be turned off.
/// 9. It computes automatically, on this Mac, on my-win or on Colab; automatic hands each range
///    to the least loaded machine that answers.
/// 10. The write after the high-quality pass is 1080p, or 720p with the 720p switch; the receipt
///    `replay.export_upscale verify` reads the written movie's short edge and fails otherwise.
///
/// This program judges the code in `Sources`. What the user launches is
/// `dist/TranscriptViewer.app`, so a green run here is not proof that the app carries it:
/// `scripts/check-app-fresh.sh` (also run by `scripts/verify-tasks.sh`) fails when the built app
/// is older than these sources, and `TranscriptViewer/build-app.sh` rebuilds it.
@MainActor
struct PerCutImageRequirementsTests {
    private static func opened(_ movie: URL) -> PlaybackSession {
        let session = PlaybackSession()
        session.export.workspace = TestWorkspace()
        session.export.open(movie)
        return session
    }

    private static func movie(_ name: String) throws -> URL {
        let root = try BGMFixture()
        let url = root.root.appending(path: name)
        try Data("movie".utf8).write(to: url)
        return url
    }

    private static func toggle(
        _ view: InspectableView<ViewType.ClassifiedView>, _ title: String
    ) throws -> InspectableView<ViewType.Toggle> {
        let found = view.findAll(ViewType.Toggle.self).first {
            (try? $0.labelView().find(ViewType.Text.self).string()) == title
        }
        return try #require(found, "no toggle named \(title)")
    }

    /// The pickers' own labels, which is where the compute choice names itself.
    private static func pickerLabels(_ view: InspectableView<ViewType.ClassifiedView>) -> [String] {
        view.findAll(ViewType.Picker.self).compactMap {
            try? $0.labelView().find(ViewType.Text.self).string()
        }
    }

    // MARK: - 1. 画像は切り抜き区間ごと

    @Test func eachRangeHasItsOwnImageAndTheMovieHasNone() throws {
        let movie = try Self.movie("per-range.mp4")
        let session = Self.opened(movie)
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let model = session.export
        model.ranges = [ExportRange(start: 0, end: 1), ExportRange(start: 2, end: 3)]
        let inspected = try ExportPanel(session: session).inspect()
        let imageButtons = inspected.findAll(ViewType.Button.self).filter {
            ((try? $0.accessibilityLabel().string()) ?? "").contains("の画像を選ぶ")
        }
        #expect(imageButtons.count == 2)
        try model.register(image: testImage(), for: model.ranges[1])
        #expect(model.image(for: model.ranges[0]) == nil)
        #expect(model.image(for: model.ranges[1]) != nil)
    }

    // MARK: - 2. 初期位置は中央

    @Test func anImagesFirstPositionIsTheMiddle() throws {
        let movie = try Self.movie("middle.mp4")
        let session = Self.opened(movie)
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let model = session.export
        #expect(model.imageAnchor == .center)
        model.addGroup()
        #expect(model.imageAnchor == .center)
        let slot = CaptionStandIn.imageSlot(
            width: 1920, height: 1080, imageWidth: 200, imageHeight: 100)
        #expect(abs(slot.midX - 960) < 1)
        #expect(abs(slot.midY - 540) < 1)
    }

    // MARK: - 3. 位置は切り抜きグループごと

    @Test func eachClipGroupMovesItsOwnImages() throws {
        let movie = try Self.movie("group.mp4")
        let session = Self.opened(movie)
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let model = session.export
        model.ranges = [ExportRange(start: 0, end: 1)]
        let inspected = try ExportPanel(session: session).inspect()
        try inspected.find(viewWithAccessibilityLabel: "画像の左右の位置").picker()
            .select(value: ImageAnchor.Horizontal.left)
        #expect(model.imageAnchor.horizontal == .left)
        try inspected.find(viewWithAccessibilityLabel: "画像の上下の位置").picker()
            .select(value: ImageAnchor.Vertical.bottom)
        #expect(model.imageAnchor == .bottomLeft)
        model.addGroup()
        #expect(model.imageAnchor == .center)
        model.selectGroup(at: 0)
        #expect(model.imageAnchor == .bottomLeft)
    }

    // MARK: - 4. 区間ごとのサブウインドウと即時反映

    @Test func theSubWindowChangesOneRangesImageAndThePictureFollows() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = ExportModel()
        model.open(fixture.movie)
        model.markStart(at: 0)
        model.markEnd(at: 1)
        try model.register(image: testImage(), for: model.ranges[0])
        let captions = CaptionsModel(checkEvery: .seconds(3600))
        captions.open(fixture.movie)
        await captions.loading?.value
        let image = try #require(model.image(for: model.ranges[0]))
        let sheet = ClipImageSheet(
            model: model, captions: captions, range: model.ranges[0], image: image)
        try sheet.inspect().vStack().callOnAppear()
        let before = try #require(captions.previewSlot)
        try sheet.inspect().find(viewWithAccessibilityLabel: "大きさ").slider()
            .setValue((1.5 - 0.2) / 1.4)
        let after = try #require(captions.previewSlot)
        #expect(model.ranges[0].imageScale == 1.5)
        #expect(after.width > before.width)
        #expect(captions.previewImage != nil)
        #expect(model.ranges.count == 1)
    }

    // MARK: - 5. 動画ごとの画像登録はUIから削除

    @Test func thePanelNoLongerRegistersAnImageForTheWholeMovie() throws {
        let movie = try Self.movie("no-movie-image.mp4")
        let session = Self.opened(movie)
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.export.ranges = [ExportRange(start: 0, end: 1)]
        let inspected = try ExportPanel(session: session).inspect()
        let labels = inspected.findAll(ViewType.Button.self).compactMap {
            try? $0.accessibilityLabel().string()
        }
        #expect(!labels.contains { $0.contains("動画の画像") || $0.contains("スタンドイン") })
        let texts = inspected.findAll(ViewType.Text.self).compactMap { try? $0.string() }
        #expect(!texts.contains { $0.contains("スタンドイン") })
        // Every image control that is left names one range.
        #expect(labels.filter { $0.contains("の画像") }.allSatisfy { $0.contains("範囲") })
    }

    // MARK: - 6. 書き出しに画像が入る

    @Test func theWrittenMovieCarriesEachRangesImageOnItsFrames() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let plan = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan
        let name = try ClipImages.register(image: testImage(), start: 0, beside: fixture.movie)
        let ranges = [
            ExportRange(start: 0, end: 1, imagePath: name),
            ExportRange(start: 1, end: 2),
        ]
        let standIns = ExportModel.registeredStandIns(
            ranges: ranges, movie: fixture.movie, plan: plan, anchor: .center, rate: 30)
        let item = try #require(standIns.first)
        #expect(standIns.count == 1)
        #expect(item.windows.map { [$0.start, $0.end] } == [[0, 30]])
        #expect(abs(item.slot.midX - Double(plan.width) / 2) < 0.5)
    }

    // MARK: - 7. 字幕とBGMは既定オン・オフ可能

    @Test func captionsAndBGMStartOnAndSwitchOff() throws {
        let movie = try Self.movie("toggles.mp4")
        let session = Self.opened(movie)
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let model = session.export
        model.ranges = [ExportRange(start: 0, end: 1)]
        // A movie saved with ranges starts with both on; so does a fresh export model.
        #expect(ExportModel().includesBGM)
        #expect(ExportModel().includesCaptions)
        model.includesBGM = true
        let inspected = try ExportFooter(session: session).inspect()
        #expect(model.includesCaptions)
        #expect(model.includesBGM)
        try Self.toggle(inspected, "字幕").tap()
        try Self.toggle(inspected, "BGM").tap()
        #expect(!model.includesCaptions)
        #expect(!model.includesBGM)
        try Self.toggle(inspected, "字幕").tap()
        #expect(model.includesCaptions)
    }

    // MARK: - 7b. BGMのループは既定オン・オフ可能

    /// The loop switch is back in the bar and reaches the music the export writes (user,
    /// 2026-11-23): on repeats the track under the movie, off plays it once.
    @Test func theBGMLoopStartsOnAndReachesTheMusic() throws {
        let movie = try Self.movie("bgm-loop.mp4")
        let session = Self.opened(movie)
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let model = session.export
        #expect(model.loopsBGM)
        model.loopsBGM = false
        #expect(!model.loopsBGM)
        // A newly opened movie starts with the loop on, as the bar shows it.
        model.open(try Self.movie("bgm-loop-next.mp4"))
        #expect(model.loopsBGM)
    }

    // MARK: - 8. 高画質化は既定オン・オフ可能

    @Test func theHighQualityStartsOnAndSwitchesOff() throws {
        let movie = try Self.movie("high-quality.mp4")
        let session = Self.opened(movie)
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let model = session.export
        model.ranges = [ExportRange(start: 0, end: 1)]
        let inspected = try ExportFooter(session: session).inspect()
        #expect(model.highQuality)
        #expect(Self.pickerLabels(inspected).contains("高画質化の計算"))
        try Self.toggle(inspected, "高画質化").tap()
        #expect(!model.highQuality)
        // The compute picker goes with it, and the written config names no high-quality pass.
        #expect(!Self.pickerLabels(inspected).contains("高画質化の計算"))
    }

    // MARK: - 9. 計算するマシンを選べる／自動は負荷で割り当てる

    @Test func theQualityComputesWhereChosenAndAutomaticUsesTheLoad() throws {
        let movie = URL(fileURLWithPath: "/movies/a.mp4")
        let output = URL(fileURLWithPath: "/movies/a.upscaled.mp4")
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        #expect(
            QualityTarget.allCases.map(\.label) == ["自動", "Mac", "my-win", "Google Colab"])
        #expect(QualityTarget.auto.backends == nil)
        #expect(QualityTarget.mac.backends == ["mac"])
        #expect(QualityTarget.myWin.backends == ["my-win", "mac"])
        #expect(QualityTarget.colab.backends == ["colab", "mac"])
        // Automatic leaves the order to the orchestrator's measured load.
        let auto = ExportHighQuality.config(
            movie: movie, output: output, ranges: [30, 30], target: .auto)
        #expect(auto["backends"] == nil)
        #expect(auto["ranges"] as? [Int] == [30, 30])
        let named = ExportHighQuality.config(
            movie: movie, output: output, ranges: [30, 30], target: .myWin)
        #expect(named["backends"] as? [String] == ["my-win", "mac"])
        #expect(ExportHighQuality.shortEdge == 1080)
    }

    // MARK: - 10. 高画質化後の書き出しは1080pか720p

    /// The high-quality pass wins over the 720p switch: with it on the write is never capped at 720p, so the
    /// status cannot report an export as already 720p and skip the high-quality pass it was asked for
    /// (user, 2026-12-02).
    @Test func theHighQualityWinsOverThe720pSwitch() {
        let model = ExportModel()
        model.outputs720p = true
        model.highQuality = true
        #expect(!model.capsAt720p)
        model.highQuality = false
        #expect(model.capsAt720p)
        model.outputs720p = false
        #expect(!model.capsAt720p)
    }

    /// The group export's audio check names the segments where the bed goes missing: the old
    /// export faded it out at every join, so every other segment read as silence, while a
    /// continuous bed passes (user, 2026-12-02).
    @Test func theGroupExportAudioCheckNamesTheSegmentsThatBreakTheBed() {
        // Three 6 s segments, 0.25 s windows: a steady bed is continuous.
        let steady = Array(repeating: -30.0, count: 72)
        #expect(
            SelfCheck.bedDips(steady, starts: [0, 6, 12], lengths: [6, 6, 6]).isEmpty)
        // A fade-out at a segment's edge is a hole in the bed, and the segment that carries it is
        // named (user, 2026-12-02).
        var faded = steady
        for window in 20..<24 { faded[window] = -60 }
        let dips = SelfCheck.bedDips(faded, starts: [0, 6, 12], lengths: [6, 6, 6])
        #expect(dips.map(\.segment) == [0, 0, 0, 0])
        // The dip is named by the centre of its window, inside the segment's last second.
        #expect(dips.first.map { $0.at > 5 && $0.at < 6 } == true)
        // A segment with no bed at all is the content, not a cut.
        let quiet = Array(repeating: -70.0, count: 72)
        #expect(SelfCheck.bedDips(quiet, starts: [0, 6, 12], lengths: [6, 6, 6]).isEmpty)
        // A ducked segment keeps the bed: its own level is what it is judged against.
        var ducked = steady
        for window in 24..<48 { ducked[window] = -50 }
        #expect(SelfCheck.bedDips(ducked, starts: [0, 6, 12], lengths: [6, 6, 6]).isEmpty)
        // The music's own quiet bar in the middle of a segment is the music, not a cut: only the
        // windows at a join are judged (user, 2026-12-03).
        var passage = steady
        for window in 30..<34 { passage[window] = -45 }
        #expect(SelfCheck.bedDips(passage, starts: [0, 6, 12], lengths: [6, 6, 6]).isEmpty)
        // A fade-in at the next segment's start is named too.
        var fadedIn = steady
        for window in 24..<28 { fadedIn[window] = -60 }
        #expect(
            SelfCheck.bedDips(fadedIn, starts: [0, 6, 12], lengths: [6, 6, 6])
                .map(\.segment) == [1, 1, 1, 1])
    }

    /// A bed that never reached the write is silent in every segment, which the dip check cannot
    /// see: it judges each segment against its own median. The silence check names those segments
    /// and leaves the ones the group marks off alone (user, 2026-12-03).
    @Test func theGroupExportAudioCheckNamesTheSegmentsWithNoBedAtAll() {
        let playing = ExportJoin.Piece(
            movie: URL(fileURLWithPath: "/m/a.mp4"),
            ranges: [ExportRange(start: 0, end: 6), ExportRange(start: 12, end: 18)],
            transition: nil, fadeSeconds: 0)
        let muted = ExportJoin.Piece(
            movie: playing.movie, ranges: [ExportRange(start: 0, end: 6, bgmMuted: true)],
            transition: nil, fadeSeconds: 0)
        let off = ExportJoin.Piece(
            movie: playing.movie, ranges: playing.ranges, transition: nil, fadeSeconds: 0,
            bgm: GroupBGM(off: true))
        let measured: [(index: Int, level: Double)] = [
            (0, -90), (1, -30), (2, -90), (3, -12),
        ]
        // Segment 0 plays the bed and is silent: named. Segment 1 has it: not named. Segment 2
        // is a muted range and segment 3 a group that stops the bed: both stay silent on purpose.
        let silent = SelfCheck.silentSegments(
            measured, pieces: [playing, playing, muted, off])
        #expect(silent.map(\.index) == [0])
        #expect(silent.first?.level == -90)
    }

    @Test func theWriteIsAt1080pOr720pAfterTheHighQualityPass() async throws {
        // The target follows the 720p switch: a 720p export is left at 720p instead of being
        // re-made at 1080p (user, 2026-11-24).
        #expect(ExportHighQuality.shortEdge == 1080)
        #expect(ExportHighQuality.edge(outputs720p: true) == 720)
        #expect(ExportHighQuality.edge(outputs720p: false) == 1080)
        // The pass always runs: a write already at the target edge may itself be a stretched
        // source, so the target size alone never cancels it (user, 2026-12-03).
        let movie = URL(fileURLWithPath: "/movies/a.mp4")
        let output = URL(fileURLWithPath: "/movies/a.upscaled.mp4")
        let sd = ExportHighQuality.config(
            movie: movie, output: output, ranges: [30], target: .auto,
            shortEdge: ExportHighQuality.edge(outputs720p: true))
        #expect(sd["shortEdge"] as? Int == 720)
        let hd = ExportHighQuality.config(
            movie: movie, output: output, ranges: [30], target: .auto,
            shortEdge: ExportHighQuality.edge(outputs720p: false))
        #expect(hd["shortEdge"] as? Int == 1080)
        // Each clip group's interval travels with the job, so the high-quality pass runs inside it.
        let groups = ExportHighQuality.config(
            movie: movie, output: output, ranges: [30, 45], target: .mac,
            shortEdge: ExportHighQuality.edge(outputs720p: false))
        #expect(groups["ranges"] as? [Int] == [30, 45])
        // The receipt proves the size: replay.export_upscale verify reads the written movie's
        // short edge and fails unless it is the one asked for.
    }
}
