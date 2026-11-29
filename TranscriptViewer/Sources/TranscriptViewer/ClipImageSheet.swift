import AppKit
import SwiftUI
import TranscriptCore

/// One clip range's image settings, in their own window so the player keeps playing behind it
/// (user, 2026-11-22): the image's size and where it sits inside the group's corner, reflected in
/// the player as each control moves.
struct ClipImageSheet: View {
    let model: ExportModel
    let captions: CaptionsModel
    let image: CGImage?
    @State private var range: ExportRange
    @Environment(\.dismiss) private var dismiss

    init(model: ExportModel, captions: CaptionsModel, range: ExportRange, image: CGImage?) {
        self.model = model
        self.captions = captions
        self.image = image
        _range = State(initialValue: range)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("区間の画像").font(.headline)
            if let image {
                HStack(alignment: .top, spacing: 12) {
                    Image(nsImage: NSImage(cgImage: image, size: .zero))
                        .resizable()
                        .aspectRatio(contentMode: .fit)
                        .frame(width: 110, height: 110)
                        .background(RoundedRectangle(cornerRadius: 6).fill(.quaternary))
                    VStack(alignment: .leading, spacing: 8) {
                        setting("大きさ", value: scale, in: 0.2...1.6, step: 0.05)
                        setting("左右", value: offsetX, in: -0.4...0.4, step: 0.01)
                        setting("上下", value: offsetY, in: -0.4...0.4, step: 0.01)
                        Divider()
                        // When the image shows inside this range, and how it comes in (user,
                        // 2026-11-23): untouched, it is there from the range's first frame.
                        setting("開始", value: imageStart, in: 0...duration, step: 0.05)
                        setting("終了", value: imageEnd, in: 0...duration, step: 0.05)
                        animationControls(
                            "入り", selection: entryAnimation, seconds: entrySeconds,
                            easing: entryEasing)
                        animationControls(
                            "出", selection: exitAnimation, seconds: exitSeconds,
                            easing: exitEasing)
                        Button("中央・等倍に戻す") {
                            var changed = range
                            changed.imageScale = nil
                            changed.imageOffsetX = nil
                            changed.imageOffsetY = nil
                            changed.imageStart = nil
                            changed.imageEnd = nil
                            changed.imageEntryAnimation = nil
                            changed.imageExitAnimation = nil
                            changed.imageEntrySeconds = nil
                            changed.imageExitSeconds = nil
                            changed.imageEntryEasing = nil
                            changed.imageExitEasing = nil
                            range = changed
                            model.update(changed)
                            reflect(changed)
                        }
                        .font(.caption)
                    }
                }
            } else {
                Text("この区間に画像は登録されていません").foregroundStyle(.secondary)
            }
            HStack {
                Spacer()
                Button("閉じる") { dismiss() }
                    .keyboardShortcut(.defaultAction)
            }
        }
        .padding(16)
        .frame(width: 470)
        .fixedSize(horizontal: false, vertical: true)
        .onAppear { reflect() }
        .onDisappear { captions.previewClipImage(nil, slot: nil) }
    }

    private func setting(
        _ title: String, value: Binding<Double>, in range: ClosedRange<Double>, step: Double
    ) -> some View {
        HStack(spacing: 8) {
            Text(title).font(.caption).frame(width: 40, alignment: .leading)
            Slider(value: value, in: range, step: step)
                .frame(width: 180)
                .accessibilityLabel(title)
            Text(String(format: "%.2f", value.wrappedValue))
                .font(.caption.monospacedDigit()).frame(width: 40)
        }
    }

    private var scale: Binding<Double> {
        value(
            get: { $0.imageScale ?? 1 },
            set: { range, new in range.imageScale = abs(new - 1) < 0.005 ? nil : new })
    }

    private var offsetX: Binding<Double> {
        value(
            get: { $0.imageOffsetX ?? 0 },
            set: { range, new in range.imageOffsetX = abs(new) < 0.005 ? nil : new })
    }

    private var offsetY: Binding<Double> {
        value(
            get: { $0.imageOffsetY ?? 0 },
            set: { range, new in range.imageOffsetY = abs(new) < 0.005 ? nil : new })
    }

    /// This range's length, which the timing sliders are measured against.
    private var duration: Double { max(0.05, range.end - range.start) }

    private var imageStart: Binding<Double> {
        value(
            get: { $0.imageStart ?? 0 },
            set: { range, new in range.imageStart = abs(new) < 0.005 ? nil : new })
    }

    private var imageEnd: Binding<Double> {
        value(
            get: { $0.imageEnd ?? duration },
            set: { range, new in
                range.imageEnd = abs(new - (range.end - range.start)) < 0.005 ? nil : new
            })
    }

    /// One side's animation: how the image comes in, or how it goes out (user, 2026-11-23).
    private func animationPicker(_ title: String, selection: Binding<ClipImageAnimation>)
        -> some View
    {
        HStack(spacing: 8) {
            Text(title).font(.caption).frame(width: 40, alignment: .leading)
            Picker(title, selection: selection) {
                ForEach(ClipImageAnimation.allCases) { choice in
                    Text(choice.label).tag(choice)
                }
            }
            .labelsHidden()
            .pickerStyle(.segmented)
            .frame(width: 220)
            .accessibilityLabel(title)
        }
    }

    /// One side's animation: how the image comes in, or how it goes out (user, 2026-11-23), and,
    /// once it animates at all, how long it takes and the curve it follows (user, 2026-11-29).
    /// The timing row only exists when there is an animation, so the sheet never grows past what
    /// it is showing.
    private func animationControls(
        _ title: String, selection: Binding<ClipImageAnimation>, seconds: Binding<Double>,
        easing: Binding<ClipImageEasing>
    ) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            animationPicker(title, selection: selection)
            if selection.wrappedValue != .none {
                HStack(spacing: 8) {
                    Text("時間").font(.caption).frame(width: 40, alignment: .leading)
                    Slider(value: seconds, in: 0.05...2, step: 0.05)
                        .frame(width: 120)
                        .accessibilityLabel("\(title)の時間")
                    Text(String(format: "%.2f", seconds.wrappedValue))
                        .font(.caption.monospacedDigit()).frame(width: 34)
                    Picker("\(title)のイージング", selection: easing) {
                        ForEach(ClipImageEasing.allCases, id: \.self) { choice in
                            Text(choice.label).tag(choice)
                        }
                    }
                    .labelsHidden()
                    .frame(width: 130)
                    .accessibilityLabel("\(title)のイージング")
                }
            }
        }
    }

    private var entrySeconds: Binding<Double> {
        seconds(
            get: { $0.imageEntrySeconds }, set: { $0.imageEntrySeconds = $1 },
            default: ClipImageAnimation.animationSeconds)
    }

    private var exitSeconds: Binding<Double> {
        seconds(
            get: { $0.imageExitSeconds }, set: { $0.imageExitSeconds = $1 },
            default: ClipImageAnimation.animationSeconds)
    }

    /// The default is stored as nil, so a clip that keeps the shared 0.3 s writes no field.
    private func seconds(
        get: @escaping (ExportRange) -> Double?,
        set: @escaping (inout ExportRange, Double?) -> Void,
        default fallback: Double
    ) -> Binding<Double> {
        Binding(
            get: { get(range) ?? fallback },
            set: { new in
                var changed = range
                set(&changed, abs(new - fallback) < 0.0005 ? nil : new)
                range = changed
                model.update(changed)
                reflect(changed)
            })
    }

    private var entryEasing: Binding<ClipImageEasing> {
        easing(get: { $0.imageEntryEasing }, set: { $0.imageEntryEasing = $1 })
    }

    private var exitEasing: Binding<ClipImageEasing> {
        easing(get: { $0.imageExitEasing }, set: { $0.imageExitEasing = $1 })
    }

    /// A straight ramp is stored as nil, so a clip that never chose a curve writes no field.
    private func easing(
        get: @escaping (ExportRange) -> ClipImageEasing?,
        set: @escaping (inout ExportRange, ClipImageEasing?) -> Void
    ) -> Binding<ClipImageEasing> {
        Binding(
            get: { get(range) ?? .linear },
            set: { new in
                var changed = range
                set(&changed, new == .linear ? nil : new)
                range = changed
                model.update(changed)
                reflect(changed)
            })
    }

    private var entryAnimation: Binding<ClipImageAnimation> {
        animation(get: { $0.imageEntryAnimation }, set: { $0.imageEntryAnimation = $1 })
    }

    private var exitAnimation: Binding<ClipImageAnimation> {
        animation(get: { $0.imageExitAnimation }, set: { $0.imageExitAnimation = $1 })
    }

    private func animation(
        get: @escaping (ExportRange) -> ClipImageAnimation?,
        set: @escaping (inout ExportRange, ClipImageAnimation?) -> Void
    ) -> Binding<ClipImageAnimation> {
        Binding(
            get: { get(range) ?? .none },
            set: { new in
                var changed = range
                set(&changed, new == .none ? nil : new)
                range = changed
                model.update(changed)
                reflect(changed)
            })
    }

    private func value(
        get: @escaping (ExportRange) -> Double, set: @escaping (inout ExportRange, Double) -> Void
    ) -> Binding<Double> {
        Binding(
            get: { get(range) },
            set: { new in
                var changed = range
                set(&changed, new)
                range = changed
                model.update(changed)
                reflect(changed)
            })
    }

    /// Shows this range's image in the player where the export draws it, at the playhead's
    /// moment of its window.
    private func reflect(_ range: ExportRange? = nil) {
        let chosen = range ?? self.range
        guard let image,
            let slot = model.imageSlot(
                for: chosen, image: image, plan: captions.captions?.plan,
                anchor: model.imageAnchor)
        else { return }
        captions.previewClipImage(
            image, slot: ExportModel.animated(slot, range: chosen, at: chosen.start))
    }
}
