import Foundation

/// `--self-check-cut-handles`: the cut-section handles' retime, the full-size transparent layer
/// that once took the mouse from them, and playback stopping at the gaps. Measured without a
/// window and without a mouse, so the check runs on a machine whose screen is busy
/// (user, 2026-12-02).
extension SelfCheck {
    @MainActor
    static func cutHandleCheck() -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        func report(_ name: String, _ ok: Bool, _ detail: String) {
            if !ok { failures += 1 }
            print("self-check-cut-handles \(ok ? "PASS" : "FAIL") \(name) \(detail)")
        }
        // A handle's drag ends in one shared retime: it moves that edge and clamps it inside the
        // section, the movie, and the cuts' total length.
        let model = ExportModel()
        model.ranges = [ExportRange(start: 0, end: 4)]
        if let id = model.ranges.first?.id {
            model.setRangeEdge(id, isStart: true, to: 1)
            let movedStart = model.ranges.first?.start ?? -1
            model.setRangeEdge(id, isStart: false, to: 2)
            let movedEnd = model.ranges.first?.end ?? -1
            report(
                "crop-handle-retime", movedStart == 1 && movedEnd == 2,
                "start=\(movedStart) end=\(movedEnd)")
        } else {
            report("crop-handle-retime", false, "no range to move")
        }
        // A section's end is bounded by the movie, not by the cuts' total length: a 60-second cut
        // inside a 600-second movie keeps an end dragged to 300 s. Bounded by the total (60 s)
        // the end landed 0.05 s after the section's start — the reported symptom
        // (user, 2026-11-29).
        let long = ExportModel()
        long.ranges = [ExportRange(start: 100, end: 160)]
        if let id = long.ranges.first?.id {
            long.setRangeEdge(id, isStart: false, to: 300, limit: 600)
            let end = long.ranges.first?.end ?? -1
            let start = long.ranges.first?.start ?? -1
            report(
                "crop-handle-end-limit", abs(end - 300) < 1e-9,
                "start=\(start) end=\(end) movie=600 cutsTotal=\(long.duration)")
        } else {
            report("crop-handle-end-limit", false, "no range to move")
        }
        // A transparent layer over the waveform takes the drags before the handles see them, and
        // the handles must end in the shared retime rather than a private copy of it.
        let source = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .appending(path: "CropWaveformView.swift")
        let text = (try? String(contentsOf: source, encoding: .utf8)) ?? ""
        report(
            "crop-handle-layer",
            !text.isEmpty && !text.contains("Color.clear") && text.contains("model.setRangeEdge("),
            "file=\(source.lastPathComponent) bytes=\(text.count)")
        // A drag reported at the edge's own canvas X reproduces that edge, while the same drag in
        // the handle's 6-point space (x≈3) collapses it onto the section's start — the reported
        // symptom (user, 2026-12-02).
        let width: CGFloat = 800
        let end = 3.0
        let endX = CropWaveformView.x(
            ofFraction: end / 4, width: width, windowStart: 0, span: 1)
        let fromCanvas =
            CropWaveformView.fraction(atX: endX, width: width, windowStart: 0, span: 1) * 4
        let fromHandle =
            CropWaveformView.fraction(atX: 3, width: width, windowStart: 0, span: 1) * 4
        report(
            "crop-handle-canvas-map",
            abs(fromCanvas - end) < 1e-9 && fromHandle < 1.0,
            "canvas=\(fromCanvas) handleLocal=\(fromHandle)")
        // Both trim handles must receive their drag in the canvas's named space; one that falls
        // back to the default local space reports x≈0 and snaps its edge to the start.
        func occurrences(_ needle: String) -> Int {
            text.components(separatedBy: needle).count - 1
        }
        let definitions = occurrences(".coordinateSpace(.named(Self.canvasSpace))")
        let handleDrags = occurrences("coordinateSpace: .named(Self.canvasSpace)")
        report(
            "crop-handle-coordinate-space",
            definitions == 1 && handleDrags == 2,
            "definitions=\(definitions) handleDrags=\(handleDrags)")
        gapStopChecks(report: report)
        print("self-check-cut-handles \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }
}
