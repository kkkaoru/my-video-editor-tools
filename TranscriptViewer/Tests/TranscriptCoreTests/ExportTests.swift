import AVFoundation
import AppKit
import CaptionRender
import SwiftUI
import Synchronization
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptViewer

@MainActor
final class TestSavePanel: NSSavePanel {
    var chosenURL: URL?
    var response = NSApplication.ModalResponse.cancel
    override var url: URL? { chosenURL }
    override func runModal() -> NSApplication.ModalResponse { response }
}

/// Records what would be shown in Finder instead of showing it.
final class TestWorkspace: NSWorkspace {
    private let shown = Mutex<[URL]>([])
    var revealed: [URL] { shown.withLock { $0 } }
    override func activateFileViewerSelecting(_ fileURLs: [URL]) {
        shown.withLock { $0 += fileURLs }
    }
}

/// Collects what a fake exporter was asked to write.
actor ExportRecorder {
    private(set) var jobs: [ExportJob] = []
    func record(_ job: ExportJob) { jobs.append(job) }
}

@MainActor
struct ExportModelTests {
    static let roomy: @Sendable (URL) throws -> VolumeSpace = { _ in
        VolumeSpace(available: 1 << 40, total: 2 << 40, isStartup: true)
    }

    /// A model of `fixture`'s movie with its plan shown, and a recording fake exporter.
    private static func model(
        _ fixture: CaptionPlanFixture, recorder: ExportRecorder,
        space: @escaping @Sendable (URL) throws -> VolumeSpace = roomy,
        exporter: ExportModel.Exporter? = nil, workspace: TestWorkspace = TestWorkspace()
    ) async throws -> (ExportModel, CaptionsModel) {
        let captions = CaptionsModel()
        captions.open(fixture.movie)
        await captions.loading?.value
        let model = ExportModel(
            exporter: exporter ?? { job, progress in
                await recorder.record(job)
                progress(1, 2)
                progress(2, 2)
            }, space: space)
        model.workspace = workspace
        model.open(fixture.movie)
        return (model, captions)
    }

    @Test func rangesAreMarkedTakenFromClipsReorderedAndRemoved() {
        let model = ExportModel()
        model.open(URL(fileURLWithPath: "/v/a.mp4"))
        model.markEnd(at: 3)
        #expect(model.ranges.isEmpty)
        model.markStart(at: 10)
        model.markEnd(at: 10)
        #expect(model.ranges.isEmpty)
        model.markEnd(at: 4)
        #expect(model.ranges.map(\.start) == [4])
        #expect(model.ranges.map(\.end) == [10])
        #expect(model.pendingStart == nil)
        model.markStart(at: -1)
        #expect(model.pendingStart == 0)
        model.add(
            ClipPoint(
                id: "c", kind: "5-10", duration: 3,
                ranges: [ClipRange(start: 20, end: 21), ClipRange(start: 30, end: 32)],
                title: "t", summary: ""))
        #expect(model.ranges.map(\.start) == [4, 20, 30])
        model.move(from: [2], to: 0)
        #expect(model.ranges.map(\.start) == [30, 4, 20])
        #expect(model.duration == 9)
        let preview = model.preview(Array(model.ranges.prefix(2)))
        #expect(preview.ranges == [ClipRange(start: 30, end: 32), ClipRange(start: 4, end: 10)])
        #expect(preview.duration == 8)
        model.remove(model.ranges[1])
        #expect(model.ranges.map(\.start) == [30, 20])
        model.ranges[0].startMilliseconds = 30_500
        model.ranges[0].endMilliseconds = 31_250
        #expect(model.ranges[0].start == 30.5)
        #expect(model.ranges[0].endMilliseconds == 31_250)
        #expect(model.ranges[0].startMilliseconds == 30_500)
        model.open(URL(fileURLWithPath: "/v/a.mp4"))
        #expect(model.ranges.count == 2)
        model.open(URL(fileURLWithPath: "/v/b.mp4"))
        #expect(model.ranges.isEmpty)
    }

    @Test func exportNeedsRangesValidRangesShownCaptionsAndConsentForBurnedOnes() async throws {
        let burned = try CaptionPlanFixture([("\"burned\": false", "\"burned\": true")])
        defer { #expect(throws: Never.self) { try burned.remove() } }
        let (model, captions) = try await Self.model(burned, recorder: ExportRecorder())
        #expect(ExportModel().problem(captions: captions) == "動画が開かれていません")
        #expect(model.problem(captions: captions) == "書き出す範囲がありません")
        model.ranges = [ExportRange(start: 2, end: 1)]
        #expect(model.problem(captions: captions) == "開始が終了より前でない範囲があります")
        model.ranges = [ExportRange(start: 1, end: 2)]
        // Burned captions are off by default: the movie exports as it is.
        #expect(model.problem(captions: captions) == nil)
        captions.isShown = true
        #expect(model.problem(captions: captions)?.contains("二重焼き込みを許可") == true)
        model.allowsBurned = true
        #expect(model.problem(captions: captions) == nil)
    }

    @Test(.timeLimit(.minutes(1)))
    func anExportWritesTheShownCaptionsInOrderReportsProgressAndShowsTheResult() async throws {
        let fixture = try CaptionPlanFixture(try CaptionPlanFixture.realFont())
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.movie)
        let recorder = ExportRecorder()
        let workspace = TestWorkspace()
        let (model, captions) = try await Self.model(
            fixture, recorder: recorder, workspace: workspace)
        captions.usesGradient = false
        captions.shadowColour = "#FFFF00"
        captions.shadowOpacity = 0.5
        model.ranges = [ExportRange(start: 2, end: 3), ExportRange(start: 0, end: 1)]
        let output = fixture.folder.appending(path: "out.mp4")
        model.export(to: output, captions: captions)
        #expect(model.isExporting)
        #expect(model.problem(captions: captions) == "書き出し中です")
        model.open(URL(fileURLWithPath: "/v/other.mp4"))
        #expect(model.status == "書き出し中…")
        await model.task?.value
        #expect(!model.isExporting)
        #expect(model.status == "書き出しました: out.mp4")
        #expect(model.finished == output)
        #expect(workspace.revealed == [output])
        model.revealFinished()
        #expect(workspace.revealed.count == 2)
        let job = try #require(await recorder.jobs.first)
        #expect(job.ranges == [.init(start: 2, end: 3), .init(start: 0, end: 1)])
        #expect(job.plan == captions.placed)
        #expect(job.fill == CaptionFill(top: "#97D8F7", bottom: "#2FB0EE", gradient: false))
        #expect(job.shadow == CaptionShadow(colour: "#FFFF00", opacity: 0.5))
        #expect(job.nameplate != nil)
        #expect(job.speakerFills.isEmpty)
        #expect(!job.allowBurned)
        model.open(URL(fileURLWithPath: "/v/third.mp4"))
        #expect(model.status == nil)
        #expect(model.finished == nil)
        let idle = ExportModel()
        idle.workspace = workspace
        idle.revealFinished()
        #expect(workspace.revealed.count == 2)
    }

