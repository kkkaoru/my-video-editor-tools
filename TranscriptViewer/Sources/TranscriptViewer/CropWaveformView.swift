import AppKit
import SwiftUI
import TranscriptCore

/// High-resolution bipolar audio waveform (peak min/max + RMS envelope) with an X-axis time
/// ruler, zoom/pan controls for granular inspection, drag-to-add ranges, and draggable start/end
/// trim handles. Clicking does not seek; granularity and ranges are controlled by user input.
struct CropWaveformView: View {
    /// The measured columns asked for: two per point of the window at its widest, so a zoomed
    /// window keeps the detail it measured (user, 2026-11-20: twice the old 1,200).
    static let waveformColumns = 2_400
    let levels: [Double]?
    let windowWaveform: (movie: URL, start: Double, end: Double, bins: [BGMLevel.WaveformBin])?
    let duration: Double
    let currentSeconds: Double
    @Bindable var model: ExportModel
    var onRequestWindow: (Double, Double, Int) -> Void = { _, _, _ in }

    @State private var draggedNew: ClosedRange<Double>?
    @State private var activeHandle: HandleDrag?
    /// Follows the playhead while it plays; off pins the window where the user put it.
    @AppStorage("TranscriptViewer.waveformFollowsPlayhead") private var followsPlayhead = true

    private struct HandleDrag {
        let rangeID: UUID
        let isStart: Bool
    }

    private var visibleSpan: Double {
        1.0 / max(model.waveformZoom, 1.0)
    }

    private var visibleStartSeconds: Double {
        model.waveformWindowStart * max(duration, 0)
    }

    private var visibleDurationSeconds: Double {
        visibleSpan * max(duration, 0)
    }

