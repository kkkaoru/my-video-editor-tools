import CoreGraphics
import Foundation
import SwiftUI
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptViewer

@MainActor
struct ClipImageSheetTests {
    /// An export of one range with an image, and captions opened on the same movie so the
    /// sheet's preview has a plan to place it in.
    private static func opened() async throws -> (
        fixture: CaptionPlanFixture, model: ExportModel, captions: CaptionsModel
    ) {
        let fixture = try CaptionPlanFixture()
        let model = ExportModel()
        model.open(fixture.movie)
        model.markStart(at: 0)
        model.markEnd(at: 1)
        let captions = CaptionsModel(checkEvery: .seconds(3600))
        captions.open(fixture.movie)
        await captions.loading?.value
        try model.register(image: testImage(), for: model.ranges[0])
        return (fixture, model, captions)
    }

    @Test func theSlidersMoveOneRangesImageAndShowItInThePlayer() async throws {
        let (fixture, model, captions) = try await Self.opened()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let image = try #require(model.image(for: model.ranges[0]))
        let sheet = ClipImageSheet(
            model: model, captions: captions, range: model.ranges[0], image: image)
        try sheet.inspect().vStack().callOnAppear()
        #expect(captions.previewImage != nil)
        #expect(captions.previewSlot != nil)

        // ViewInspector writes the slider's position in 0...1, so the values below are the
        // fraction of each slider's own range: 0.2...1.6, then -0.4...0.4 twice.
        try sheet.inspect().find(viewWithAccessibilityLabel: "大きさ").slider()
            .setValue((1.5 - 0.2) / 1.4)
        #expect(model.ranges[0].imageScale == 1.5)
        try sheet.inspect().find(viewWithAccessibilityLabel: "左右").slider().setValue(0.625)
        #expect(abs((model.ranges[0].imageOffsetX ?? 0) - 0.1) < 0.001)
        try sheet.inspect().find(viewWithAccessibilityLabel: "上下").slider().setValue(0.375)
        #expect(abs((model.ranges[0].imageOffsetY ?? 0) + 0.1) < 0.001)
        #expect(captions.previewImage != nil)

        try sheet.inspect().find(button: "中央・等倍に戻す").tap()
        #expect(model.ranges[0].imageScale == nil)
        #expect(model.ranges[0].imageOffsetX == nil)
        #expect(model.ranges[0].imageOffsetY == nil)
        #expect(model.ranges[0].imagePath != nil)
    }

    @Test func aRangeWithoutAnImageSaysSoAndStillCloses() async throws {
        let (fixture, model, captions) = try await Self.opened()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let sheet = ClipImageSheet(
            model: model, captions: captions, range: model.ranges[0], image: nil)
        try sheet.inspect().vStack().callOnAppear()
        #expect(captions.previewImage == nil)
        #expect(
            try sheet.inspect().find(text: "この区間に画像は登録されていません").string()
                == "この区間に画像は登録されていません")
        #expect(throws: Never.self) { try sheet.inspect().find(button: "閉じる") }
    }
}

