import CoreGraphics
import Foundation
import Testing
import TranscriptCore

@testable import TranscriptViewer

/// A plain image of `width`x`height` to register.
func testImage(width: Int = 200, height: Int = 100) -> CGImage {
    let space = CGColorSpaceCreateDeviceRGB()
    let context = CGContext(
        data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
        space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    context.setFillColor(CGColor(red: 0.2, green: 0.4, blue: 0.9, alpha: 1))
    context.fill(CGRect(x: 0, y: 0, width: width, height: height))
    return context.makeImage()!
}

@MainActor
struct ClipImageRegistrationTests {
    /// A movie file to sit the images beside (nothing reads its picture).
    private static func movieFolder() throws -> URL {
        let folder = try transcriptTestWorkRoot().appending(
            path: "clip-images-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        return folder.appending(path: "synthetic.mp4")
    }

    @Test func anImageIsNamedByItsRangesStart() {
        #expect(ClipImages.name(start: 12.3456) == "clip-12346ms.png")
        #expect(ClipImages.name(start: 0) == "clip-0ms.png")
    }

    @Test func registeringARangeWritesOneImageAndReplacingItKeepsOne() throws {
        let movie = try Self.movieFolder()
        let name = try ClipImages.register(image: testImage(), start: 1.5, beside: movie)
        #expect(name == "clip-1500ms.png")
        #expect(ClipImages.image(named: name, beside: movie)?.width == 200)
        #expect(
            try ClipImages.register(image: testImage(width: 320), start: 1.5, beside: movie)
                == name)
        #expect(ClipImages.image(named: name, beside: movie)?.width == 320)
        let written = try FileManager.default.contentsOfDirectory(
            atPath: ClipImages.folder(beside: movie).path)
        #expect(written == [name])
        #expect(ClipImages.image(named: "clip-9ms.png", beside: movie) == nil)
    }

    @Test func eachRangeOfOneMovieHasItsOwnImage() throws {
        let movie = try Self.movieFolder()
        let first = try ClipImages.register(image: testImage(), start: 0, beside: movie)
        let second = try ClipImages.register(image: testImage(width: 80), start: 4, beside: movie)
        #expect(first != second)
        #expect(ClipImages.image(named: first, beside: movie)?.width == 200)
        #expect(ClipImages.image(named: second, beside: movie)?.width == 80)
    }

    @Test func theInitialSlotIsTheMiddleOfTheFrame() {
        let slot = CaptionStandIn.imageSlot(
            width: 1920, height: 1080, imageWidth: 200, imageHeight: 100)
        #expect(abs(slot.midX - 960) < 1)
        #expect(abs(slot.midY - 540) < 1)
        #expect(slot.width > slot.height)
    }

    @Test func theAnchorMovesTheImageAndTheScaleAndOffsetAdjustIt() {
        let left = CaptionStandIn.imageSlot(
            width: 1920, height: 1080, imageWidth: 200, imageHeight: 100, anchor: .left)
        #expect(left.midX < 960)
        #expect(abs(left.midY - 540) < 1)
        let topRight = CaptionStandIn.imageSlot(
            width: 1920, height: 1080, imageWidth: 200, imageHeight: 100, anchor: .topRight)
        #expect(topRight.midX > 960)
        #expect(topRight.midY < 540)
        let centred = CaptionStandIn.imageSlot(
            width: 1920, height: 1080, imageWidth: 200, imageHeight: 100)
        let bigger = CaptionStandIn.imageSlot(
            width: 1920, height: 1080, imageWidth: 200, imageHeight: 100, scale: 1.5)
        #expect(abs(bigger.width - centred.width * 1.5) < 1)
        let nudged = CaptionStandIn.imageSlot(
            width: 1920, height: 1080, imageWidth: 200, imageHeight: 100,
            offsetX: 0.1, offsetY: -0.05)
        #expect(abs(nudged.midX - (960 + 192)) < 1)
        #expect(abs(nudged.midY - (540 - 54)) < 1)
    }

    @Test func theTwoPickersNameEveryCorner() {
        for horizontal in CaptionStandIn.Anchor.Horizontal.allCases {
            #expect(!horizontal.label.isEmpty)
            for vertical in CaptionStandIn.Anchor.Vertical.allCases {
                let anchor = CaptionStandIn.Anchor(horizontal: horizontal, vertical: vertical)
                #expect(anchor.horizontal == horizontal)
                #expect(anchor.vertical == vertical)
            }
        }
        #expect(CaptionStandIn.Anchor(horizontal: .center, vertical: .center) == .center)
        #expect(CaptionStandIn.Anchor(horizontal: .left, vertical: .bottom) == .bottomLeft)
    }

    @Test func aRangeRegistersItsOwnImageAndTheExportDrawsItCentred() throws {
        let fixture = try CaptionPlanFixture()
        let model = ExportModel()
        model.open(fixture.movie)
        model.markStart(at: 0)
        model.markEnd(at: 1)
        model.markStart(at: 2)
        model.markEnd(at: 3)
        guard let first = model.ranges.first, model.ranges.count == 2 else {
            Issue.record("the two ranges did not join the export")
            return
        }
        #expect(model.image(for: first) == nil)
        try model.register(image: testImage(), for: first)
        #expect(model.image(for: model.ranges[0])?.width == 200)
        #expect(model.image(for: model.ranges[1]) == nil)
        #expect(model.ranges[0].imagePath == ClipImages.name(start: first.start))
        #expect(
            model.imageSlot(for: model.ranges[0], image: testImage(), plan: nil, anchor: .center)
                == nil)
        let scaled = model.ranges[0]
        var bigger = scaled
        bigger.imageScale = 1.5
        model.update(bigger)
        #expect(model.ranges[0].imageScale == 1.5)
        model.clearImage(for: model.ranges[0])
        #expect(model.image(for: model.ranges[0]) == nil)
        #expect(model.ranges.count == 2)
    }

    @Test func theGroupCarriesTheAnchorAndDefaultsToTheCentre() throws {
        let fixture = try CaptionPlanFixture()
        let model = ExportModel()
        model.open(fixture.movie)
        #expect(model.imageAnchor == .center)
        model.imageAnchor = .topLeft
        #expect(model.groups[model.selectedGroupIndex].imageAnchor == .topLeft)
        model.addGroup()
        #expect(model.imageAnchor == .center)
        model.imageAnchor = .bottom
        model.selectGroup(at: 0)
        #expect(model.imageAnchor == .topLeft)
        model.selectGroup(at: 1)
        #expect(model.imageAnchor == .bottom)
    }

    @Test func theExportTogglesStartOnAndCanBeTurnedOff() {
        let model = ExportModel()
        #expect(model.includesCaptions)
        #expect(model.includesBGM)
        #expect(model.highQuality)
        #expect(model.qualityTarget == .auto)
        model.includesCaptions = false
        model.includesBGM = false
        model.highQuality = false
        #expect(!model.includesCaptions)
        #expect(!model.includesBGM)
        #expect(!model.highQuality)
    }

    @Test func theQualityTargetsAskTheirOwnMachines() {
        #expect(QualityTarget.allCases.map(\.label) == ["自動", "Mac", "my-win", "Google Colab"])
        #expect(QualityTarget.auto.backends == nil)
        #expect(QualityTarget.mac.backends == ["mac"])
        #expect(QualityTarget.myWin.backends == ["my-win", "mac"])
        #expect(QualityTarget.colab.backends == ["colab", "mac"])
    }

    @Test func theQualityConfigNamesItsRangesAndBackends() {
        let movie = URL(fileURLWithPath: "/movies/a.mp4")
        let output = URL(fileURLWithPath: "/movies/a.upscaled.mp4")
        let auto = ExportHighQuality.config(
            movie: movie, output: output, ranges: [30, 30], target: .auto)
        #expect(auto["shortEdge"] as? Int == 1080)
        #expect(auto["version"] as? Int == 1)
        #expect(auto["ranges"] as? [Int] == [30, 30])
        #expect(auto["backends"] == nil)
        let mac = ExportHighQuality.config(
            movie: movie, output: output, ranges: [30, 30], target: .mac)
        #expect(mac["backends"] as? [String] == ["mac"])
        let single = ExportHighQuality.config(
            movie: movie, output: output, ranges: [60], target: .myWin)
        #expect(single["ranges"] == nil)
        #expect(single["backends"] as? [String] == ["my-win", "mac"])
    }

    @Test func onlyARangeWithAnImageReachesTheExportOnItsOwnFrames() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let plan = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan
        let name = try ClipImages.register(image: testImage(), start: 0, beside: fixture.movie)
        let ranges = [
            ExportRange(start: 0, end: 1, imagePath: name),
            ExportRange(start: 1, end: 3),
        ]
        let standIns = ExportModel.registeredStandIns(
            ranges: ranges, movie: fixture.movie, plan: plan, anchor: .center, rate: 30)
        #expect(standIns.count == 1)
        let item = try #require(standIns.first)
        #expect(item.image.width == 200)
        // The first range is 30 frames long, so only those frames draw it.
        #expect(item.windows.map { [$0.start, $0.end] } == [[0, 30]])
        #expect(abs(item.slot.midX - Double(plan.width) / 2) < 0.5)
        #expect(abs(item.slot.midY - Double(plan.height) / 2) < 0.5)
        #expect(
            ExportModel.registeredStandIns(
                ranges: ranges, movie: fixture.movie, plan: nil, anchor: .center, rate: 30
            ).isEmpty)
    }

    @Test func theRangeFramesAddUpOrAreLeftOut() {
        #expect(ExportHighQuality.rangeFrames(durations: [1, 1], rate: 30, frames: 60) == [30, 30])
        #expect(
            ExportHighQuality.rangeFrames(durations: [1.5, 1.5], rate: 30, frames: 91) == [45, 46])
        #expect(ExportHighQuality.rangeFrames(durations: [1, 1], rate: 30, frames: 40) == [])
        #expect(ExportHighQuality.rangeFrames(durations: [], rate: 30, frames: 60) == [])
        #expect(ExportHighQuality.rangeFrames(durations: [1], rate: 0, frames: 60) == [])
    }

    /// The receipt is the staging name plus `.upscale.json`, which is what `build` writes; a
    /// `.json` receipt made `verify` fail on a path nobody created (user, 2026-11-23).
    @Test func theQualityPictureStagesBesideTheMovieAndIsNamedForIt() {
        let movie = URL(fileURLWithPath: "/movies/a.mp4")
        #expect(ExportHighQuality.staging(for: movie).lastPathComponent == "a.upscaled.mp4")
        #expect(
            ExportHighQuality.receipt(for: movie).lastPathComponent == "a.upscaled.mp4.upscale.json")
    }
}
