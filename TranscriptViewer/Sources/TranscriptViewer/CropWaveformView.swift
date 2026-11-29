import AppKit
import SwiftUI
import TranscriptCore

/// The waveform canvas's frame in window coordinates, recorded as it lays out: SwiftUI publishes
/// neither the canvas nor its trim handles to the accessibility tree, so a check that aims a real
/// mouse at a handle needs it (user, 2026-12-02).
@MainActor
enum WaveformGeometry {
    static var canvasFrame: CGRect = .zero
}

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
    /// A ⌥-drag scrub of the playhead: the mouse moves the picture, one pixel at a time, and the
    /// window's zoom decides how fine that pixel is (user, 2026-11-29).
    var onScrub: (Double) -> Void = { _ in }

    @State private var draggedNew: ClosedRange<Double>?
    @State private var activeHandle: HandleDrag?
    /// The mark being dragged, and where the mouse has it now, before the group is saved.
    @State private var draggedSound: (id: UUID, seconds: Double)?
    /// Library titles by track id, so a mark reads as the sound a person picked.
    @State private var soundTitles: [String: String] = [:]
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
                // The zoom slider lives in this header, not between the waveform and the panel's
                // first row where it was intrusive: dragging it is still how the magnification
                // is set (user, 2026-12-02).
                Slider(value: zoomSliderValue, in: 0...1)
                    .frame(width: 120)
                    .accessibilityLabel("波形の拡大率")
                    .help("波形の拡大率をドラッグで変えます")
                Button {
                    adjustZoom(by: 1 / 1.5)
                } label: {
                    Image(systemName: "minus.magnifyingglass")
                }
                .buttonStyle(.borderless)
                .disabled(model.waveformZoom <= 1.01)
                .help("波形を縮小します")
                .accessibilityLabel("波形を縮小")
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
                .overlay { soundMarks }
            timeAxis
            if model.waveformZoom > 1.01 {
                // Buttons instead of a slider: the sliders here sat between the waveform and the
                // panel's first row and read as noise (user, 2026-12-01).
                HStack(spacing: 6) {
                    Button {
                        pan(by: -1)
                    } label: {
                        Image(systemName: "chevron.left")
                    }
                    .buttonStyle(.borderless)
                    .help("波形の表示位置を前に戻します")
                    .accessibilityLabel("波形の表示位置を前に戻す")
                    Text(
                        "\(Self.axisLabel(visibleStartSeconds, span: visibleDurationSeconds))–\(Self.axisLabel(visibleEndSeconds, span: visibleDurationSeconds))"
                    )
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
                    Spacer(minLength: 0)
                    Button {
                        pan(by: 1)
                    } label: {
                        Image(systemName: "chevron.right")
                    }
                    .buttonStyle(.borderless)
                    .help("波形の表示位置を先に進めます")
                    .accessibilityLabel("波形の表示位置を先に進める")
                }
            }
        }
        .onAppear { requestVisibleWindow() }
        .task {
            guard soundTitles.isEmpty,
                let root = SELibrary.root(near: Bundle.main.bundleURL)
            else { return }
            soundTitles = Dictionary(
                uniqueKeysWithValues: SELibrary.load(in: root).sounds.map { ($0.id, $0.title) })
        }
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

    /// Moves the visible window by one window width, so panning needs no slider.
    private func pan(by direction: Double) {
        let span = visibleSpan
        model.waveformWindowStart = min(
            max(model.waveformWindowStart + direction * span, 0), max(0, 1 - span))
    }

    /// Where a second sits in the visible window.
    private func xPosition(seconds: Double, width: CGFloat) -> CGFloat {
        guard visibleDurationSeconds > 0 else { return 0 }
        return CGFloat((seconds - visibleStartSeconds) / visibleDurationSeconds) * width
    }

    /// The second at a point of the visible window.
    private func seconds(atX x: CGFloat, width: CGFloat) -> Double {
        let fraction = min(max(Double(x / max(width, 1)), 0), 1)
        return visibleStartSeconds + fraction * visibleDurationSeconds
    }

    /// The selected group's registered sounds, where they play. A library sound dropped here is
    /// registered at that second, and dragging a mark retimes it (user, 2026-12-01).
    private var soundMarks: some View {
        GeometryReader { geometry in
            let width = max(geometry.size.width, 1)
            ZStack(alignment: .topLeading) {
                ForEach(model.groupSounds) { sound in
                    mark(sound, width: width)
                }
            }
        }
        .accessibilityLabel("効果音の印。ライブラリからドロップで登録、ドラッグで位置を変えます")
    }

    private func mark(_ sound: GroupSound, width: CGFloat) -> some View {
        let shown = draggedSound?.id == sound.id ? (draggedSound?.seconds ?? sound.at) : sound.at
        let x = xPosition(seconds: shown, width: width)
        let title = soundTitles[sound.track] ?? sound.track
        return VStack(spacing: 0) {
            Text(title)
                .font(.caption2)
                .lineLimit(1)
                .padding(.horizontal, 3)
                .background(.background.opacity(0.92))
                .clipShape(RoundedRectangle(cornerRadius: 3))
            Rectangle()
                .fill(Color.orange)
                .frame(width: 2, height: 24)
        }
        .frame(width: 88)
        .offset(x: min(max(x - 44, 0), max(width - 88, 0)))
        .gesture(
            DragGesture()
                .onChanged { value in
                    draggedSound = (
                        sound.id, seconds(atX: x + value.translation.width, width: width)
                    )
                }
                .onEnded { _ in
                    if let draggedSound, draggedSound.id == sound.id {
                        model.setGroupSoundAt(draggedSound.seconds, sound: sound.id)
                    }
                    draggedSound = nil
                }
        )
        .accessibilityLabel(
            "登録済み効果音 \(title) \(String(format: "%.2f", shown))秒（ドラッグで移動）")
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

    private var zoomSliderValue: Binding<Double> {
        Binding(
            get: { Self.zoomSliderValue(model.waveformZoom) },
            set: { setZoom(Self.zoomFromSlider($0)) })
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
                    ForEach(model.groupSounds) { sound in
                        let fraction = sound.at / duration
                        if fraction >= model.waveformWindowStart
                            && fraction <= model.waveformWindowStart + visibleSpan
                        {
                            Rectangle()
                                .fill(Color.orange)
                                .frame(width: 2, height: height)
                                .offset(x: xForFraction(fraction, width: width))
                                .accessibilityLabel(
                                    "効果音 \(String(format: "%.2f", sound.at))秒")
                        }
                    }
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
            .coordinateSpace(.named(Self.canvasSpace))
            .contentShape(Rectangle())
            .onGeometryChange(for: CGRect.self) { proxy in
                proxy.frame(in: .global)
            } action: { frame in
                WaveformGeometry.canvasFrame = frame
            }
            // The drop target is the canvas itself. A full-size transparent layer on top of it
            // took the mouse from the start/end handles and made them undraggable (user,
            // 2026-12-02).
            .dropDestination(for: String.self) { ids, location in
                guard duration > 0, let id = ids.first else { return false }
                model.addGroupSound(id, at: secondsForX(location.x, width: width))
                return true
            }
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
            // ⌥-drag scrubs the playhead instead of adding a range, so the current position is
            // placed by the mouse at whatever the zoom shows (user, 2026-11-29).
            .simultaneousGesture(
                DragGesture(minimumDistance: 0)
                    .modifiers(.option)
                    .onChanged { value in
                        guard duration > 0 else { return }
                        onScrub(
                            WaveformScrub.seconds(
                                x: value.location.x, width: width,
                                windowStart: model.waveformWindowStart, span: visibleSpan,
                                duration: duration))
                    }
            )
            // The 効果音 tab places the armed sound at the clicked source second, on the group,
            // not inside a cut interval (user, 2026-11-30).
            .simultaneousGesture(
                SpatialTapGesture().onEnded { value in
                    guard model.groupAudioTab == .se, duration > 0 else { return }
                    model.placeArmedSound(
                        at: fractionForX(value.location.x, width: width) * duration)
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
                                DragGesture(
                                    minimumDistance: 1,
                                    coordinateSpace: .named(Self.canvasSpace)
                                )
                                .onChanged { value in
                                    activeHandle = HandleDrag(rangeID: range.id, isStart: true)
                                    model.setRangeEdge(
                                        range.id, isStart: true,
                                        to: secondsForX(value.location.x, width: width))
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
                                DragGesture(
                                    minimumDistance: 1,
                                    coordinateSpace: .named(Self.canvasSpace)
                                )
                                .onChanged { value in
                                    activeHandle = HandleDrag(rangeID: range.id, isStart: false)
                                    model.setRangeEdge(
                                        range.id, isStart: false,
                                        to: secondsForX(value.location.x, width: width),
                                        limit: duration)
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

    /// The canvas's coordinate space. A trim handle is 6 points wide, so a drag reported in the
    /// handle's own space is always x≈0 and every drag collapsed that edge onto the section's
    /// start (user, 2026-12-02).
    static let canvasSpace = "cropWaveformCanvas"

    static func x(ofFraction fraction: Double, width: CGFloat, windowStart: Double, span: Double)
        -> CGFloat
    {
        CGFloat((fraction - windowStart) / max(span, 1e-6)) * width
    }

    static func fraction(atX x: CGFloat, width: CGFloat, windowStart: Double, span: Double)
        -> Double
    {
        let local = min(max(Double(x / max(width, 1)), 0), 1)
        return min(max(windowStart + local * span, 0), 1)
    }

    private func xForFraction(_ fraction: Double, width: CGFloat) -> CGFloat {
        Self.x(
            ofFraction: fraction, width: width,
            windowStart: model.waveformWindowStart, span: visibleSpan)
    }

    private func fractionForX(_ x: CGFloat, width: CGFloat) -> Double {
        Self.fraction(
            atX: x, width: width, windowStart: model.waveformWindowStart, span: visibleSpan)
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
