import SwiftUI
import TranscriptCore

/// Adding a subtitle preset: every value redraws the sample as it moves, so the look is verified
/// on screen while it is made, and the finished preset is registered and applied at once
/// (user, 2026-11-24).
struct SubtitlePresetEditor: View {
    @Bindable var captions: CaptionsModel
    @Environment(\.dismiss) private var dismiss
    @State private var draft = SubtitlePresetDraft()

    /// The preset the values draw right now, and the one 追加して適用 stores.
    private var preview: SubtitlePreset {
        draft.preset(id: UserSubtitlePresets.identifier(for: draft.name, in: SubtitlePresets.all))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("字幕プリセットを追加").font(.title3.weight(.semibold))
            TextField("名前", text: $draft.name)
                .textFieldStyle(.roundedBorder)
                .accessibilityLabel("プリセットの名前")
            SubtitlePresetSample(preset: preview, size: 46)
                .frame(maxWidth: .infinity, minHeight: 120)
                .background(.black.opacity(0.85), in: RoundedRectangle(cornerRadius: 10))
                .accessibilityLabel("調整中の字幕の見本")
            ScrollView {
                Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 8) {
                    slider("文字サイズ", value: $draft.fontSize, 48...140)
                    slider("白フチ", value: $draft.whiteBorder, 0...24)
                    slider("黒フチ", value: $draft.rim, 0...28)
                    slider("キーライン", value: $draft.keyline, 0...3)
                    GridRow {
                        Text("配色").foregroundStyle(.secondary)
                        HStack(spacing: 8) {
                            Toggle("グラデーション", isOn: $draft.gradient)
                            TextField("上", text: $draft.top).frame(width: 88)
                                .accessibilityLabel("文字色の上")
                            TextField("下", text: $draft.bottom).frame(width: 88)
                                .accessibilityLabel("文字色の下")
                        }
                    }
                    slider("影の不透明度", value: $draft.shadowOpacity, 0...1)
                    slider("影の位置", value: $draft.shadowOffsetY, 0...40)
                    slider("影のぼかし", value: $draft.shadowSigma, 0...20)
                }
                .padding(.vertical, 4)
            }
            HStack {
                Button("キャンセル") { dismiss() }
                Spacer(minLength: 0)
                Button("追加して適用") {
                    captions.addPreset(preview)
                    dismiss()
                }
                .keyboardShortcut(.defaultAction)
                .disabled(
                    draft.name.trimmingCharacters(in: .whitespaces).isEmpty || captions.movie == nil
                )
            }
        }
        .padding(20)
        .frame(width: 520, height: 620)
    }

    private func slider(
        _ label: String, value: Binding<Double>, _ range: ClosedRange<Double>
    ) -> some View {
        GridRow {
            Text(label).foregroundStyle(.secondary)
            HStack(spacing: 8) {
                Slider(value: value, in: range)
                    .accessibilityLabel(label)
                Text(String(format: "%.1f", value.wrappedValue))
                    .monospacedDigit()
                    .frame(width: 44, alignment: .trailing)
            }
        }
    }
}

/// The preset picker drawn over the video, so a preset is chosen and applied without opening the
/// 字幕 window or the sidebar (user, 2026-11-24).
struct SubtitlePresetPanel: View {
    @Bindable var captions: CaptionsModel
    var close: () -> Void
    @State private var adding = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Text("字幕プリセット").font(.headline)
                Spacer(minLength: 0)
                Button {
                    adding = true
                } label: {
                    Image(systemName: "plus")
                }
                .help("プリセットを追加")
                .accessibilityLabel("プリセットを追加")
                Button {
                    close()
                } label: {
                    Image(systemName: "xmark.circle.fill")
                }
                .help("閉じる")
                .accessibilityLabel("プリセットの選択を閉じる")
            }
            .buttonStyle(.borderless)
            ScrollView {
                VStack(alignment: .leading, spacing: 2) {
                    row(SubtitlePresets.standard, isStandard: true)
                    ForEach(SubtitlePresets.all) { preset in
                        row(preset, isStandard: false)
                    }
                }
            }
            .frame(maxHeight: 300)
            if let issue = captions.issue {
                Text(issue).font(.caption).foregroundStyle(.red)
            }
        }
        .padding(12)
        .frame(width: 300)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(.separator))
        .shadow(radius: 10)
        .sheet(isPresented: $adding) { SubtitlePresetEditor(captions: captions) }
    }

    private func row(_ preset: SubtitlePreset, isStandard: Bool) -> some View {
        let applied =
            isStandard ? captions.preset == nil : captions.preset?.preset == preset.id
        return Button {
            if isStandard { captions.clearPreset() } else { captions.apply(preset: preset) }
        } label: {
            HStack(spacing: 8) {
                SubtitlePresetSample(preset: preset, size: 18)
                    .frame(width: 88, alignment: .leading)
                Text(isStandard ? "既定（スタイル20）" : preset.name).lineLimit(1)
                Spacer(minLength: 0)
                if applied {
                    Image(systemName: "checkmark.circle.fill").foregroundStyle(.tint)
                }
            }
            .contentShape(Rectangle())
            .padding(.vertical, 3)
        }
        .buttonStyle(.plain)
        .disabled(captions.movie == nil)
        .accessibilityLabel(
            isStandard ? "既定の字幕を適用" : "\(preset.name) を適用")
    }
}
