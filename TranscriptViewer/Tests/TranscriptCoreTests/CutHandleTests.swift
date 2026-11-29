import Foundation
import Testing

@testable import TranscriptViewer

/// The cut-section handles: the retime a handle's drag makes, and the transparent layer that once
/// took the mouse from them. Both are measured without a window or a mouse (user, 2026-12-02).
@MainActor
struct CutHandleTests {
    @Test func aHandleMovesItsEdgeAndKeepsTheSectionLongEnough() {
        func model(start: Double = 0, end: Double = 4) -> ExportModel {
            let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
            model.ranges = [ExportRange(start: start, end: end)]
            return model
        }
        let start = model()
        guard let startID = start.ranges.first?.id else {
            Issue.record("no range to move")
            return
        }
        start.setRangeEdge(startID, isStart: true, to: 1)
        #expect(start.ranges.first?.start == 1)
        // A handle cannot leave the movie or cross the other one.
        start.setRangeEdge(startID, isStart: true, to: -5)
        #expect(start.ranges.first?.start == 0)
        start.setRangeEdge(startID, isStart: true, to: 9)
        #expect(abs((start.ranges.first?.start ?? 0) - 3.95) < 0.001)
        let end = model()
        guard let endID = end.ranges.first?.id else {
            Issue.record("no range to move")
            return
        }
        end.setRangeEdge(endID, isStart: false, to: 2)
        #expect(end.ranges.first?.end == 2)
        // The end is bounded by the movie, not by the cuts' total length: a 60-second cut inside
        // a 600-second movie keeps an end dragged to 300 s, where bounding it by the total (60 s)
        // pinned the end 0.05 s after its own start (user, 2026-11-29).
        let clamped = model(start: 100, end: 160)
        guard let clampedID = clamped.ranges.first?.id else {
            Issue.record("no range to move")
            return
        }
        clamped.setRangeEdge(clampedID, isStart: false, to: 300, limit: 600)
        #expect(clamped.ranges.first?.end == 300)
        // The movie's end is the limit, and the section keeps a twentieth of a second.
        clamped.setRangeEdge(clampedID, isStart: false, to: 1_000, limit: 600)
        #expect(clamped.ranges.first?.end == 600)
        clamped.setRangeEdge(clampedID, isStart: false, to: -5, limit: 600)
        #expect(abs((clamped.ranges.first?.end ?? 0) - 100.05) < 0.001)
    }

    /// A full-size transparent layer over the waveform swallows the handle drags; the file that
    /// draws the handles must not have one (user, 2026-12-02: the handles stopped moving).
    @Test func theWaveformHasNoFullSizeTransparentLayer() throws {
        let source = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appending(path: "Sources/TranscriptViewer/CropWaveformView.swift")
        let text = try String(contentsOf: source, encoding: .utf8)
        #expect(!text.contains("Color.clear"))
        // The handles end in the one shared retime, not in a private copy of it.
        #expect(text.contains("model.setRangeEdge("))
    }
}