    @Test(.timeLimit(.minutes(1)))
    func exportsFailWithoutSpaceOrOnErrorsAndCanBeCancelled() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.movie)
        let full: @Sendable (URL) throws -> VolumeSpace = { _ in
            VolumeSpace(available: 31 << 30, total: 100 << 30, isStartup: true)
        }
        let (tight, captions) = try await Self.model(
            fixture, recorder: ExportRecorder(), space: full)
        tight.ranges = [ExportRange(start: 0, end: 4)]
        tight.export(to: fixture.folder.appending(path: "out-tight.mp4"), captions: captions)
        await tight.task?.value
        // 31 GiB free still keeps the 30 GiB floor after this short export.
        #expect(tight.status == "書き出しました: out-tight.mp4")
        let crowded: @Sendable (URL) throws -> VolumeSpace = { _ in
            VolumeSpace(available: 30 << 30, total: 100 << 30, isStartup: true)
        }
        let (refused, _) = try await Self.model(fixture, recorder: ExportRecorder(), space: crowded)
        refused.ranges = [ExportRange(start: 0, end: 4)]
        refused.export(to: fixture.folder.appending(path: "out-refused.mp4"), captions: captions)
        await refused.task?.value
        #expect(refused.status?.hasPrefix("書き出せません: 保存先の空き容量が足りません") == true)
        let external: @Sendable (URL) throws -> VolumeSpace = { _ in
            VolumeSpace(available: 1 << 30, total: 2 << 40, isStartup: false)
        }
        let (failing, _) = try await Self.model(
            fixture, recorder: ExportRecorder(), space: external,
            exporter: { _, _ in throw CaptionRenderError.invalid("broken") })
        failing.ranges = [ExportRange(start: 0, end: 1)]
        failing.export(to: fixture.folder.appending(path: "out-failing.mp4"), captions: captions)
        await failing.task?.value
        #expect(failing.status == "書き出せません: Invalid request: broken")
        let (cancelled, _) = try await Self.model(
            fixture, recorder: ExportRecorder(),
            exporter: { _, _ in try await Task.sleep(for: .seconds(30)) })
        cancelled.ranges = [ExportRange(start: 0, end: 1)]
        cancelled.export(
            to: fixture.folder.appending(path: "out-cancelled.mp4"), captions: captions)
        cancelled.cancel()
        await cancelled.task?.value
        #expect(cancelled.status == "書き出しをキャンセルしました")
        #expect(!cancelled.isExporting)
        let (unreadable, _) = try await Self.model(fixture, recorder: ExportRecorder())
        unreadable.ranges = [ExportRange(start: 0, end: 1)]
        try FileManager.default.removeItem(at: fixture.movie)
        try Data().write(to: fixture.movie)
        unreadable.export(
            to: fixture.folder.appending(path: "out-unreadable.mp4"), captions: captions)
        await unreadable.task?.value
        #expect(unreadable.status?.hasPrefix("書き出せません") == true)
    }

    @Test func spaceErrorsAndTheVolumeReadingAreReadable() throws {
        #expect(ExportSpaceError.unknownLength.errorDescription == "動画の長さか大きさを読めません")
        #expect(
            ExportSpaceError.insufficient(needed: 3 << 30, available: 1 << 29).errorDescription
                == "保存先の空き容量が足りません（必要 3.0 GiB・空き 0.5 GiB）")
        let space = try ExportModel.volumeSpace(
            try transcriptTestWorkRoot().deletingLastPathComponent())
        #expect(space.total > 0)
        #expect(space.available > 0)
    }

    @Test func anExternalVolumesZeroImportantCapacityIsNotReadAsFull() throws {
        // /Volumes/m.2-ssd reports 0 for important usage and 271 GB plain (2026-11-18).
        #expect(
            ExportModel.availableBytes(important: 0, plain: 271_721_762_816, opportunistic: 0)
                == 271_721_762_816)
        #expect(ExportModel.availableBytes(important: 130, plain: 48, opportunistic: 70) == 130)
        #expect(ExportModel.availableBytes(important: nil, plain: 48, opportunistic: 70) == 48)
        #expect(ExportModel.availableBytes(important: nil, plain: nil, opportunistic: 70) == 70)
        // Every reading zero is a full volume, not an unknown one; none at all is unknown.
        #expect(ExportModel.availableBytes(important: 0, plain: 0, opportunistic: 0) == 0)
        #expect(ExportModel.availableBytes(important: nil, plain: nil, opportunistic: nil) == nil)
        let space = try ExportModel.volumeSpace(try transcriptTestWorkRoot())
        #expect(space.available > 0)
        #expect(space.total > 0)
    }

    @Test func aDebugExportIsNamedInTheWorkRootAndForces720p() throws {
        let movie = URL(fileURLWithPath: "/d/youtube-a/2026_JST_youtube-a-review.mp4")
        let checkout = URL(fileURLWithPath: "/checkout")
        let directory = try #require(ExportModel.debugDirectory(checkout: checkout))
        #expect(directory.path == "/checkout/edits/work/export-debug")
        #expect(ExportModel.debugDirectory(checkout: nil) == nil)
        // Named after the movie and the first range's start, so a re-run replaces its own file.
        #expect(
            ExportModel.debugOutput(
                movie: movie, ranges: [ExportRange(start: 12.5, end: 20)], in: directory
            ).lastPathComponent == "2026_JST_youtube-a-review-debug-12s.mp4")
        #expect(
            ExportModel.debugOutput(movie: movie, ranges: [], in: directory).lastPathComponent
                == "2026_JST_youtube-a-review-debug-0s.mp4")

        // Marshmallow interval defaults to starting at the interval's first frame for its full length,
        // and supports individual per-interval display duration.
        let model = ExportModel(exporter: { _, _ in })
        model.ranges = [
            ExportRange(start: 10, end: 30, showsMarshmallow: true),
            ExportRange(
                start: 40, end: 60, showsMarshmallow: true, showsCaptionsInMarshmallow: true,
                marshmallowDurationSeconds: 5),
        ]
        let intervals = model.marshmallowIntervals(rate: 30)
        #expect(
            intervals == [
                CaptionStandIn.MarshmallowSidecar.Interval(
                    startFrame: 300, endFrame: 900, hidesCaptions: true),
                CaptionStandIn.MarshmallowSidecar.Interval(
                    startFrame: 1200, endFrame: 1350, hidesCaptions: false),
            ])
    }

    @Test func aDebugExportNeedsACheckout() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = ExportModel(exporter: { _, _ in })
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 0, end: 1)]
        #expect(model.debugExport(captions: CaptionsModel(), checkout: nil) == nil)
        #expect(model.status == "書き出せません: チェックアウトが見つかりません")
    }

    @Test func anUnwritableDestinationIsNamedBeforeAnyEncoding() throws {
        let root = try transcriptTestWorkRoot().appending(
            path: "write-\(UUID().uuidString)", directoryHint: .isDirectory)
        defer { try? FileManager.default.removeItem(at: root) }
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        #expect(ExportModel.writeProblem(in: root) == nil)
        // Nothing of the probe stays behind.
        #expect(try FileManager.default.contentsOfDirectory(atPath: root.path).isEmpty)
        let missing = root.appending(path: "missing")
        #expect(
            ExportModel.writeProblem(in: missing)
                == "保存先のフォルダがありません: \(missing.path(percentEncoded: false))")
        let locked = root.appending(path: "locked", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: locked, withIntermediateDirectories: true)
        try FileManager.default.setAttributes([.posixPermissions: 0o500], ofItemAtPath: locked.path)
        defer {
            #expect(throws: Never.self) {
                try FileManager.default.setAttributes(
                    [.posixPermissions: 0o700], ofItemAtPath: locked.path)
            }
        }
        let problem = try #require(ExportModel.writeProblem(in: locked))
        #expect(problem.hasPrefix("保存先に書き込めません: "))
        #expect(problem.contains(locked.path(percentEncoded: false)))
        #expect(!problem.contains("CocoaError("))
    }

    @Test func anExportRefusesAnUnwritableFolderAndSaysWhy() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let captions = CaptionsModel()
        captions.open(fixture.movie)
        await captions.loading?.value
        let model = ExportModel(exporter: { _, _ in })
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 0, end: 1)]
        let missing = fixture.folder.appending(path: "gone").appending(path: "clip.mp4")
        model.export(to: missing, captions: captions)
        #expect(model.task == nil)
        #expect(model.status?.hasPrefix("書き出せません: 保存先のフォルダがありません") == true)
        let taken = fixture.folder.appending(path: "taken.mp4")
        try Data().write(to: taken)
        model.export(to: taken, captions: captions)
        #expect(model.task == nil)
        #expect(model.status == "書き出せません: 同じ名前のファイルが既にあります: taken.mp4")
    }

    // A real FFmpeg export: three minutes covers it while other encodes run beside it.
    @Test(.timeLimit(.minutes(3)))
    func theDefaultModelExportsThroughCaptionExportAndRevealsTheMovie() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.movie, seconds: 10)
        let captions = CaptionsModel()
        captions.open(fixture.movie)
        await captions.loading?.value
        let workspace = TestWorkspace()
        let model = ExportModel()
        model.workspace = workspace
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 6, end: 7), ExportRange(start: 2, end: 3)]
        let output = fixture.folder.appending(path: "default.mp4")
        model.export(to: output, captions: captions)
        await model.task?.value
        // The 720p switch names how the picture was made: this export has no high-quality pass to run on the
        // movie's own cuts, so the 720p file is made from the write's own larger picture
        // (user, 2026-11-30).
        #expect(model.status == "書き出しました: default.mp4（720p）")
        #expect(workspace.revealed == [output])
        #expect(ExportSpaceError.unknownVolume.errorDescription == "保存先の空き容量を読めません")
        #expect(throws: CocoaError.self) {
            try ExportModel.volumeSpace(fixture.folder.appending(path: "missing"))
        }
    }

    /// The 720p switch makes its picture from the larger one even when the high-quality pass itself had
    /// nothing to add: a source already at the pass's edge still gets its 720p file (user,
    /// 2026-11-30).
    @Test(.timeLimit(.minutes(1)))
    func theScaleDownWritesThe720pPictureFromTheLargerOne() async throws {
        let folder = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
            .appending(path: "edits/work/tv-state/scale-down-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: folder) } }
        let movie = folder.appending(path: "portrait.mp4")
        let process = Process()
        process.executableURL = ExportModel.ffmpeg
        process.arguments = [
            "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            "testsrc=size=1080x1920:rate=30:duration=2", "-f", "lavfi", "-i",
            "sine=frequency=440:duration=2", "-shortest", "-pix_fmt", "yuv420p",
            "-c:v", "libx264", "-c:a", "aac", movie.path,
        ]
        try process.run()
        process.waitUntilExit()
        #expect(process.terminationStatus == 0)
        #expect(await ExportModel.scaleDown(movie, shortEdge: 720) == nil)
        let edge = await ExportHighQuality.movieShortEdge(of: movie)
        #expect(edge == 720, "edge=\(edge.map(String.init) ?? "nil")")
        // A picture already at 720 is left alone rather than re-encoded for nothing.
        #expect(await ExportModel.scaleDown(movie, shortEdge: 720) == nil)
    }

    @Test(.timeLimit(.minutes(1)))
    func theRealExportJoinsRangesInTheGivenOrderWithOrWithoutAPlan() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.movie, seconds: 10)
        let plan = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan
        let output = fixture.folder.appending(path: "joined.mp4")
        let job = ExportJob(
            movie: fixture.movie, plan: plan,
            ranges: [.init(start: 4, end: 5), .init(start: 1, end: 2)],
            fill: nil, shadow: nil, speakerFills: [:], nameplate: nil,
            allowBurned: false, output: output)
        try await ExportModel.run(job) { _, _ in }
        let frames = try await AVURLAsset(url: output).load(.duration).seconds * 30
        #expect(abs(frames - 60) < 1)
        // Without a plan: no captions, the movie's own canvas.
        let bare = fixture.folder.appending(path: "bare.mp4")
        try await ExportModel.run(
            ExportJob(
                movie: fixture.movie, plan: nil, ranges: [.init(start: 3, end: 3.5)], fill: nil,
                shadow: nil, speakerFills: [:], nameplate: nil, allowBurned: false, output: bare)
        ) { _, _ in }
        let bareFrames = try await AVURLAsset(url: bare).load(.duration).seconds * 30
        #expect(abs(bareFrames - 15) < 1)
    }
}

