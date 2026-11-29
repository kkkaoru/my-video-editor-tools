import CaptionRender
import CoreGraphics
import Foundation
import SwiftUI
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptViewer

/// The requests of 2026-11-23: a range's image is on screen from that range's first frame, and
/// each range can say when it shows and how it comes in.
struct ClipImageTimingTests {
    @Test func anUntouchedRangeShowsItsImageFromItsFirstFrame() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let plan = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan
        let name = try ClipImages.register(image: testImage(), start: 1, beside: fixture.movie)
        let ranges = [
            ExportRange(start: 0, end: 1),
            ExportRange(start: 1, end: 3, imagePath: name),
        ]
        let standIns = ExportModel.registeredStandIns(
            ranges: ranges, movie: fixture.movie, plan: plan, anchor: .center, rate: 30)
        let item = try #require(standIns.first)
        // The second range starts after the first range's 30 frames, and its image is there
        // from that frame on, with no fade.
        #expect(item.windows.map { [$0.start, $0.end] } == [[30, 90]])
        #expect(item.fadeSeconds == 0)
        #expect(item.animation == .none)
    }

    @Test func aRangeCanHoldItsImageBackAndTakeItAwayEarly() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let plan = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan
        let name = try ClipImages.register(image: testImage(), start: 0, beside: fixture.movie)
        let range = ExportRange(
            start: 0, end: 2, imagePath: name, imageStart: 0.5, imageEnd: 1.5)
        #expect(range.imageWindow.start == 0.5)
        #expect(range.imageWindow.end == 1.5)
        let standIns = ExportModel.registeredStandIns(
            ranges: [range], movie: fixture.movie, plan: plan, anchor: .center, rate: 10)
        #expect(try #require(standIns.first).windows.map { [$0.start, $0.end] } == [[5, 15]])
    }

    /// Two ranges holding the same picture are one picture on screen, so it has to run straight
    /// through the cut between them: the viewer names each registration after its own range, and
    /// comparing names faded the picture out and in again at the cut (user, 2026-11-24).
    @Test func theSamePictureRegisteredTwiceCarriesAcrossTheCut() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let plan = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan
        let image = testImage()
        let first = try ClipImages.register(image: image, start: 0, beside: fixture.movie)
        let second = try ClipImages.register(image: image, start: 2, beside: fixture.movie)
        #expect(first != second)
        #expect(
            ClipImages.digest(named: first, beside: fixture.movie)
                == ClipImages.digest(named: second, beside: fixture.movie))
        let ranges = [
            ExportRange(start: 0, end: 2, imagePath: first, imageExitAnimation: .fade),
            ExportRange(start: 2, end: 4, imagePath: second, imageEntryAnimation: .slide),
        ]
        let standIns = ExportModel.registeredStandIns(
            ranges: ranges, movie: fixture.movie, plan: plan, anchor: .center, rate: 30)
        // Adjacent windows, so no frame of either interval is left without the picture, and no
        // animation between them.
        #expect(
            standIns.map { $0.windows.map { [$0.start, $0.end] } } == [[[0, 60]], [[60, 120]]])
        #expect(standIns.allSatisfy { $0.animation == .none && $0.exitAnimation == .none })
    }

    /// The wrap snap moves a cut to a pause; every per-range setting has to come with it, and an
    /// image's window moves with its interval, or the picture is missing for the frames the snap
    /// added — the picture vanishing at 00:36 (user, 2026-11-24).
    @Test func theSnapMovesEachImagesWindowWithTheCut() throws {
        let ranges = [
            ExportRange(
                start: 1, end: 2, showsMarshmallow: true, transition: .fade, fadeSeconds: 0.4,
                imagePath: "clip-1000ms.png", imageScale: 1.2, imageOffsetY: 0.3,
                imageStart: 0.1, imageEnd: 0.8, imageEntryAnimation: .fade,
                imageExitAnimation: .slide)
        ]
        let moved = try #require(
            ExportModel.snapped(ranges, to: [CaptionExportRange(start: 0.9, end: 2.1)]).first)
        #expect(moved.start == 0.9)
        #expect(moved.end == 2.1)
        #expect(moved.imagePath == "clip-1000ms.png")
        #expect(moved.imageScale == 1.2)
        #expect(moved.imageOffsetY == 0.3)
        #expect(moved.imageEntryAnimation == .fade)
        #expect(moved.imageExitAnimation == .slide)
        #expect(moved.showsMarshmallow)
        #expect(moved.transition == .fade)
        #expect(moved.fadeSeconds == 0.4)
        #expect(abs(moved.imageWindow.start - 1.0) < 1e-9)
        #expect(abs(moved.imageWindow.end - 1.7) < 1e-9)
    }

    /// The renderer matches a window against the delivery frame it is writing, so a range late
    /// in a movie must open its image at that range's delivery frames: piece-relative windows
    /// drew no image at all (user, 2026-11-23).
    @Test func aLateRangeOpensItsImageAtItsOwnDeliveryFrames() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let plan = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan
        let name = try ClipImages.register(image: testImage(), start: 0, beside: fixture.movie)
        let ranges = [
            ExportRange(start: 0, end: 1),
            ExportRange(start: 203.9, end: 205, imagePath: name, imageStart: 0.5, imageEnd: 0.9),
        ]
        let standIns = ExportModel.registeredStandIns(
            ranges: ranges, movie: fixture.movie, plan: plan, anchor: .center, rate: 30)
        let item = try #require(standIns.first)
        // 203.9s is delivery frame 6117, and the image waits half a second and leaves after 0.9s.
        #expect(item.windows.map { [$0.start, $0.end] } == [[6132, 6144]])
    }

    @Test func aWindowThatEndsBeforeItStartsDrawsNothing() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let plan = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan
        let name = try ClipImages.register(image: testImage(), start: 0, beside: fixture.movie)
        let range = ExportRange(start: 0, end: 1, imagePath: name, imageStart: 0.9, imageEnd: 0.2)
        #expect(range.imageWindow.start == range.imageWindow.end)
        let standIns = ExportModel.registeredStandIns(
            ranges: [range], movie: fixture.movie, plan: plan, anchor: .center, rate: 30)
        #expect(standIns.isEmpty)
    }

    @Test func eachAnimationReachesTheRenderer() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let plan = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan
        let name = try ClipImages.register(image: testImage(), start: 0, beside: fixture.movie)
        func item(
            _ entry: ClipImageAnimation?, _ exit: ClipImageAnimation? = nil
        ) throws -> CaptionExportStandIn {
            try #require(
                ExportModel.registeredStandIns(
                    ranges: [
                        ExportRange(
                            start: 0, end: 1, imagePath: name,
                            imageEntryAnimation: entry, imageExitAnimation: exit)
                    ],
                    movie: fixture.movie, plan: plan, anchor: .center, rate: 30
                ).first)
        }
        let plain = try item(nil)
        #expect(plain.animation == .none)
        #expect(plain.exitAnimation == .none)
        #expect(plain.fadeSeconds == 0)
        for choice in ClipImageAnimation.allCases where choice != .none {
            let animated = try item(choice, choice)
            #expect(animated.animation.rawValue == choice.rawValue)
            #expect(animated.exitAnimation.rawValue == choice.rawValue)
            #expect(animated.animationSeconds == ClipImageAnimation.animationSeconds)
            #expect(animated.fadeSeconds == ClipImageAnimation.animationSeconds)
            // Either side can be animated on its own: the other stays as it is.
            #expect(try item(choice).exitAnimation == .none)
            #expect(try item(nil, choice).animation == .none)
        }
    }

    /// The request of 2026-11-23: an image the next range carries on with keeps its place, so it
    /// is drawn straight through the cut instead of fading out and back in.
    @Test func anImageCarriedIntoTheNextRangeIsNotAnimated() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let plan = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan
        let name = try ClipImages.register(image: testImage(), start: 0, beside: fixture.movie)
        // Another picture, not just another name: two names for the same pixels are one picture.
        let other = try ClipImages.register(
            image: testImage(width: 120), start: 1, beside: fixture.movie)
        #expect(other != name)
        func items(_ ranges: [ExportRange]) throws -> [CaptionExportStandIn] {
            ExportModel.registeredStandIns(
                ranges: ranges, movie: fixture.movie, plan: plan, anchor: .center, rate: 30)
        }
        let carried = try items([
            ExportRange(
                start: 0, end: 1, imagePath: name, imageEntryAnimation: .slide,
                imageExitAnimation: .fade),
            ExportRange(
                start: 1, end: 2, imagePath: name, imageEntryAnimation: .slide,
                imageExitAnimation: .fade),
        ])
        #expect(carried.count == 2)
        // Range 0's own entry plays, but nothing animates the cut: its exit and range 1's entry
        // are dropped, and range 1 keeps its own exit.
        #expect(carried[0].animation == .slide)
        #expect(carried[0].exitAnimation == .none)
        #expect(carried[1].animation == .none)
        #expect(carried[1].fadeSeconds == 0)
        #expect(carried[1].exitAnimation == .fade)
        // The windows meet exactly: 30 is the first range's last frame plus one.
        #expect(carried[0].windows.map { [$0.start, $0.end] } == [[0, 30]])
        #expect(carried[1].windows.map { [$0.start, $0.end] } == [[30, 60]])
        // The preview agrees, so scrubbing across the cut shows no jump.
        #expect(
            ExportModel.animations(
                [
                    ExportRange(start: 0, end: 1, imagePath: name, imageExitAnimation: .fade),
                    ExportRange(start: 1, end: 2, imagePath: name, imageEntryAnimation: .slide),
                ], at: 0
            ).exit == nil)

        // A different picture, a different place, or a gap in the window still animates.
        for (label, ranges) in [
            (
                "another picture",
                [
                    ExportRange(start: 0, end: 1, imagePath: name, imageExitAnimation: .fade),
                    ExportRange(start: 1, end: 2, imagePath: other, imageEntryAnimation: .slide),
                ]
            ),
            (
                "another place",
                [
                    ExportRange(
                        start: 0, end: 1, imagePath: name, imageScale: 0.5,
                        imageExitAnimation: .fade),
                    ExportRange(
                        start: 1, end: 2, imagePath: name, imageScale: 0.8,
                        imageEntryAnimation: .slide),
                ]
            ),
            (
                "a gap",
                [
                    ExportRange(
                        start: 0, end: 1, imagePath: name, imageEnd: 0.5,
                        imageExitAnimation: .fade),
                    ExportRange(
                        start: 1, end: 2, imagePath: name, imageStart: 0.25,
                        imageEntryAnimation: .slide),
                ]
            ),
        ] {
            let animations = ExportModel.animations(ranges, at: 0)
            #expect(animations.exit == .fade, "\(label) dropped the exit animation")
            #expect(ExportModel.animations(ranges, at: 1).entry == .slide, "\(label)")
            let standIns = try items(ranges)
            #expect(standIns[0].exitAnimation == .fade, "\(label)")
            #expect(standIns[1].animation == .slide, "\(label)")
        }
    }

    @Test func theTimingAndAnimationSurviveTheSavedGroups() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let name = try ClipImages.register(image: testImage(), start: 0, beside: fixture.movie)
        let group = ExportGroup(
            name: "区間",
            ranges: [
                ExportRange(
                    start: 0, end: 2, imagePath: name, imageStart: 0.4, imageEnd: 1.6,
                    imageEntryAnimation: .slide, imageExitAnimation: .fade)
            ])
        LoopClipFiles.saveGroups([group], for: fixture.movie)
        let saved = LoopClipFiles.savedGroups(of: fixture.movie)
        let range = try #require(saved.first?.ranges.first)
        #expect(range.imageStart == 0.4)
        #expect(range.imageEnd == 1.6)
        #expect(range.imageEntryAnimation == .slide)
        #expect(range.imageExitAnimation == .fade)
    }

    @Test func thePreviewMovesWithTheAnimationAndStopsOutsideTheWindow() {
        let slot = CGRect(x: 100, y: 100, width: 200, height: 100)
        let range = ExportRange(
            start: 2, end: 4, imageStart: 0.5, imageEnd: 1.0, imageEntryAnimation: .slide)
        let start = ExportModel.animated(slot, range: range, at: range.imageWindow.start)
        let end = ExportModel.animated(slot, range: range, at: range.imageWindow.end)
        #expect(start.minX < slot.minX)
        #expect(abs(end.minX - slot.minX) < 0.5)
        #expect(range.imageWindow.start == 2.5)
        #expect(range.imageWindow.end == 3.0)
        // A zoom starts smaller and reaches its own size.
        let zoom = ExportRange(start: 0, end: 1, imageEntryAnimation: .scale)
        let small = ExportModel.animated(slot, range: zoom, at: 0)
        let full = ExportModel.animated(slot, range: zoom, at: 1)
        #expect(small.width < slot.width)
        #expect(abs(full.width - slot.width) < 0.5)
        // No animation leaves the slot where it is.
        #expect(ExportModel.animated(slot, range: ExportRange(start: 0, end: 1), at: 0) == slot)
        // The exit animation runs the other way, on the window's last frames.
        let leaving = ExportRange(start: 0, end: 2, imageExitAnimation: .slide)
        let last = ExportModel.animated(slot, range: leaving, at: leaving.imageWindow.end - 0.01)
        #expect(last.minX > slot.minX)
        #expect(ExportModel.animated(slot, range: leaving, at: 0.5) == slot)
    }

    @MainActor
    @Test func theSubWindowOffersTheTimingAndTheAnimation() async throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = ExportModel()
        model.open(fixture.movie)
        model.markStart(at: 0)
        model.markEnd(at: 2)
        try model.register(image: testImage(), for: model.ranges[0])
        let captions = CaptionsModel(checkEvery: .seconds(3600))
        captions.open(fixture.movie)
        await captions.loading?.value
        let image = try #require(model.image(for: model.ranges[0]))
        let sheet = ClipImageSheet(
            model: model, captions: captions, range: model.ranges[0], image: image)
        let inspected = try sheet.inspect()
        for label in ["開始", "終了", "入り", "出"] {
            #expect(
                (try? inspected.find(viewWithAccessibilityLabel: label)) != nil,
                "no \(label) control")
        }
        try inspected.find(viewWithAccessibilityLabel: "開始").slider().setValue(0.25)
        #expect(model.ranges[0].imageStart == 0.5)
        // Either side is chosen on its own (user, 2026-11-23): two separate controls, each
        // writing its own field.
        let pickers = inspected.findAll(ViewType.Picker.self)
        #expect(pickers.count == 2)
        try pickers[1].select(value: ClipImageAnimation.slide)
        #expect(model.ranges[0].imageExitAnimation == .slide)
        #expect(model.ranges[0].imageEntryAnimation == nil)
    }

    /// The curves the sheet offers (user, 2026-11-29): six families in three directions, each
    /// starting at nothing, ending whole, never going backwards and shaped like its name.
    @Test func everyEasingCurveStartsAndEndsAndBendsItsNamedWay() {
        #expect(ClipImageEasing.allCases.count == 19)
        for easing in ClipImageEasing.allCases {
            #expect(abs(easing.eased(0)) < 1e-9, "\(easing.rawValue) does not start at 0")
            #expect(abs(easing.eased(1) - 1) < 1e-9, "\(easing.rawValue) does not end at 1")
            var previous = 0.0
            for step in 0...100 {
                let value = easing.eased(Double(step) / 100)
                #expect(value >= previous - 1e-9, "\(easing.rawValue) went backwards")
                previous = value
            }
        }
        // Spot values, so a family that is really another one fails.
        #expect(abs(ClipImageEasing.quadIn.eased(0.5) - 0.25) < 1e-9)
        #expect(abs(ClipImageEasing.cubicIn.eased(0.5) - 0.125) < 1e-9)
        #expect(abs(ClipImageEasing.quartIn.eased(0.5) - 0.0625) < 1e-9)
        #expect(abs(ClipImageEasing.quintIn.eased(0.5) - 0.03125) < 1e-9)
        #expect(abs(ClipImageEasing.sineIn.eased(0.5) - (1 - cos(.pi / 4))) < 1e-9)
        #expect(abs(ClipImageEasing.expoIn.eased(0.5) - 0.03125) < 1e-9)
        #expect(abs(ClipImageEasing.quadOut.eased(0.5) - 0.75) < 1e-9)
        // Each direction is on its own side of the straight ramp, and the in-out curves cross it
        // exactly in the middle.
        for easing in ClipImageEasing.allCases {
            let middle = easing.eased(0.5)
            if easing.rawValue.hasSuffix("InOut") {
                #expect(abs(middle - 0.5) < 1e-9, "\(easing.rawValue) is not symmetric")
            } else if easing.rawValue.hasSuffix("In") {
                #expect(middle < 0.5, "\(easing.rawValue) is not an ease-in")
            } else if easing.rawValue.hasSuffix("Out") {
                #expect(middle > 0.5, "\(easing.rawValue) is not an ease-out")
            }
        }
    }

    /// The request of 2026-11-29: each cut section keeps its own animation type, duration and
    /// curve beside the movie, and a clip that chose none of them still reads as it did.
    @Test func animationDurationAndEasingSurviveTheSidecar() throws {
        let folder = try transcriptTestWorkRoot()
            .appending(path: "image-easing-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: folder) } }
        let movie = folder.appending(path: "2026-01-01_00-00-00_JST_own-review.mp4")
        try Data("movie".utf8).write(to: movie)
        let group = ExportGroup(
            name: "1",
            items: [
                .range(
                    ExportRange(
                        start: 0, end: 2, imagePath: "a.png", imageEntryAnimation: .slide,
                        imageExitAnimation: .scale, imageEntrySeconds: 1.2,
                        imageExitSeconds: 0.8, imageEntryEasing: .cubicIn,
                        imageExitEasing: .expoOut)),
                .range(ExportRange(start: 2, end: 4)),
            ])
        LoopClipFiles.saveGroups([group], for: movie)
        let saved = LoopClipFiles.savedGroups(of: movie)
        let first = try #require(saved.first?.items.first?.range)
        #expect(first.imageEntryAnimation == .slide)
        #expect(first.imageExitAnimation == .scale)
        #expect(first.imageEntrySeconds == 1.2)
        #expect(first.imageExitSeconds == 0.8)
        #expect(first.imageEntryEasing == .cubicIn)
        #expect(first.imageExitEasing == .expoOut)
        // The second range chose nothing, so it keeps the shared default on both edges.
        let second = try #require(saved.first?.items.last?.range)
        #expect(second.imageEntrySeconds == nil)
        #expect(second.imageEntryEasing == nil)
        #expect(second.entrySeconds == ClipImageAnimation.animationSeconds)
        #expect(second.entryEasing == .linear)
    }

    /// The player draws the animation the clip chose, so scrubbing shows the same timing and
    /// curve the export burns (user, 2026-11-29).
    @Test func thePreviewFollowsTheChosenDurationAndCurve() {
        let slot = CGRect(x: 0, y: 0, width: 100, height: 100)
        func left(_ range: ExportRange, at seconds: Double) -> Double {
            ExportModel.animated(slot, range: range, at: seconds).minX
        }
        // The default 0.3 s ramp has settled by 0.4 s; a 1.2 s ramp is still on its way.
        let quick = ExportRange(start: 0, end: 2, imageEntryAnimation: .slide)
        let slow = ExportRange(
            start: 0, end: 2, imageEntryAnimation: .slide, imageEntrySeconds: 1.2)
        #expect(abs(left(quick, at: 0.4) - slot.minX) < 1e-9)
        #expect(left(slow, at: 0.4) < slot.minX)
        // A curve bends that ramp: at a quarter of the way an ease-in has moved less than the
        // straight ramp and an ease-out more.
        let linear = ExportRange(
            start: 0, end: 2, imageEntryAnimation: .slide, imageEntrySeconds: 1.2)
        let easedIn = ExportRange(
            start: 0, end: 2, imageEntryAnimation: .slide, imageEntrySeconds: 1.2,
            imageEntryEasing: .quintIn)
        let easedOut = ExportRange(
            start: 0, end: 2, imageEntryAnimation: .slide, imageEntrySeconds: 1.2,
            imageEntryEasing: .quintOut)
        #expect(left(easedIn, at: 0.3) < left(linear, at: 0.3))
        #expect(left(easedOut, at: 0.3) > left(linear, at: 0.3))
        // Both ends land in place, whichever curve is chosen.
        for easing in ClipImageEasing.allCases {
            let range = ExportRange(
                start: 0, end: 2, imageEntryAnimation: .slide, imageEntrySeconds: 1.2,
                imageEntryEasing: easing)
            #expect(abs(left(range, at: 1.2) - slot.minX) < 1e-9)
        }
    }

    /// The renderer is handed the range's own length and curve for each edge.
    @Test func theRendererGetsTheChosenSecondsAndCurve() throws {
        let fixture = try CaptionPlanFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let plan = try #require(try DeliveryCaptions.load(movie: fixture.movie)).plan
        let name = try ClipImages.register(image: testImage(), start: 0, beside: fixture.movie)
        let item = try #require(
            ExportModel.registeredStandIns(
                ranges: [
                    ExportRange(
                        start: 0, end: 2, imagePath: name, imageEntryAnimation: .slide,
                        imageExitAnimation: .scale, imageEntrySeconds: 1.1,
                        imageExitSeconds: 0.6, imageEntryEasing: .quartOut,
                        imageExitEasing: .sineInOut)
                ],
                movie: fixture.movie, plan: plan, anchor: .center, rate: 30
            ).first)
        #expect(item.animationSeconds == 1.1)
        #expect(item.exitSeconds == 0.6)
        #expect(item.easing == .quartOut)
        #expect(item.exitEasing == .sineInOut)
        #expect(item.fadeSeconds == 1.1)
    }
}
