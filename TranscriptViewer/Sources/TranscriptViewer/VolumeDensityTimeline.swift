import SwiftUI
import TranscriptCore

/// The bars behind the volume/speech-density chart: one value per second, 0...1.
enum VolumeDensityData {
    /// Quieter seconds draw as nothing; this is the floor of the volume lane.
    static let volumeFloorDB = -60.0
    /// A very long stream still draws a bounded number of bins.
    static let maximumBins = 20_000

    /// One bin per second, capped: the chart's horizontal resolution.
    static func binCount(_ duration: Double) -> Int {
        guard duration.isFinite, duration > 0 else { return 0 }
        return min(maximumBins, max(1, Int(duration.rounded(.up))))
    }

    /// The video's stored per-second levels (dBFS), as heights 0...1; [] when none are stored.
    static func volume(levels: [Double]?, bins: Int) -> [Double] {
        guard let levels, !levels.isEmpty, bins > 0 else { return [] }
        return (0..<bins).map { index in
            let level = levels[min(index, levels.count - 1)]
            guard level.isFinite else { return 0 }
            return min(max((level - volumeFloorDB) / -volumeFloorDB, 0), 1)
        }
    }

    /// Speech characters per bin, spread over each cue's own span and scaled to the peak.
    static func density(cues: [TranscriptCue], duration: Double, bins: Int) -> [Double] {
        guard bins > 0, duration.isFinite, duration > 0 else { return [] }
        var characters = [Double](repeating: 0, count: bins)
        for cue in cues {
            let start = min(max(cue.startSeconds, 0), duration)
            let end = min(max(cue.endSeconds, start), duration)
            guard end > start else { continue }
            let count = Double(max(1, cue.text.count))
            let first = min(bins - 1, Int(start))
            let last = min(bins - 1, Int((end - 1e-9).rounded(.down)))
            guard first <= last else { continue }
            for bin in first...last {
                let from = max(start, Double(bin))
                let to = min(end, Double(bin + 1))
                if to > from { characters[bin] += count * (to - from) / (end - start) }
            }
        }
        guard let peak = characters.max(), peak > 0 else { return characters }
        return characters.map { $0 / peak }
    }

    /// Where a click at `x` in a `width`-wide chart lies, 0...1 of the bar area.
    static func fraction(atX x: CGFloat, width: CGFloat, labelWidth: CGFloat) -> Double {
        let bars = width - labelWidth
        guard bars > 0 else { return 0 }
        return min(max((x - labelWidth) / bars, 0), 1)
    }
}

/// The video's volume and speech-recognition density over time, drawn where the removed
/// "タイムライン" heading was (user, 2026-11-11): one band with both by default, or one band
/// each, chosen on its left (user, 2026-11-12). A click seeks; the amount of text per second
/// is the density the excitement estimate reads.
struct VolumeDensityTimeline: View {
    let levels: [Double]?
    let cues: [TranscriptCue]
    let duration: Double
    let currentSeconds: Double
    let seek: (Double) -> Void
    @AppStorage("TranscriptViewer.volumeDensitySeparate") var separate = false

    static let bandHeight: CGFloat = 20
    static let laneHeight: CGFloat = 12

    @ViewBuilder var body: some View {
        let bins = VolumeDensityData.binCount(duration)
        let volume = VolumeDensityData.volume(levels: levels, bins: bins)
        let density = VolumeDensityData.density(cues: cues, duration: duration, bins: bins)
        if volume.isEmpty && density.allSatisfy({ $0 <= 0 }) {
            EmptyView()
        } else {
            HStack(spacing: 6) {
                // Segments, never a pop-up menu (the Japanese menu item crash of 2026-11-03).
                Picker("音量と文字認識の表示", selection: $separate) {
                    Text("重ねる").tag(false)
                    Text("分ける").tag(true)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .controlSize(.mini)
                .fixedSize()
                .help("音量（青緑）と文字認識（橙）を1本に重ねるか、2本に分けるか")
                bands(volume: volume, density: density)
                    .overlay { pointer }
                    .contentShape(Rectangle())
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel("音量と文字認識の密度のタイムライン")
                    .accessibilityHint("クリックした位置へ移動します")
            }
        }
    }

    /// Both series in one band (volume behind the speech), or one band each.
    @ViewBuilder func bands(volume: [Double], density: [Double]) -> some View {
        if separate && !volume.isEmpty {
            VStack(spacing: 2) {
                lane(values: [(volume, .teal)], height: Self.laneHeight)
                lane(values: [(density, .orange)], height: Self.laneHeight)
            }
        } else {
            lane(
                values: [(volume, .teal.opacity(0.6)), (density, .orange.opacity(0.85))],
                height: Self.bandHeight)
        }
    }

    /// One band of bars, later series over earlier ones; narrow streams are aggregated into the
    /// pixels they occupy.
    func lane(values series: [([Double], Color)], height: CGFloat) -> some View {
        GeometryReader { geometry in
            ZStack {
                RoundedRectangle(cornerRadius: 4)
                    .fill(.secondary.opacity(0.18))
                ForEach(series.indices, id: \.self) { index in
                    let (values, colour) = series[index]
                    Path { path in
                        let columns = min(values.count, max(1, Int(geometry.size.width)))
                        guard columns > 0 else { return }
                        let step = geometry.size.width / CGFloat(columns)
                        for column in 0..<columns {
                            let lower = column * values.count / columns
                            let upper = max(lower + 1, (column + 1) * values.count / columns)
                            var value = 0.0
                            for index in lower..<upper { value = max(value, values[index]) }
                            guard value > 0 else { continue }
                            let height = CGFloat(value) * (geometry.size.height - 4)
                            path.addRect(
                                CGRect(
                                    x: CGFloat(column) * step, y: geometry.size.height - height,
                                    width: max(step - 0.5, 0.5), height: height))
                        }
                    }
                    .fill(colour)
                }
            }
        }
        .frame(height: height)
        .accessibilityHidden(true)
    }

    /// The playhead over the bands, and the click target over them (not the switch beside).
    var pointer: some View {
        GeometryReader { geometry in
            let bars = max(geometry.size.width, 1)
            let fraction = min(max(currentSeconds / max(duration, 0.001), 0), 1)
            ZStack(alignment: .topLeading) {
                Color.clear
                Rectangle()
                    .fill(.primary)
                    .frame(width: 2, height: geometry.size.height)
                    .offset(x: fraction * bars)
            }
            .contentShape(Rectangle())
            .gesture(
                SpatialTapGesture().onEnded { value in
                    let fraction = VolumeDensityData.fraction(
                        atX: value.location.x, width: geometry.size.width, labelWidth: 0)
                    seek(fraction * max(duration, 0))
                }
            )
            .accessibilityIdentifier("volume-density-pointer")
        }
    }
}