@MainActor
struct ExportHighQualityRunTests {
    private static func checkout(_ script: String) throws -> URL {
        let root = try transcriptTestWorkRoot().appending(path: "high-quality-\(UUID().uuidString)")
        let bin = root.appending(path: ".venv/bin")
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        let python = bin.appending(path: "python")
        try script.write(to: python, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes(
            [.posixPermissions: 0o755], ofItemAtPath: python.path)
        return root
    }

    private static func movie(_ bytes: String = "original") throws -> URL {
        let folder = try transcriptTestWorkRoot().appending(
            path: "high-quality-movie-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let movie = folder.appending(path: "a.mp4")
        try Data(bytes.utf8).write(to: movie)
        return movie
    }

    /// `build` writes the staging picture beside the config; `verify`'s exit is `verifyStatus`.
    private static func script(verifyStatus: Int) -> String {
        """
        #!/bin/sh
        if [ "$4" = "build" ]; then
          printf 'upscaled' > "$(dirname "$5")/$(basename "$5" .upscale-config.json).upscaled.mp4"
          exit 0
        fi
        exit \(verifyStatus)
        """
    }

    @Test func aVerifiedHighQualityPictureReplacesTheMovieAndLeavesNoScaffolding() async throws {
        let movie = try Self.movie()
        let checkout = try Self.checkout(Self.script(verifyStatus: 0))
        let outcome = await ExportHighQuality.run(
            movie: movie, ranges: [], target: .auto, checkout: checkout)
        #expect(outcome == .applied)
        #expect(try String(contentsOf: movie, encoding: .utf8) == "upscaled")
        let left = try FileManager.default.contentsOfDirectory(
            atPath: movie.deletingLastPathComponent().path)
        #expect(left == ["a.mp4"])
    }

    @Test func aMovieAlreadyAtTheTargetSizeIsNotReportedAsAFailure() async throws {
        let movie = try Self.movie()
        // `build` writes only the receipt, the way `replay.export_upscale` answers a movie that
        // already holds the target's picture; there is no staging file to replace.
        let checkout = try Self.checkout(
            """
            #!/bin/sh
            if [ "$4" = "build" ]; then
              printf '{"upscaled": false, "reason": "already"}' > "$(dirname "$5")/$(basename "$5" .upscale-config.json).upscaled.mp4.upscale.json"
              exit 0
            fi
            exit 0
            """)
        let outcome = await ExportHighQuality.run(
            movie: movie, ranges: [], target: .mac, checkout: checkout)
        #expect(outcome == .alreadyAtTarget)
        #expect(try String(contentsOf: movie, encoding: .utf8) == "original")
        let left = try FileManager.default.contentsOfDirectory(
            atPath: movie.deletingLastPathComponent().path)
        #expect(left == ["a.mp4"])
    }

    @Test func aFailedBuildOrUnprovenReceiptKeepsTheMovieAsWritten() async throws {
        let movie = try Self.movie()
        let failing = try Self.checkout("#!/bin/sh\necho 'no gpu'\nexit 1\n")
        let built = await ExportHighQuality.run(
            movie: movie, ranges: [], target: .mac, checkout: failing)
        guard case .failed(let buildReason) = built else {
            Issue.record("the build failure was not reported: \(built)")
            return
        }
        #expect(buildReason.hasPrefix("高画質化できません"))
        #expect(buildReason.contains("no gpu"))
        #expect(try String(contentsOf: movie, encoding: .utf8) == "original")

        let unverified = try Self.checkout(Self.script(verifyStatus: 1))
        let checked = await ExportHighQuality.run(
            movie: movie, ranges: [], target: .colab, checkout: unverified)
        guard case .failed(let verifyReason) = checked else {
            Issue.record("the unproven receipt was not reported: \(checked)")
            return
        }
        #expect(verifyReason.hasPrefix("高画質化を確かめられません"))
        #expect(try String(contentsOf: movie, encoding: .utf8) == "original")
        let left = try FileManager.default.contentsOfDirectory(
            atPath: movie.deletingLastPathComponent().path)
        #expect(left == ["a.mp4"])
    }

    @Test func aConfigThatCannotBeWrittenStopsBeforeRunningAnything() async throws {
        let missing = try transcriptTestWorkRoot().appending(
            path: "high-quality-gone-\(UUID().uuidString)/a.mp4")
        let checkout = try Self.checkout(Self.script(verifyStatus: 0))
        let outcome = await ExportHighQuality.run(
            movie: missing, ranges: [], target: .auto, checkout: checkout)
        guard case .failed(let reason) = outcome else {
            Issue.record("the unwritable config was not reported: \(outcome)")
            return
        }
        #expect(reason.hasPrefix("高画質化の設定を書けません"))
    }

    /// The bug of 2026-11-23: the first piece's images were counted at rate 0, so a group
    /// exported from one movie carried no image at all.
    @Test func theFirstPiecesImagesAreCountedAtItsPlansRate() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let plan = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan
        #expect(ExportModel.standInRate(canvas: 0, plan: plan) == plan.rate)
        #expect(ExportModel.standInRate(canvas: 30, plan: plan) == 30)
        #expect(ExportModel.standInRate(canvas: 0, plan: nil) == 0)

        let name = try ClipImages.register(image: testImage(), start: 0, beside: fixture.movie)
        let range = ExportRange(start: 0, end: 1, imagePath: name)
        #expect(ExportModel.missingImages(ranges: [range], movie: fixture.movie).isEmpty)
        let drawn = ExportModel.registeredStandIns(
            ranges: [range], movie: fixture.movie, plan: plan, anchor: .center,
            rate: ExportModel.standInRate(canvas: 0, plan: plan))
        #expect(drawn.count == 1)
        #expect(
            ExportModel.missingImages(
                ranges: [ExportRange(start: 0, end: 1, imagePath: "clip-9ms.png")],
                movie: fixture.movie) == ["clip-9ms.png"])
    }

    @Test func aLeftoverHighQualityJobAndAnOrphanedBuilderAreNamed() throws {
        let folder = try transcriptTestWorkRoot().appending(
            path: "leftovers-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: folder) } }
        #expect(ExportHighQuality.leftovers(in: folder).isEmpty)
        for name in ["a.upscale-config.json", "a.upscaled-upscale", "a.upscaled.mp4.upscale.json"] {
            let target = folder.appending(path: name)
            if name.hasSuffix("-upscale") {
                try FileManager.default.createDirectory(
                    at: target, withIntermediateDirectories: true)
            } else {
                try Data().write(to: target)
            }
        }
        #expect(
            ExportHighQuality.leftovers(in: folder) == [
                "a.upscale-config.json", "a.upscaled-upscale", "a.upscaled.mp4.upscale.json",
            ])

        let listing = """
                1     1 /sbin/launchd
            22373     1 /Users/x/.venv/bin/python -B -m replay.export_upscale build /w/a.json
            12359     1 /Applications/TranscriptViewer.app/Contents/MacOS/TranscriptViewer
            """
        #expect(
            ExportHighQuality.orphaned(listing) == [
                "22373     1 /Users/x/.venv/bin/python -B -m replay.export_upscale build /w/a.json"
            ])
        #expect(
            ExportHighQuality.orphaned("  12359  900 python -m replay.export_upscale build x").isEmpty)
    }

    /// The bug the Viewer showed on 2026-11-23 ("高画質化を確かめられません: ... line 1013,
    /// in open"): `verify` was handed `<stem>.upscaled.mp4.json` while the builder writes
    /// `<stem>.upscaled.mp4.upscale.json`, so every upscale was thrown away unapplied.
    @Test func theReceiptIsTheNameTheBuilderWrites() {
        let movie = URL(fileURLWithPath: "/w/a.mp4")
        #expect(ExportHighQuality.staging(for: movie).lastPathComponent == "a.upscaled.mp4")
        #expect(
            ExportHighQuality.receipt(for: movie).lastPathComponent == "a.upscaled.mp4.upscale.json")
        #expect(
            ExportHighQuality.lastLine(of: "Traceback\n  File x\nFileNotFoundError: no")
                == "FileNotFoundError: no")
        #expect(ExportHighQuality.lastLine(of: "plain\n\n") == "plain")
    }
}