    private var visibleEndSeconds: Double {
        visibleStartSeconds + visibleDurationSeconds
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                Text("音声波形")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Toggle("再生位置に追従", isOn: $followsPlayhead)
                    .toggleStyle(.checkbox)
                    .font(.caption)
                    .help("再生に合わせて波形を自動でスクロールします。切ると表示位置を固定します")
                    .accessibilityLabel("再生位置に追従")
                Spacer()
                Button {
                    adjustZoom(by: 1 / 1.5)
                } label: {
                    Image(systemName: "minus.magnifyingglass")
                }
                .buttonStyle(.borderless)
                .disabled(model.waveformZoom <= 1.01)
                .help("波形を縮小します")
                .accessibilityLabel("波形を縮小")
                // Logarithmic: 1x to 1024x across the slider, so every doubling is a step of
                // its own and a fine adjustment is possible at any zoom.
                Slider(
                    value: Binding(
                        get: { Self.zoomSliderValue(model.waveformZoom) },
                        set: { setZoom(Self.zoomFromSlider($0)) }
                    ),
                    in: 0...1
                )
                .frame(width: 120)
                .help("拡大率（1x〜1024x）を対数で変えます。拡大しても波形は消えません")
                .accessibilityLabel("波形の拡大倍率")
                Button {
                    adjustZoom(by: 1.5)
                } label: {
                    Image(systemName: "plus.magnifyingglass")
                }
                .buttonStyle(.borderless)
                .disabled(model.waveformZoom >= ExportModel.maximumWaveformZoom - 0.1)
                .help("波形を拡大します")
                .accessibilityLabel("波形を拡大")
                Text(String(format: "%.1fx", model.waveformZoom))
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.secondary)
                    .frame(width: 64, alignment: .trailing)
            }
            waveformCanvas
                .frame(height: 64)
            timeAxis
            if model.waveformZoom > 1.01 {
                HStack(spacing: 6) {
                    Text(Self.axisLabel(visibleStartSeconds, span: visibleDurationSeconds))
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(.secondary)
                    Slider(
                        value: $model.waveformWindowStart,
                        in: 0...max(0.0001, 1.0 - visibleSpan)
                    )
                    .accessibilityLabel("波形の表示位置")
                    Text(Self.axisLabel(visibleEndSeconds, span: visibleDurationSeconds))
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
            }
        }
        .onAppear { requestVisibleWindow() }
        .onChange(of: duration) { _, _ in requestVisibleWindow() }
        .onChange(of: model.waveformZoom) { _, _ in requestVisibleWindow() }
        .onChange(of: model.waveformWindowStart) { _, _ in requestVisibleWindow() }
        .onChange(of: currentSeconds) { _, seconds in
            guard followsPlayhead, duration > 0 else { return }
            // Scroll only when the playhead nears the window's edge: re-centring every frame
            // re-measured the window 30 times a second and made the picture jump.
            model.followWaveform(on: seconds / duration)
        }
        .onChange(of: followsPlayhead) { _, following in
            guard following, duration > 0 else { return }
            model.centerWaveform(on: currentSeconds / duration)
        }
    }

    private func requestVisibleWindow() {
        guard duration > 0 else { return }
        onRequestWindow(visibleStartSeconds, visibleEndSeconds, Self.waveformColumns)
    }

    /// Whether measured bins cover the window now shown, within one of its columns: they are
    /// drawn wherever they lie, so a small offset is fine and only a real gap asks for a new
    /// measurement.
    static func showsWindow(
        _ measured: (start: Double, end: Double), start: Double, end: Double, span: Double
    ) -> Bool {
        let tolerance = max(1e-9, span / Double(Self.waveformColumns))
        return measured.start <= start + tolerance && measured.end >= end - tolerance
    }

    /// The zoom slider's position (0...1) for `zoom`: logarithmic, so every step multiplies the
    /// magnification by the same factor and 1x–1024x stays adjustable throughout.
    static func zoomSliderValue(_ zoom: Double) -> Double {
        let top = ExportModel.maximumWaveformZoom
        return log(min(max(zoom, 1), top)) / log(top)
    }

    /// The magnification at the slider's position (0...1).
    static func zoomFromSlider(_ value: Double) -> Double {
        pow(ExportModel.maximumWaveformZoom, min(max(value, 0), 1))
    }

    private var waveformCanvas: some View {
        GeometryReader { geometry in
            let width = max(geometry.size.width, 1)
            let height = geometry.size.height
            let bins = max(levels?.count ?? 0, VolumeDensityData.binCount(duration))
            let values = VolumeDensityData.volume(levels: levels, bins: bins)
            ZStack(alignment: .leading) {
                Canvas { context, size in
                    let bg = Path(roundedRect: CGRect(origin: .zero, size: size), cornerRadius: 6)
                    context.fill(bg, with: .color(.secondary.opacity(0.16)))
                    let midY = size.height / 2
                    // Center zero line
                    context.fill(
                        Path(CGRect(x: 0, y: midY - 0.5, width: size.width, height: 1)),
                        with: .color(.secondary.opacity(0.25)))
                    guard duration > 0 else { return }

                    // Measured bins are drawn wherever they lie in time, so a window that
                    // moved on (following the playhead) keeps showing measured audio instead
                    // of alternating with the coarse per-second levels (user, 2026-11-18).
                    if let detailed = windowWaveform, !detailed.bins.isEmpty {
                        drawDetailedBins(
                            detailed.bins, start: detailed.start, end: detailed.end,
                            in: context, size: size)
                    } else if !values.isEmpty {
                        drawFallbackLevels(values, in: context, size: size)
                    }
                }
                ForEach(model.ranges) { range in
                    rangeOverlay(range, width: width, height: height)
                }
                if let draggedNew {
                    let x0 = xForFraction(draggedNew.lowerBound, width: width)
                    let x1 = xForFraction(draggedNew.upperBound, width: width)
                    Rectangle()
                        .fill(Color.accentColor.opacity(0.3))
                        .frame(width: max(2, x1 - x0), height: height)
                        .offset(x: x0)
                }
                if duration > 0 {
                    let headFraction = currentSeconds / duration
                    if headFraction >= model.waveformWindowStart
                        && headFraction <= model.waveformWindowStart + visibleSpan
                    {
                        Rectangle()
                            .fill(.primary)
                            .frame(width: 2, height: height)
                            .offset(x: xForFraction(headFraction, width: width))
                    }
                }
            }
            .contentShape(Rectangle())
            .background {
                WaveformPanCatcher { points in
                    pan(by: points, width: width)
                }
            }
            .gesture(
                MagnificationGesture()
                    .onChanged { scale in
                        let target = model.waveformZoom * Double(scale)
                        setZoom(target)
                    }
            )
            .gesture(
                DragGesture(minimumDistance: 3)
                    .onChanged { value in
                        guard duration > 0, activeHandle == nil else { return }
                        let f0 = fractionForX(value.startLocation.x, width: width)
                        let f1 = fractionForX(value.location.x, width: width)
                        draggedNew = min(f0, f1)...max(f0, f1)
                    }
                    .onEnded { value in
                        guard duration > 0, activeHandle == nil else {
                            draggedNew = nil
                            return
                        }
                        let f0 = fractionForX(value.startLocation.x, width: width)
                        let f1 = fractionForX(value.location.x, width: width)
                        let start = min(f0, f1) * duration
                        let end = max(f0, f1) * duration
                        draggedNew = nil
                        if end - start >= 0.05 {
                            model.ranges.append(ExportRange(start: start, end: end))
                            model.saveGroups()
                        }
                    }
            )
        }
    }

    /// Measured bins drawn where they lie in time: `[start, end]` is the audio they cover, so
    /// bins measured for a window that has since moved stay in place instead of vanishing.
    private func drawDetailedBins(
        _ bins: [BGMLevel.WaveformBin], start: Double, end: Double,
        in context: GraphicsContext, size: CGSize
    ) {
        let span = visibleDurationSeconds
        guard span > 0, end > start, !bins.isEmpty else { return }
        let midY = size.height / 2
        let halfH = max(4, (size.height - 8) / 2)
        let width = size.width
        let count = Double(bins.count)
        for (index, bin) in bins.enumerated() {
            let from = start + (end - start) * Double(index) / count
            let to = start + (end - start) * Double(index + 1) / count
            guard to > visibleStartSeconds, from < visibleEndSeconds else { continue }
            let left = max(0, (from - visibleStartSeconds) / span) * width
            let right = min(1, (to - visibleStartSeconds) / span) * width
            let x = CGFloat(left)
            let w = max(CGFloat(right - left), 0.5)
            let minVal = bin.min
            let maxVal = bin.max
            let maxRMS = bin.rms
            // Peak envelope (bipolar)
            let topPeak = midY - CGFloat(min(max(maxVal, 0), 1)) * halfH
            let bottomPeak = midY - CGFloat(max(min(minVal, 0), -1)) * halfH
            let peakH = max(1, bottomPeak - topPeak)
            context.fill(
                Path(CGRect(x: x, y: topPeak, width: w, height: peakH)),
                with: .color(.teal.opacity(0.38)))
            // RMS core (symmetric)
            let rmsH = max(1, CGFloat(min(max(maxRMS, 0), 1)) * halfH * 2)
            context.fill(
                Path(CGRect(x: x, y: midY - rmsH / 2, width: w, height: rmsH)),
                with: .color(.teal.opacity(0.9)))
        }
    }

    private func drawFallbackLevels(_ values: [Double], in context: GraphicsContext, size: CGSize) {
        let firstBin = max(
            0, Int((model.waveformWindowStart * Double(values.count)).rounded(.down)))
        let lastBin = min(
            values.count,
            Int(((model.waveformWindowStart + visibleSpan) * Double(values.count)).rounded(.up)))
        let visibleBins = max(1, lastBin - firstBin)
        let columns = min(visibleBins, max(1, Int(size.width)))
        let step = size.width / CGFloat(columns)
        for col in 0..<columns {
            let lo = firstBin + col * visibleBins / columns
            let hi = min(values.count, max(lo + 1, firstBin + (col + 1) * visibleBins / columns))
            var peak = 0.0
            for i in lo..<hi { peak = max(peak, values[i]) }
            guard peak > 0 else { continue }
            let barH = max(2, CGFloat(peak) * (size.height - 8))
            let y = (size.height - barH) / 2
            context.fill(
                Path(
                    CGRect(x: CGFloat(col) * step, y: y, width: max(step - 0.5, 0.5), height: barH)),
                with: .color(.teal.opacity(0.75)))
        }
    }

    private var timeAxis: some View {
        let ticks = Self.axisTicks(start: visibleStartSeconds, end: visibleEndSeconds)
        return HStack(spacing: 0) {
            ForEach(ticks.indices, id: \.self) { index in
                Text(Self.axisLabel(ticks[index], span: visibleDurationSeconds))
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
                if index < ticks.count - 1 {
                    Spacer(minLength: 4)
                }
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("音声波形の時間軸")
    }

    /// Evenly spaced timestamps across `[start, end]` for the X-axis ruler.
    static func axisTicks(start: Double, end: Double, count: Int = 5) -> [Double] {
        guard count >= 2, end > start else { return [max(0, start)] }
        let span = end - start
        return (0..<count).map { index in
            start + span * Double(index) / Double(count - 1)
        }
    }

    /// Formats a tick timestamp with millisecond precision when zoomed into a short span.
    static func axisLabel(_ seconds: Double, span: Double) -> String {
        span < 60 ? PlaybackClock.label(seconds) : PlaybackClock.shortLabel(seconds)
    }

    @ViewBuilder
    private func rangeOverlay(_ range: ExportRange, width: CGFloat, height: CGFloat) -> some View {
        if duration > 0 {
            let f0 = range.start / duration
            let f1 = range.end / duration
            let visEnd = model.waveformWindowStart + visibleSpan
            if f1 > model.waveformWindowStart && f0 < visEnd {
                let x0 = max(0, xForFraction(f0, width: width))
                let x1 = min(width, xForFraction(f1, width: width))
                let barWidth = max(4, x1 - x0)
                ZStack(alignment: .leading) {
                    Rectangle()
                        .fill(Color.accentColor.opacity(0.25))
                        .frame(width: barWidth, height: height)
                        .offset(x: x0)
                    // Start trim handle
                    if f0 >= model.waveformWindowStart && f0 <= visEnd {
                        Rectangle()
                            .fill(Color.accentColor)
                            .frame(width: 6, height: height)
                            .offset(x: max(0, x0 - 3))
                            .gesture(
                                DragGesture(minimumDistance: 1)
                                    .onChanged { value in
                                        activeHandle = HandleDrag(rangeID: range.id, isStart: true)
                                        let sec = secondsForX(value.location.x, width: width)
                                        if let idx = model.ranges.firstIndex(where: {
                                            $0.id == range.id
                                        }) {
                                            model.ranges[idx].start = min(
                                                max(0, sec), model.ranges[idx].end - 0.05)
                                        }
                                    }
                                    .onEnded { _ in
                                        activeHandle = nil
                                        model.saveGroups()
                                    }
                            )
                    }
                    // End trim handle
                    if f1 >= model.waveformWindowStart && f1 <= visEnd {
                        Rectangle()
                            .fill(Color.accentColor)
                            .frame(width: 6, height: height)
                            .offset(x: min(width - 6, x1 - 3))
                            .gesture(
                                DragGesture(minimumDistance: 1)
                                    .onChanged { value in
                                        activeHandle = HandleDrag(rangeID: range.id, isStart: false)
                                        let sec = secondsForX(value.location.x, width: width)
                                        if let idx = model.ranges.firstIndex(where: {
                                            $0.id == range.id
                                        }) {
                                            model.ranges[idx].end = max(
                                                min(duration, sec), model.ranges[idx].start + 0.05)
                                        }
                                    }
                                    .onEnded { _ in
                                        activeHandle = nil
                                        model.saveGroups()
                                    }
                            )
                    }
                }
            }
        }
    }

    private func xForFraction(_ fraction: Double, width: CGFloat) -> CGFloat {
        CGFloat((fraction - model.waveformWindowStart) / max(visibleSpan, 1e-6)) * width
    }

    private func fractionForX(_ x: CGFloat, width: CGFloat) -> Double {
        let local = min(max(Double(x / max(width, 1)), 0), 1)
        return min(max(model.waveformWindowStart + local * visibleSpan, 0), 1)
    }

    private func secondsForX(_ x: CGFloat, width: CGFloat) -> Double {
        fractionForX(x, width: width) * max(duration, 0)
    }

    /// A rightward scroll or swipe slides the waveform right, revealing earlier audio.
    private func pan(by points: CGFloat, width: CGFloat) -> Bool {
        guard model.waveformZoom > 1.01, width > 1 else { return false }
        let fraction = -Double(points) / Double(width) * visibleSpan
        model.panWaveform(by: fraction)
        return true
    }

    private func adjustZoom(by multiplier: Double) {
        setZoom(model.waveformZoom * multiplier)
    }

    private func setZoom(_ target: Double) {
        let anchor =
            duration > 0
            ? min(
                max(
                    (currentSeconds / duration - model.waveformWindowStart)
                        / max(visibleSpan, 1e-6), 0), 1)
            : 0.5
        model.zoomWaveform(to: target, anchorFraction: anchor)
    }
}

/// Horizontal scroll and swipe over the waveform, without taking its drag-to-select clicks.
private struct WaveformPanCatcher: NSViewRepresentable {
    var onPan: (CGFloat) -> Bool

    func makeNSView(context _: Context) -> WaveformPanView {
        let view = WaveformPanView()
        view.onPan = onPan
        return view
    }

    func updateNSView(_ view: WaveformPanView, context _: Context) {
        view.onPan = onPan
    }
}

private final class WaveformPanView: NSView {
    var onPan: ((CGFloat) -> Bool)?
    private var monitor: Any?

    override func hitTest(_: NSPoint) -> NSView? { nil }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        stop()
        guard window != nil else { return }
        monitor = NSEvent.addLocalMonitorForEvents(matching: [.scrollWheel, .swipe]) {
            [weak self] event in
            let type = event.type
            let scrollingX = event.scrollingDeltaX
            let scrollingY = event.scrollingDeltaY
            let swipeX = event.deltaX
            let location = event.locationInWindow
            let windowNumber = event.windowNumber
            let consumed = MainActor.assumeIsolated {
                self?.consume(
                    type: type, scrollingX: scrollingX, scrollingY: scrollingY, swipeX: swipeX,
                    location: location, windowNumber: windowNumber) ?? false
            }
            return consumed ? nil : event
        }
    }

    override func removeFromSuperview() {
        stop()
        super.removeFromSuperview()
    }

    private func stop() {
        guard let monitor else { return }
        NSEvent.removeMonitor(monitor)
        self.monitor = nil
    }

    private func consume(
        type: NSEvent.EventType, scrollingX: CGFloat, scrollingY: CGFloat, swipeX: CGFloat,
        location: NSPoint, windowNumber: Int
    ) -> Bool {
        guard self.window?.windowNumber == windowNumber,
            bounds.contains(convert(location, from: nil))
        else { return false }
        let points = type == .swipe ? swipeX * bounds.width * 0.5 : scrollingX
        guard type == .swipe || abs(points) > abs(scrollingY) else { return false }
        return onPan?(points) == true
    }
}