@MainActor
struct LoopClipFilesTests {
    static func cue(_ start: Double, _ end: Double, _ text: String) -> TranscriptCue {
        TranscriptCue(
            id: Int(start), startSeconds: start, endSeconds: end, startLabel: "", endLabel: "",
            text: text)
    }

    @Test func aCueWithOnlyItsDisplaysEndInARangeIsLeftOut() {
        let cues = [Self.cue(8, 10.5, "前の字幕"), Self.cue(11, 12, "中")]
        let text = LoopClipFiles.transcript(
            cues, ranges: [CaptionExportRange(start: 10, end: 14)])
        #expect(
            text == """
                1
                00:00:01,000 --> 00:00:02,000
                中

                """)
    }

    @Test func theTranscriptFollowsTheRangesOnTheClipsClock() {
        let cues = [
            Self.cue(0, 1, "前"), Self.cue(9, 11, "跨ぐ"), Self.cue(12, 13, "中"), Self.cue(4, 6, "後"),
        ]
        let text = LoopClipFiles.transcript(
            cues,
            ranges: [CaptionExportRange(start: 10, end: 14), CaptionExportRange(start: 5, end: 7)])
        #expect(
            text == """
                1
                00:00:00,000 --> 00:00:01,000
                跨ぐ

                2
                00:00:02,000 --> 00:00:03,000
                中

                3
                00:00:04,000 --> 00:00:05,000
                後

                """)
        #expect(LoopClipFiles.stamp(3_661.5) == "01:01:01,500")
    }

    @Test func theSRTMergesTheCorrectionsIntoTheSourceTranscript() throws {
        let fixture = try CaptionPlanFixture()
        let plan = try CaptionPlan.decode(Data(contentsOf: fixture.plan))
        let corrected = try CaptionEdits(
            titles: [.init(startFrame: 14, speaker: nil, text: "ふぅ", newText: "ふー")]
        ).applied(to: plan)
        // The movie's own SRT: its cues, its timings, its text. The plan draws the second title
        // as one block of two cues, which is not a correction.
        let source = [
            Self.cue(14.0 / 30, 34.0 / 30, "ふぅ"), Self.cue(40.0 / 30, 2.5, "なんかミスっ"),
            Self.cue(2.5, 4, "てないかなぁ"), Self.cue(4, 5.2, "来てくれてありがとうございます"),
        ]
        let cues = LoopClipFiles.cues(from: corrected, merging: source)
        #expect(cues.count == 4)
        #expect(cues[0].text == "ふー")
        #expect(abs(cues[0].startSeconds - 14.0 / 30) < 0.001)
        #expect(cues[1].text == "なんかミスっ")
        #expect(cues[2].text == "てないかなぁ")
        #expect(abs(cues[2].startSeconds - 2.5) < 0.001)
        #expect(cues[3].text == "来てくれてありがとうございます")
        let text = LoopClipFiles.transcript(
            cues, ranges: [CaptionExportRange(start: 0.4, end: 5)])
        #expect(text.contains("ふー"))
        #expect(!text.contains("ふぅ"))
        #expect(text.contains("00:00:00,933 --> 00:00:02,100\nなんかミスっ"))
        // A movie with no transcript of its own still gets the drawn captions; one with no plan
        // keeps its own cues.
        #expect(LoopClipFiles.cues(from: corrected, merging: []).count == 3)
        #expect(LoopClipFiles.cues(from: nil, merging: source) == source)
    }

    @Test func aCueNoTitleDrawsIsLeftOut() throws {
        let fixture = try CaptionPlanFixture()
        let plan = try CaptionPlan.decode(Data(contentsOf: fixture.plan))
        // The plan leaves frames 34–40 (1.133–1.333s) undrawn, so the video shows nothing there.
        let source = [
            Self.cue(14.0 / 30, 34.0 / 30, "ふぅ"), Self.cue(1.15, 1.3, "あー"),
            Self.cue(40.0 / 30, 4.0, "なんかミスってないかなぁ"),
        ]
        let cues = LoopClipFiles.cues(from: plan, merging: source)
        #expect(!cues.contains { $0.text == "あー" })
        #expect(cues.count == 3)
    }

    @Test func aTitleWithNoCueUnderItWritesItsOwn() throws {
        let fixture = try CaptionPlanFixture()
        let plan = try CaptionPlan.decode(Data(contentsOf: fixture.plan))
        let cues = LoopClipFiles.cues(from: plan, merging: [Self.cue(14.0 / 30, 34.0 / 30, "ふぅ")])
        #expect(cues.count == 3)
        #expect(cues[1].text == "なんかミスっ\nてないかなぁ")
        #expect(abs(cues[1].startSeconds - 40.0 / 30) < 0.001)
        #expect(abs(cues[1].endSeconds - 4) < 0.001)
        #expect(cues[2].text == "来てくれてありがとう\nございます")
    }

    @Test func theSRTCheckSeesBlocksTheMovieDoesNotDraw() {
        let drawn = [(start: 0.0, end: 1.0, text: "あい"), (start: 1.0, end: 2.0, text: "うえ")]
        let matching =
            "1\n00:00:00,000 --> 00:00:00,500\nあ\n\n2\n00:00:00,500 --> 00:00:01,000\nい\n\n3\n00:00:01,000 --> 00:00:02,000\nうえ\n"
        #expect(LoopClipFiles.srtMismatches(matching, drawn: drawn).isEmpty)
        let stray = matching + "\n4\n00:00:02,000 --> 00:00:02,500\nお\n"
        #expect(LoopClipFiles.srtMismatches(stray, drawn: drawn).count == 1)
        let missing = "1\n00:00:00,000 --> 00:00:01,000\nあい\n"
        #expect(LoopClipFiles.srtMismatches(missing, drawn: drawn).count == 1)
    }

    @Test func theSRTCarriesTheCorrectedCaptionsTheMovieShows() throws {
        let fixture = try CaptionPlanFixture()
        let plan = try CaptionPlan.decode(Data(contentsOf: fixture.plan))
        let corrected = try CaptionEdits(
            titles: [.init(startFrame: 14, speaker: nil, text: "ふぅ", newText: "ふー")]
        ).applied(to: plan)
        let cues = try #require(LoopClipFiles.cues(from: corrected))
        #expect(cues.count == 3)
        #expect(cues[0].text == "ふー")
        #expect(abs(cues[0].startSeconds - 14.0 / 30) < 0.001)
        let text = LoopClipFiles.transcript(
            cues, ranges: [CaptionExportRange(start: 0.4, end: 5)])
        #expect(text.contains("ふー"))
        #expect(!text.contains("ふぅ"))
        #expect(LoopClipFiles.cues(from: nil) == nil)
    }

    @Test func aClipGoesInAFreeFolderBesideTheRecordings() throws {
        let root = try BGMFixture().root.deletingLastPathComponent()
        defer { try? FileManager.default.removeItem(at: root) }
        let id = "replay-77"
        let movie = root.appending(
            path: "\(id)/revisions/x/delivery/2026-01-01_00-00-00_JST_\(id)-review.mp4")
        let first = try #require(LoopClipFiles.output(movie: movie, recordingID: id, start: 677.6))
        #expect(
            first
                == root.appending(
                    path:
                        "\(id)-loop-677/delivery/2026-01-01_00-00-00_JST_\(id)-loop-677-review.mp4")
        )
        try FileManager.default.createDirectory(
            at: root.appending(path: "\(id)-loop-677"), withIntermediateDirectories: true)
        let second = try #require(LoopClipFiles.output(movie: movie, recordingID: id, start: 677.6))
        #expect(second.pathComponents.contains("\(id)-loop-677-2"))
        #expect(LoopClipFiles.output(movie: movie, recordingID: "replay-1", start: 1) == nil)
        let other = root.appending(path: "\(id)/plain.mp4")
        #expect(LoopClipFiles.output(movie: other, recordingID: id, start: 1) == nil)
    }

    @Test func aVariantYouTubeReviewCanSuggestAListableFolder() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let label = "youtube-abcdefghijk-columns"
        let movie = fixture.root.appending(
            path: "\(label)/delivery/2026-01-01_00-00-00_JST_\(label)-review.mp4")
        let output = try #require(
            LoopClipFiles.output(movie: movie, recordingID: nil, start: 46.3))
        let name = "2026-01-01_00-00-00_JST_\(label)-loop-46-review.mp4"
        #expect(output == fixture.root.appending(path: "\(label)-loop-46/delivery/\(name)"))
    }

    @Test(.timeLimit(.minutes(1)))
    func anExportWithBGMWritesItsFilesAndTheMovieOffersTheRangesAgain() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.movie)
        let captions = CaptionsModel()
        let recorder = ExportRecorder()
        let model = ExportModel(
            exporter: { job, _ in await recorder.record(job) }, space: ExportModelTests.roomy)
        model.workspace = TestWorkspace()
        model.open(fixture.movie)
        #expect(model.ranges.isEmpty)
        #expect(!model.includesBGM)
        model.ranges = [ExportRange(start: 0.5, end: 1), ExportRange(start: 0, end: 0.5)]
        let output = fixture.movie.deletingLastPathComponent().appending(path: "clip-review.mp4")
        let music = CaptionExportMusic(file: URL(fileURLWithPath: "/b/t.m4a"), gain: 0.1)
        model.export(to: output, captions: captions, music: music, cues: [Self.cue(0, 1, "字幕")])
        await model.task?.value
        #expect(model.finished == output)
        // The bed reaches the job; its fit and per-segment fades are the group's own, added by
        // the write, so only the bed's identity and level are pinned here. A group that plays the
        // bed without naming its own level plays at the group's default, not at the movie's
        // ducking gain (user, 2026-12-02).
        #expect(await recorder.jobs.first?.music?.file == music.file)
        #expect(await recorder.jobs.first?.music?.gain == Float(ExportModel.groupBGMDefaultGain))
        #expect(LoopClipFiles.holdsBGM(output))
        #expect(!LoopClipFiles.holdsBGM(fixture.movie))
        let srt = DeliveryCaptions.sibling(of: output, ".srt")
        #expect(try String(contentsOf: srt, encoding: .utf8).contains("字幕"))
        model.open(nil)
        model.open(fixture.movie)
        #expect(model.ranges.map(\.start) == [0.5, 0])
        #expect(model.includesBGM)
        // Nothing beside the movie is unusable data: it starts with no ranges.
        try Data("x".utf8).write(to: LoopClipFiles.rangesURL(of: fixture.movie))
        model.open(nil)
        model.open(fixture.movie)
        #expect(model.ranges.isEmpty)
    }

    @Test(.timeLimit(.minutes(1)))
    func aNonBGMExportWritesAListableTranscriptOnly() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.movie)
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 0, end: 1)]
        let output = fixture.folder.appending(path: "clip-review.mp4")
        model.export(to: output, captions: CaptionsModel(), cues: [Self.cue(0, 1, "字幕")])
        await model.task?.value
        let srt = DeliveryCaptions.sibling(of: output, ".srt")
        #expect(try String(contentsOf: srt, encoding: .utf8).contains("字幕"))
        #expect(!LoopClipFiles.holdsBGM(output))
        #expect(
            !FileManager.default.fileExists(
                atPath: LoopClipFiles.rangesURL(of: fixture.movie).path))
        #expect(model.finished == output)
    }

    @Test func anEarlierExportsTranscriptIsReplacedAndAMovieNever() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.movie)
        let output = fixture.folder.appending(path: "clip-review.mp4")
        let srt = DeliveryCaptions.sibling(of: output, ".srt")
        try Data("keep".utf8).write(to: srt)
        let recorder = ExportRecorder()
        let model = ExportModel(
            exporter: { job, _ in await recorder.record(job) }, space: ExportModelTests.roomy)
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 0, end: 1)]
        model.export(to: output, captions: CaptionsModel(), cues: [Self.cue(0, 1, "新しい字幕")])
        await model.task?.value
        // A target with no movie has only an earlier export's sidecar left, so this export
        // replaces that stale SRT instead of keeping it (user, 2026-11-24).
        #expect(model.status == "書き出しました: clip-review.mp4", "status=\(model.status ?? "nil")")
        #expect(try String(contentsOf: srt, encoding: .utf8).contains("新しい字幕"))
        #expect(await recorder.jobs.count == 1)
        // The movie itself is still never overwritten.
        try Data().write(to: output)
        model.export(to: output, captions: CaptionsModel())
        #expect(!model.isExporting)
        #expect(model.status == "書き出せません: 同じ名前のファイルが既にあります: clip-review.mp4")
        #expect(await recorder.jobs.count == 1)
    }

    @Test(.timeLimit(.minutes(1)))
    func aConfirmedReplaceWritesTheMovieItFound() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.movie)
        let recorder = ExportRecorder()
        let model = ExportModel(
            exporter: { job, _ in await recorder.record(job) }, space: ExportModelTests.roomy)
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 0, end: 1)]
        let output = fixture.folder.appending(path: "clip-review.mp4")
        try Data("old".utf8).write(to: output)
        model.export(to: output, captions: CaptionsModel(), replacing: true)
        await model.task?.value
        // The save panel's Replace answer is the one write that may replace a movie it found;
        // every other write still refuses one (user, 2026-11-29).
        #expect(
            model.status == "書き出しました: clip-review.mp4", "status=\(model.status ?? "nil")")
        #expect(await recorder.jobs.count == 1)
        #expect(model.finished == output)
    }

    @Test(.timeLimit(.minutes(1)))
    func thePanelsReplaceAnswerClearsTheTargetBeforeTheWrite() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.movie)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.export.open(fixture.movie)
        session.export.ranges = [ExportRange(start: 0, end: 1)]
        let output = fixture.folder.appending(path: "clip-review.mp4")
        try Data("old".utf8).write(to: output)
        let panel = TestSavePanel()
        panel.chosenURL = output
        panel.response = .OK
        ExportPanel(session: session, savePanel: { panel }).export()
        // macOS's Replace no longer deletes the file itself, so the 書き出し button's own path
        // clears the target it was confirmed for instead of failing on it (user, 2026-11-29).
        #expect(!(session.export.status ?? "").contains("同じ名前のファイルが既にあります"))
        #expect(!FileManager.default.fileExists(atPath: output.path(percentEncoded: false)))
        session.export.task?.cancel()
        await session.export.task?.value
    }

    @Test func aGroupExportIsNamedForItsGroupBesideTheMovie() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let label = "youtube-abcdefghijk-columns"
        let movie = fixture.root.appending(
            path: "library/\(label)/delivery/2026-01-01_00-00-00_JST_\(label)-review.mp4")
        try FileManager.default.createDirectory(
            at: movie.deletingLastPathComponent(), withIntermediateDirectories: true)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.videos = [
            VideoTranscript(title: label, movieURL: movie, transcriptURL: movie, cues: [])
        ]
        session.selectedVideoID = movie
        session.export.open(movie)
        session.export.ranges = [ExportRange(start: 5, end: 6)]
        let panel = TestSavePanel()
        ExportPanel(session: session, savePanel: { panel }).export()
        // The panel writes the selected group, so the suggested name says which group it is and
        // sits beside the movie instead of a `-loop-<start second>` folder (user, 2026-12-03).
        #expect(
            panel.directoryURL
                == movie.deletingLastPathComponent())
        #expect(
            panel.nameFieldStringValue
                == "2026-01-01_00-00-00_JST_\(label)-review-group-1.mp4")
        #expect(
            !FileManager.default.fileExists(
                atPath: fixture.root.appending(path: "library/\(label)-loop-5").path))
    }

    /// Every join carries the delivery's BGM on over its whole order, another movie's clip
    /// group included; only 順に再生 starts that track from its beginning (user, 2026-11-21).
    @Test func onlyTheSequenceStartsTheBGMOver() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        let session = PlaybackSession(videoBGM: VideoBGMModel(library: library, settings: [:]))
        session.videoBGM.loadLevels = { _ in nil }
        let movie = fixture.root.appending(path: "library/2026-01-01_00-00-00_JST_bgm-review.mp4")
        try FileManager.default.createDirectory(
            at: movie.deletingLastPathComponent(), withIntermediateDirectories: true)
        session.videos = [
            VideoTranscript(title: "bgm", movieURL: movie, transcriptURL: movie, cues: [])
        ]
        session.selectedVideoID = movie
        let piece = ExportJoin.Piece(
            movie: movie, ranges: [ExportRange(start: 5, end: 6)], transition: nil, fadeSeconds: 0)
        // The link row's own play button: the BGM stops chasing the movie's playhead, so
        // switching to another movie's clip area cannot move it.
        session.playJoin([piece])
        #expect(session.videoBGM.sequence)
        #expect(session.joinPlaying?.ranges.count == 1)
        // 順に再生, which also starts the track from its beginning.
        session.playJoin([piece], restartBGM: true)
        #expect(session.videoBGM.sequence)
        // A cut section on its own ends the sequence, so its BGM follows the movie's time.
        session.play(
            ClipPoint(
                id: "c", kind: "5-6", duration: 1, ranges: [ClipRange(start: 5, end: 6)],
                title: "山場",
                summary: ""))
        #expect(!session.videoBGM.sequence)
        session.player.pause()
    }

    /// A range's play button: loop that range, carry on with the ones after it, or stop after it
    /// (user, 2026-11-20).
    @Test func aRangePlaysAloneOrCarriesOnAsThePanelAsks() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "open.mp4")
        try Data("movie".utf8).write(to: movie)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let model = session.export
        model.workspace = TestWorkspace()
        model.open(movie)
        model.ranges = [
            ExportRange(start: 0, end: 10), ExportRange(start: 20, end: 30),
            ExportRange(start: 40, end: 50),
        ]
        let panel = ExportPanel(session: session)
        let second = model.ranges[1]
        #expect(panel.preview(from: second, mode: .stop).ranges == [ClipRange(start: 20, end: 30)])
        #expect(panel.preview(from: second, mode: .range).ranges == [ClipRange(start: 20, end: 30)])
        #expect(
            panel.preview(from: second, mode: .next).ranges == [
                ClipRange(start: 20, end: 30), ClipRange(start: 40, end: 50),
            ])
        // A range the group no longer holds plays on its own.
        #expect(
            panel.preview(from: ExportRange(start: 99, end: 100), mode: .next).ranges == [
                ClipRange(start: 99, end: 100)
            ])
    }

    /// The selector box beside the link button offers the other videos' saved groups, and one
    /// of them links in one click (user, 2026-11-20).
    @Test func theSelectorBoxListsOtherVideosGroups() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let open = fixture.root.appending(path: "open.mp4")
        let other = fixture.root.appending(path: "other-review.mp4")
        let bare = fixture.root.appending(path: "bare-review.mp4")
        for movie in [open, other, bare] { try Data("movie".utf8).write(to: movie) }
        LoopClipFiles.saveGroups(
            [ExportGroup(name: "2", ranges: [ExportRange(start: 5, end: 9)])], for: other)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.videos = [open, other, bare].map { url in
            VideoTranscript(
                title: url.lastPathComponent, movieURL: url, transcriptURL: url, cues: [])
        }
        let model = session.export
        model.workspace = TestWorkspace()
        model.open(open)
        let panel = ExportPanel(session: session)
        // The open movie is not offered; a movie without groups is offered but empty.
        #expect(panel.linkChoices.map(\.video.movieURL) == [other, bare])
        #expect(panel.linkChoices.map { $0.groups.map(\.name) } == [["2"], []])
        #expect(
            panel.groupTimes(try #require(panel.linkChoices.first?.groups.first))
                == "00:05.000 – 00:09.000")
        #expect(throws: Never.self) { try panel.linkGroupChoices(model: model).inspect() }
        model.addLink(LinkedGroup(movie: other, group: "2"))
        #expect(model.groups.first?.links.map(\.group) == ["2"])
    }

    @Test func thePanelOffersTheBGMAndSuggestsTheClipsPlace() async throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        let library = BGMLibraryModel(root: fixture.root, volume: 1, defaultID: "CYzeUrG3p9o")
        let session = PlaybackSession(
            videoBGM: VideoBGMModel(library: library, settings: [:]))
        session.videoBGM.loadLevels = { _ in nil }
        let root = fixture.root.appending(path: "library")
        let id = "replay-77"
        let movie = root.appending(path: "\(id)/delivery/2026-01-01_00-00-00_JST_\(id)-review.mp4")
        try FileManager.default.createDirectory(
            at: movie.deletingLastPathComponent(), withIntermediateDirectories: true)
        session.videoBGM.open(
            VideoTranscript(title: "t", movieURL: movie, transcriptURL: movie, cues: []))
        session.export.open(movie)
        session.export.ranges = [ExportRange(start: 5, end: 6)]
        session.export.includesBGM = true
        let panel = TestSavePanel()
        ExportPanel(session: session, savePanel: { panel }).export()
        // The group's own name is the suggestion; cancellation exports nothing.
        #expect(panel.nameFieldStringValue.hasSuffix("-review-group-1.mp4"))
        #expect(panel.directoryURL == movie.deletingLastPathComponent())
        #expect(!session.export.isExporting)
        // The bar under the rows holds the export toggles (user, 2026-11-21).
        let bar = ExportFooter(session: session)
        #expect(throws: Never.self) {
            try bar.inspect().find(
                ViewType.Toggle.self,
                where: {
                    try $0.labelView().text().string() == "BGMをループで入れる"
                })
        }
    }
}

