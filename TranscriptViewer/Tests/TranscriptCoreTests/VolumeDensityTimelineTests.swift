import AppKit
import SwiftUI
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptViewer

struct VolumeDensityDataTests {
    static func cue(_ start: Double, _ end: Double, _ text: String) -> TranscriptCue {
        TranscriptCue(
            id: Int(start * 1000), startSeconds: start, endSeconds: end, startLabel: "",
            endLabel: "", text: text)
    }

    @Test func binsAreOnePerSecondAndBounded() {
        #expect(VolumeDensityData.binCount(0) == 0)
        #expect(VolumeDensityData.binCount(-1) == 0)
        #expect(VolumeDensityData.binCount(.nan) == 0)
        #expect(VolumeDensityData.binCount(1) == 1)
        #expect(VolumeDensityData.binCount(2.2) == 3)
        #expect(VolumeDensityData.binCount(1e9) == VolumeDensityData.maximumBins)
    }

    @Test func volumeNormalisesEveryStoredLevelAndHoldsTheLast() {
        #expect(VolumeDensityData.volume(levels: nil, bins: 3).isEmpty)
        #expect(VolumeDensityData.volume(levels: [], bins: 3).isEmpty)
        #expect(VolumeDensityData.volume(levels: [-60, -30, 0], bins: 3) == [0, 0.5, 1])
        #expect(VolumeDensityData.volume(levels: [.nan], bins: 1) == [0])
        let thirds = [2.0 / 3, 2.0 / 3, 2.0 / 3]
        #expect(VolumeDensityData.volume(levels: [-20], bins: 3) == thirds)
        #expect(VolumeDensityData.volume(levels: [0], bins: 0).isEmpty)
    }

    @Test func densitySpreadsEachCuesCharactersOverItsOwnSpanAndScalesToThePeak() {
        let cues = [
            Self.cue(0, 2, "abcd"),
            Self.cue(2.5, 3.5, "efghij"),
        ]
        let density = VolumeDensityData.density(cues: cues, duration: 4, bins: 4)
        #expect(density.count == 4)
        #expect(abs(density[0] - 2.0 / 3) < 1e-9)
        #expect(abs(density[1] - 2.0 / 3) < 1e-9)
        #expect(abs(density[2] - 1) < 1e-9)
        #expect(abs(density[3] - 1) < 1e-9)
    }

    @Test func densityDrawsNothingWithoutUsableCues() {
        let none = VolumeDensityData.density(cues: [], duration: 2, bins: 2)
        #expect(none == [0, 0])
        let noDuration = VolumeDensityData.density(
            cues: [Self.cue(0, 1, "a")], duration: 0, bins: 2)
        #expect(noDuration.isEmpty)
        let outside = VolumeDensityData.density(cues: [Self.cue(5, 6, "a")], duration: 2, bins: 2)
        #expect(outside == [0, 0])
        let empty = VolumeDensityData.density(cues: [Self.cue(1, 1, "a")], duration: 2, bins: 2)
        #expect(empty == [0, 0])
    }

    @Test func aClickMapsInsideTheBarAreaOnly() {
        #expect(VolumeDensityData.fraction(atX: 50, width: 158, labelWidth: 58) == 0)
        #expect(VolumeDensityData.fraction(atX: 108, width: 158, labelWidth: 58) == 0.5)
        #expect(VolumeDensityData.fraction(atX: 300, width: 158, labelWidth: 58) == 1)
        #expect(VolumeDensityData.fraction(atX: 100, width: 40, labelWidth: 58) == 0)
    }
}

@MainActor
struct VolumeDensityTimelineViewTests {
    static func cue(_ start: Double, _ end: Double, _ text: String) -> TranscriptCue {
        TranscriptCue(
            id: Int(start * 1000), startSeconds: start, endSeconds: end, startLabel: "",
            endLabel: "", text: text)
    }

    /// The view rendered with its 重ねる/分ける choice kept in a store of the test's own.
    static func render(_ view: VolumeDensityTimeline, separate: Bool, height: CGFloat) throws
        -> NSBitmapImageRep
    {
        let store = try #require(UserDefaults(suiteName: "VolumeDensityTimelineTests-\(separate)"))
        store.set(separate, forKey: "TranscriptViewer.volumeDensitySeparate")
        defer { store.removePersistentDomain(forName: "VolumeDensityTimelineTests-\(separate)") }
        let renderer = ImageRenderer(
            content: view.frame(width: 320, height: height).defaultAppStorage(store)
                .environment(\.colorScheme, .light))
        renderer.scale = 1
        return NSBitmapImageRep(cgImage: try #require(renderer.cgImage))
    }

    static let view = VolumeDensityTimeline(
        levels: [-10, -30, -50], cues: [cue(0, 3, "あいうえお")], duration: 3, currentSeconds: 1.5
    ) { _ in }

    /// Red over blue: teal bars are bluer than red, orange ones redder.
    static func warm(_ bitmap: NSBitmapImageRep, _ x: Int, _ y: Int) throws -> Bool {
        let colour = try #require(bitmap.colorAt(x: x, y: y)?.usingColorSpace(.sRGB))
        return colour.redComponent > colour.blueComponent
    }

    @Test func drawsBothSeriesInOneBandBesideTheSwitchAndSeeksInsideIt() throws {
        var seeks: [Double] = []
        let view = VolumeDensityTimeline(
            levels: [-10, -30, -50], cues: [Self.cue(0, 3, "あいうえお")], duration: 3,
            currentSeconds: 1.5
        ) { seeks.append($0) }
        let bitmap = try Self.render(
            view, separate: false, height: VolumeDensityTimeline.bandHeight)
        #expect(bitmap.pixelsHigh == 20)
        // The speech (full height) is drawn over the volume in the one band.
        #expect(try Self.warm(bitmap, 310, 10))
        #expect(try view.inspect().findAll(ViewType.GeometryReader.self).count == 2)
        #expect(
            try view.inspect().find(ViewType.Picker.self).labelView().text().string()
                == "音量と文字認識の表示")
        let pointer = try view.inspect()
            .find(viewWithAccessibilityIdentifier: "volume-density-pointer")
        try pointer.gesture(SpatialTapGesture.self).callOnEnded(
            value: SpatialTapGesture.Value(location: CGPoint(x: 0, y: 10)))
        #expect(seeks == [0])  // the band's left edge is the start, not the switch's
    }

    @Test func drawsOneBandEachWhenSeparated() throws {
        let bitmap = try Self.render(
            Self.view, separate: true, height: 2 * VolumeDensityTimeline.laneHeight + 2)
        #expect(bitmap.pixelsHigh == 26)
        #expect(try !Self.warm(bitmap, 230, 10))  // volume on top
        #expect(try Self.warm(bitmap, 310, 24))  // speech below
    }

    @Test func drawsNothingWithoutVolumeOrSpeech() throws {
        let view = VolumeDensityTimeline(
            levels: nil, cues: [], duration: 10, currentSeconds: 0
        ) { _ in }
        #expect(try view.inspect().findAll(ViewType.GeometryReader.self).isEmpty)
    }
}