@MainActor
struct ExportPanelTests {
    @Test func aFinishedNonBGMExportRefreshesTheLibrary() throws {
        var scans = 0
        let session = PlaybackSession(scanCatalog: { _, completion in
            scans += 1
            completion(.success(CatalogScan()))
        })
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.load(root: URL(fileURLWithPath: "/library"))
        #expect(scans == 1)
        #expect(session.export.includesBGM)
        let view = ExportPanel(session: session)
        try view.inspect().vStack().callOnChange(
            oldValue: URL?.none, newValue: URL(fileURLWithPath: "/library/clip.mp4") as URL?)
        #expect(scans == 2)
    }

    @Test func panelMarksPreviewsRemovesAndExportsThroughTheSavePanel() async throws {
        let fixture = try CaptionPlanFixture([("\"burned\": false", "\"burned\": true")])
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let captions = CaptionsModel()
        let recorder = ExportRecorder()
        let export = ExportModel(
            exporter: { job, _ in await recorder.record(job) }, space: ExportModelTests.roomy)
        export.workspace = TestWorkspace()
        let session = PlaybackSession(captions: captions, export: export)
        defer {
            session.player.pause()
            session.stopObserving()
        }
        captions.open(fixture.movie)
        await captions.loading?.value
        export.open(fixture.movie)
        let panel = TestSavePanel()
        let view = ExportPanel(session: session, savePanel: { panel })
        let bar = ExportFooter(session: session, savePanel: { panel })
        session.currentSeconds = 3
        try view.inspect().find(button: "開始をマーク").tap()
        session.currentSeconds = 5
        try view.inspect().find(button: "終了をマーク").tap()
        #expect(export.ranges.map(\.start) == [3])
        try view.inspect().find(button: "開始をマーク").tap()
        #expect(
            try view.inspect().find(
                ViewType.Text.self, where: { try $0.string() == "開始 00:05.000" }
            )
            .string() == "開始 00:05.000")
        let clip = ClipPoint(
            id: "c", kind: "5-10", duration: 1, ranges: [ClipRange(start: 7, end: 8)], title: "山場",
            summary: "")
        try view.clipItems([clip]).inspect().find(button: "山場").tap()
        #expect(export.ranges.count == 2)
        let field = try view.row(
            Binding(get: { export.ranges[0] }, set: { export.ranges[0] = $0 }), number: 1
        )
        .inspect()
        try field.find(ViewType.TextField.self).setInput("3500")
        #expect(export.ranges[0].start == 3.5)
        try field.find(viewWithAccessibilityLabel: "範囲1を再生").button().tap()
        try bar.inspect().find(button: "順に再生").tap()
        try field.find(viewWithAccessibilityLabel: "範囲1を削除").button().tap()
        #expect(export.ranges.map(\.start) == [7])
        // Burned captions are off by default: exportable as the movie is.
        #expect(try !bar.inspect().find(button: "書き出し…").isDisabled())
        captions.isShown = true
        #expect(try bar.inspect().find(button: "書き出し…").isDisabled())
        try bar.inspect().find(
            ViewType.Toggle.self,
            where: { try $0.labelView().text().string() == "二重焼き込みを許可" }
        ).tap()
        #expect(export.allowsBurned)
        #expect(export.outputs720p)
        try bar.inspect().find(button: "書き出し…").tap()
        #expect(!export.isExporting)
        panel.response = .OK
        panel.chosenURL = fixture.folder.appending(path: "out.mp4")
        try bar.inspect().find(button: "書き出し…").tap()
        #expect(export.isExporting)
        // The panel writes the selected group, so the suggestion names that group
        // (user, 2026-12-03).
        #expect(panel.nameFieldStringValue == "synthetic-review-group-1.mp4")
        try bar.inspect().find(button: "キャンセル").tap()
        await export.task?.value
        #expect(export.status != nil)
        #expect(throws: Never.self) { try view.inspect().find(text: export.status ?? "") }
    }

    @Test func aFinishedExportOffersFinderAndProblemsShowWithoutAStatus() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.movie)
        let workspace = TestWorkspace()
        let export = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        export.workspace = workspace
        let session = PlaybackSession(export: export)
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.captions.open(fixture.movie)
        await session.captions.loading?.value
        export.open(fixture.movie)
        export.ranges = [ExportRange(start: 2, end: 1)]
        let view = ExportPanel(session: session)
        let bar = ExportFooter(session: session)
        #expect(throws: Never.self) {
            try view.inspect().find(text: "開始が終了より前でない範囲があります")
        }
        export.ranges = [ExportRange(start: 0, end: 1)]
        export.export(to: fixture.folder.appending(path: "o.mp4"), captions: session.captions)
        await export.task?.value
        try bar.inspect().find(button: "Finderで表示").tap()
        #expect(workspace.revealed.count == 2)
        _ = ExportPanel(session: session).savePanel()
        export.ranges = [ExportRange(start: 0, end: 1), ExportRange(start: 2, end: 3)]
        try view.inspect().find(ViewType.ForEach.self).callOnMove(IndexSet(integer: 1), 0)
        #expect(export.ranges.map(\.start) == [2, 0])
    }
}

@MainActor
struct TimelineSelectionTests {
    @Test(arguments: [
        (10.0, 30.0, 100.0, 0.1...0.3), (30.0, 10.0, 100.0, 0.1...0.3),
        (-20.0, 150.0, 100.0, 0.0...1.0),
    ])
    func aDragSpansTheFractionsBetweenItsEnds(
        from: Double, to: Double, width: Double, span: ClosedRange<Double>
    ) {
        #expect(TimelineBar.span(from, to, width: width) == span)
    }

    @Test func aBarWithoutWidthSpansNothing() {
        #expect(TimelineBar.span(1, 2, width: 0) == nil)
    }

    @Test func releasingADragSelectsItsSecondsAndAnEmptyOneNothing() throws {
        var selected: [ClosedRange<Double>] = []
        let bar = TimelineBar(
            utterances: [], duration: 200, currentSeconds: 0, selectedID: nil
        ) { start, end in selected.append(start...end) }
        bar.drag(from: 50, to: 10, width: 100, ended: false)
        bar.drag(from: 50, to: 10, width: 100, ended: true)
        bar.drag(from: 40, to: 40, width: 100, ended: true)
        bar.drag(from: 40, to: 60, width: 0, ended: true)
        #expect(selected == [20...100])
        let gesture = try bar.inspect().find(ViewType.ZStack.self).gesture(DragGesture.self)
        let value = DragGesture.Value(
            time: Date(), location: CGPoint(x: 5, y: 1), startLocation: CGPoint(x: 1, y: 1),
            velocity: .zero)
        try gesture.callOnChanged(value: value)
        try gesture.callOnEnded(value: value)
    }

    @Test func theRangeBarShowsOnTheExportTabOnlyAndDraggingAddsARange() throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.videos = [fixture.video]
        session.selectedVideoID = fixture.video.id
        let view = TranscriptRootView(session: session)
        // Shown only while the export tab is chosen (user, 2026-11-09); the window now opens on
        // 切り抜き (user, 2026-12-02), so start on another tab.
        session.detailTab = .summary
        #expect(try view.inspect().findAll(CropWaveformView.self).isEmpty)
        session.detailTab = .clips
        #expect(try view.inspect().findAll(CropWaveformView.self).isEmpty)
        session.detailTab = .export
        let waveform = try view.inspect().find(CropWaveformView.self).actualView()
        #expect(throws: Never.self) { try view.inspect().find(text: "音声波形") }
        #expect(throws: Never.self) {
            try view.inspect().find(viewWithAccessibilityLabel: "音声波形の時間軸")
        }
        #expect(
            CropWaveformView.axisTicks(start: 10, end: 20, count: 5) == [10, 12.5, 15, 17.5, 20])
        // The zoom slider is logarithmic: 1x and 1024x sit at its ends and 32x at its middle.
        #expect(CropWaveformView.zoomSliderValue(1) == 0)
        #expect(CropWaveformView.zoomSliderValue(1_024) == 1)
        #expect(abs(CropWaveformView.zoomSliderValue(32) - 0.5) < 0.001)
        #expect(abs(CropWaveformView.zoomFromSlider(0.5) - 32) < 0.01)
        #expect(CropWaveformView.zoomFromSlider(0) == 1)
        #expect(CropWaveformView.zoomFromSlider(1) == 1_024)
        // Measured bins are drawn only for the window now shown, at any zoom: a window a
        // quarter of a second long no longer accepts its neighbour's bins.
        #expect(
            CropWaveformView.showsWindow(
                (start: 10, end: 10.02), start: 10, end: 10.02, span: 0.02))
        #expect(
            !CropWaveformView.showsWindow(
                (start: 10, end: 10.02), start: 10.001, end: 10.021, span: 0.02))
        #expect(
            !CropWaveformView.showsWindow(
                (start: 0, end: 0.25), start: 0.2, end: 0.45, span: 0.25))
        #expect(CropWaveformView.axisLabel(12.345, span: 10) == "00:12.345")
        #expect(CropWaveformView.axisLabel(65, span: 120) == "01:05")
        // The clipping waveform opens at 512x, so the panel's first window is fine-grained
        // (user, 2026-11-29).
        #expect(session.export.waveformZoom == 512.0)
        session.export.zoomWaveform(to: 1_024.0, anchorFraction: 0.5)
        #expect(session.export.waveformZoom == 1_024.0)
        session.export.zoomWaveform(to: 2_048.0, anchorFraction: 0.5)
        #expect(session.export.waveformZoom == 1_024.0)
        session.export.waveformWindowStart = 0
        session.export.panWaveform(by: 0.01)
        #expect(session.export.waveformWindowStart == 0.01)
        session.export.panWaveform(by: -1)
        #expect(session.export.waveformWindowStart == 0)
        // Following scrolls a page only once the playhead reaches the window's last quarter,
        // so the picture is still while it plays instead of re-measuring every frame.
        session.export.zoomWaveform(to: 4, anchorFraction: 0)
        #expect(session.export.waveformWindowStart == 0)
        session.export.followWaveform(on: 0.125)
        #expect(session.export.waveformWindowStart == 0)
        session.export.followWaveform(on: 0.2)
        #expect(session.export.waveformWindowStart > 0)
        #expect(waveform.model === session.export)
        session.export.ranges.append(ExportRange(start: 3, end: 4.5))
        #expect(session.export.ranges.map(\.start) == [3])
        #expect(session.export.ranges.map(\.end) == [4.5])
        #expect(session.detailTab == .export)
    }

    @Test func clipGroupsManageMultipleMoviesAndPersistRanges() throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = ExportModel()
        model.open(fixture.video.movieURL)
        #expect(model.groups.map(\.name) == ["1"])
        model.markStart(at: 1.0)
        model.markEnd(at: 2.0)
        #expect(model.ranges.map(\.start) == [1.0])
        model.addGroup()
        model.addGroup()
        #expect(model.groups.map(\.name) == ["1", "2", "3"])
        #expect(model.selectedGroupIndex == 2)
        #expect(model.ranges.isEmpty)
        model.markStart(at: 5.0)
        model.markEnd(at: 6.5)
        model.selectGroup(at: 0)
        #expect(model.ranges.map(\.start) == [1.0])
        model.selectGroup(at: 2)
        #expect(model.ranges.map(\.start) == [5.0])
        model.open(nil)
        model.open(fixture.video.movieURL)
        #expect(model.groups.map(\.name) == ["1", "2", "3"])
        #expect(model.ranges.map(\.start) == [1.0])
        model.selectGroup(at: 2)
        #expect(model.ranges.map(\.start) == [5.0])
    }
}

@MainActor
struct SeamlessLoopTests {
    @Test func theSheetOffersAWayOut() throws {
        let movie = URL(fileURLWithPath: "/a/clip.mp4")
        let sheet = SeamlessLoopSheet(movie: movie)
        #expect(try sheet.inspect().find(button: "閉じる").isDisabled() == false)
        try sheet.inspect().find(button: "閉じる").tap()
        #expect(SeamlessLoopMovie(url: movie).id == movie)
    }

    @MainActor final class Made {
        var loops: [SeamlessLoop] = []
    }

    @Test func theSheetLoopsItsMovieWhileShownAndPausesItOnceGone() async throws {
        let fixture = try CaptionPlanFixture()
        try await writeCaptionMovie(fixture.movie, seconds: 1)
        let made = Made()
        let sheet = SeamlessLoopSheet(movie: fixture.movie) { movie in
            let loop = SeamlessLoop(movie: movie)
            loop.player.isMuted = true
            made.loops.append(loop)
            return loop
        }
        let rates = Self.ratesShownThenGone(sheet, made: made)
        #expect(made.loops.count == 1)
        #expect(rates == [1, 0])
    }

    /// The made player's rate once the hosted sheet appeared, then once its window dropped it.
    private static func ratesShownThenGone(_ sheet: SeamlessLoopSheet, made: Made) -> [Float] {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 400, height: 760), styleMask: [.titled],
            backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        defer { window.close() }
        let host = NSHostingView(rootView: sheet)
        window.contentView = host
        let deadline = Date(timeIntervalSinceNow: 20)
        while made.loops.isEmpty, Date() < deadline {
            host.layoutSubtreeIfNeeded()
            RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.02))
        }
        guard let player = made.loops.first?.player else { return [] }
        let shown = player.rate
        window.contentView = nil
        while player.rate != 0, Date() < deadline {
            RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.02))
        }
        return [shown, player.rate]
    }

    @Test func aClipRepeatsThroughTheLooper() async throws {
        let fixture = try CaptionPlanFixture()
        try await writeCaptionMovie(fixture.movie, seconds: 1)
        let loop = SeamlessLoop(movie: fixture.movie)
        loop.player.isMuted = true
        loop.player.play()
        let clock = ContinuousClock()
        let deadline = clock.now + .seconds(20)
        while loop.looper.loopCount < 1, clock.now < deadline {
            try await clock.sleep(for: .milliseconds(100))
        }
        loop.player.pause()
        #expect(loop.looper.loopCount >= 1)
    }

    @Test func aGroupsTransitionAndLinkedSourceSurviveSaving() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "open.mp4")
        try Data("movie".utf8).write(to: movie)
        let other = URL(fileURLWithPath: "/Volumes/m.2-ssd/movie/delivery/other-review.mp4")
        let groups = [
            ExportGroup(
                name: "1", ranges: [ExportRange(start: 1, end: 3)], transition: .fade,
                fadeSeconds: 0.8),
            ExportGroup(
                name: "2", ranges: [ExportRange(start: 5, end: 9)],
                transition: .fadeThroughBlack, fadeSeconds: 1.2,
                links: [.movie(other, group: "1")]),
            ExportGroup(name: "3", ranges: [ExportRange(start: 11, end: 12)]),
        ]
        LoopClipFiles.saveGroups(groups, for: movie)
        let saved = LoopClipFiles.savedGroups(of: movie)
        #expect(saved.map(\.transition) == [.fade, .fadeThroughBlack, .cut])
        #expect(saved.map(\.fadeSeconds) == [0.8, 1.2, 0.5])
        #expect(saved[1].links == [.movie(other, group: "1")])
        #expect(saved[0].links.isEmpty)
        #expect(saved[1].ranges.map(\.start) == [5])
    }

    @Test func aRepublishedRevisionAdoptsTheGroupsAnOlderRevisionKept() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let stem = "S_JST_clip-review"
        let old = fixture.root.appending(path: "revisions/pipeline-1/delivery/\(stem).mp4")
        let new = fixture.root.appending(path: "revisions/youtube-2/delivery/\(stem).mp4")
        try FileManager.default.createDirectory(
            at: new.deletingLastPathComponent(), withIntermediateDirectories: true)
        try FileManager.default.createDirectory(
            at: old.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data("movie".utf8).write(to: old)
        try Data("movie".utf8).write(to: new)
        let groups = [ExportGroup(name: "1", ranges: [ExportRange(start: 1, end: 3)])]
        LoopClipFiles.saveGroups(groups, for: old)

        #expect(LoopClipFiles.savedGroups(of: new).map(\.name) == ["1"])
        #expect(
            FileManager.default.fileExists(
                atPath: LoopClipFiles.groupsURL(of: new).path(percentEncoded: false)))
    }

    @Test func everyTransitionNamesItselfAndOnlyTheCutIsInstant() {
        #expect(GroupTransition.cut.label == "なし（カット）")
        #expect(GroupTransition.fade.label == "フェード")
        #expect(GroupTransition.fadeThroughBlack.label == "黒を挟むフェード")
        #expect(GroupTransition.jingle.label == "ジングル + フェード")
        #expect(!GroupTransition.cut.fades)
        #expect(GroupTransition.fade.fades && GroupTransition.fadeThroughBlack.fades)
        #expect(GroupTransition.jingle.needsJingle)
        #expect(!GroupTransition.fade.needsJingle)
    }

    @Test func anOldGroupsFileWithoutTransitionsStillReads() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "old.mp4")
        try Data("movie".utf8).write(to: movie)
        let legacy = """
            {"version": 1, "groups": [{"name": "1", "ranges": [{"start": 2, "end": 4}]}]}
            """
        try Data(legacy.utf8).write(to: LoopClipFiles.groupsURL(of: movie))
        let saved = LoopClipFiles.savedGroups(of: movie)
        #expect(saved.count == 1)
        #expect(saved[0].transition == .cut)
        #expect(saved[0].fadeSeconds == 0.5)
        #expect(saved[0].links.isEmpty)
        #expect(saved[0].ranges.map(\.end) == [4])
    }

    /// 次の区間へ carries on to the range after the one that just played: the player seeks to
    /// the next range's start instead of stopping (user, 2026-11-20, goal 3).
    @Test(.timeLimit(.minutes(1))) func theNextModeJumpsThePlayerToTheFollowingRange() async throws
    {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "next.mp4")
        try await writeSyntheticMovie(movie, seconds: 30)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
            session.player.replaceCurrentItem(with: nil)
        }
        session.videos = [
            VideoTranscript(title: "next", movieURL: movie, transcriptURL: movie, cues: [])
        ]
        session.selectedVideoID = movie
        session.openSelection()
        await session.legibleSelection?.value
        let model = session.export
        model.workspace = TestWorkspace()
        model.open(movie)
        model.ranges = [ExportRange(start: 2, end: 4), ExportRange(start: 10, end: 12)]
        let panel = ExportPanel(session: session)
        let first = model.ranges[0]
        // A seek before the item is ready is dropped, so wait for the movie itself.
        if let item = session.player.currentItem {
            try await Self.waitUntil(seconds: 30) { item.status != .unknown }
            #expect(item.status == .readyToPlay)
        }
        session.play(panel.preview(from: first, mode: .next), repeatMode: .next)
        // The playhead reaches the first range's end.
        session.updateCue(at: 4.1)
        // The player keeps reporting the pre-seek time for a tick: not a seek away.
        session.updateCue(at: 4.2)
        #expect(session.clips.cursor?.index == 1)
        // The player leaves the first range for the second one (10 s in, or further once it
        // plays on: a loaded machine may get there first).
        try await Self.waitUntil(seconds: 30) { session.player.currentTime().seconds > 4.5 }
        #expect(session.player.currentTime().seconds > 4.5)
        #expect(session.clips.cursor?.index == 1)
        // この区間で停止 stays put: the same playhead ends the range and pauses.
        session.play(panel.preview(from: first, mode: .stop), repeatMode: .stop)
        session.updateCue(at: 4.1)
        #expect(session.clips.cursor == nil)
    }

    /// The range being played is tinted, Cmd-click picks ranges and the context menu turns the
    /// picked ones into a new clip group (user, 2026-11-20, goals 4 and 5).
    @Test func thePlayingRangeIsTintedAndPickedRangesBecomeAGroup() throws {
        let fixture = try BGMFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let movie = fixture.root.appending(path: "pick.mp4")
        try Data("movie".utf8).write(to: movie)
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        let model = session.export
        model.workspace = TestWorkspace()
        model.open(movie)
        model.ranges = [
            ExportRange(start: 0, end: 10), ExportRange(start: 20, end: 30),
            ExportRange(start: 40, end: 50),
        ]
        let panel = ExportPanel(session: session)
        let ranges = model.ranges
        // Nothing plays yet, nothing is picked.
        session.currentSeconds = 5
        #expect(!panel.isPlaying(ranges[0]))
        #expect(panel.fill(ranges[0]) == Color.clear)
        // While the movie plays, the range holding the playhead is tinted.
        session.player.rate = 1
        #expect(panel.isPlaying(ranges[0]))
        #expect(!panel.isPlaying(ranges[1]))
        #expect(panel.fill(ranges[0]) == Color.accentColor.opacity(0.22))
        session.player.pause()
        #expect(!panel.isPlaying(ranges[0]))
        // Cmd-click picks and unpicks; the picks keep the group's order.
        model.togglePick(ranges[2])
        model.togglePick(ranges[0])
        #expect(model.pickedInOrder.map(\.start) == [0, 40])
        #expect(panel.fill(ranges[0]) == Color.accentColor.opacity(0.12))
        model.togglePick(ranges[2])
        #expect(model.pickedInOrder.map(\.start) == [0])
        // The context menu's new group holds the picked ranges in that order.
        model.newGroup(from: model.pickedInOrder)
        #expect(model.groups.count == 2)
        #expect(model.groups.last?.ranges.map(\.start) == [0])
        #expect(model.selectedGroupIndex == 1)
        #expect(model.ranges.map(\.start) == [0])
        #expect(throws: Never.self) { try panel.rangeMenu(ranges[0]).inspect() }
    }

    /// A synthetic movie of `seconds` with a tone, so a seek has something to land on.
    private func writeSyntheticMovie(_ url: URL, seconds: Int) async throws {
        let process = Process()
        process.executableURL = ExportModel.ffmpeg
        process.arguments = [
            "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            "testsrc=size=320x240:rate=30:duration=\(seconds)", "-f", "lavfi", "-i",
            "sine=frequency=440:duration=\(seconds)", "-shortest", "-pix_fmt", "yuv420p",
            url.path,
        ]
        try process.run()
        process.waitUntilExit()
        #expect(process.terminationStatus == 0)
    }

    static func waitUntil(seconds: Double = 10, _ done: () -> Bool) async throws {
        let deadline = Date().addingTimeInterval(seconds)
        while !done(), Date() < deadline {
            try await Task.sleep(nanoseconds: 50_000_000)
        }
    }

    /// A segment's bed follows its own settings, else its group's: off stays off, an explicit 0
    /// stays a hard edge, and an unset fade takes the group's default (user, 2026-11-26).
    @Test func segmentBGMFollowsItsOwnSettingsElseTheGroups() {
        let group = ExportGroup(
            name: "1",
            ranges: [
                ExportRange(start: 0, end: 6, bgmMuted: true),
                ExportRange(start: 6, end: 12, bgmFadeIn: 0, bgmFadeOut: 0.8),
                ExportRange(start: 12, end: 18),
            ], bgmFadeSeconds: 0.35)
        let bed = ExportModel.bgmSegments(group)
        #expect(bed.count == 3)
        #expect(bed[0].muted)
        #expect(bed[0].gain == 0)
        #expect(bed[0].fadeIn == 0.35)
        #expect(!bed[1].muted)
        #expect(bed[1].fadeIn == 0)
        #expect(bed[1].fadeOut == 0.8)
        // The bed ran through the cut in front of the last segment, so it does not fade back in
        // there; only the export's own end fades it out (user, 2026-12-02).
        #expect(bed[0].fadeOut == 0)
        #expect(bed[2].fadeIn == 0)
        #expect(bed[2].fadeOut == 0.35)
    }

    /// A piece that carries the bed on from the piece before it, and into the one after it, gets
    /// no fade at either join: the bed is one stream across the whole join, which is what the
    /// group export cut off at every other segment (user, 2026-12-02).
    @Test func aPieceThatCarriesTheBedOnDoesNotFadeAtItsJoins() {
        let ranges = [ExportRange(start: 0, end: 2), ExportRange(start: 4, end: 6)]
        let continues = ExportModel.bgmSegments(
            ranges, groupFade: 0.35, playsBefore: true, playsAfter: true)
        #expect(continues.map(\.fadeIn) == [0, 0])
        #expect(continues.map(\.fadeOut) == [0, 0])
        let alone = ExportModel.bgmSegments(
            ranges, groupFade: 0.35, playsBefore: false, playsAfter: false)
        #expect(alone.map(\.fadeIn) == [0.35, 0])
        #expect(alone.map(\.fadeOut) == [0, 0.35])
        // A segment that silences the bed still gets its neighbours' fades.
        let silenced = ExportModel.bgmSegments(
            [ranges[0], ExportRange(start: 4, end: 6, bgmMuted: true)], groupFade: 0.35,
            playsBefore: true, playsAfter: false)
        #expect(silenced[0].fadeOut == 0.35)
    }
}
