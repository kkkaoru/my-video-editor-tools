import AppKit
import SwiftUI
import TranscriptCore

/// The 字幕 window: the registered presets and the one the open video draws with. A preset is
/// stored beside the movie (`<stem>.subtitle-preset.json`) and drawn live and on export
/// (user, 2026-11-23).
struct SubtitleLibraryView: View {
    static let windowID = "subtitles"

    @Bindable var captions: CaptionsModel
    @State private var selection = SubtitlePresets.defaultID
    @State private var adding = false

    private var chosen: SubtitlePreset? { SubtitlePresets.preset(selection) }

    var body: some View {
        NavigationSplitView {
            List(selection: $selection) {
                ForEach(SubtitlePreset.Kind.allCases, id: \.self) { kind in
                    Section(kind.label) {
                        ForEach(SubtitlePresets.entries(of: kind)) { preset in
                            row(preset, spoken: "\(kind.label) \(preset.name)")
                        }
                    }
                }
                // A preset the person made is kept in the app's defaults, and removed from here
                // as easily as it was added (user, 2026-11-24).
                Section("追加したプリセット") {
                    let custom = UserSubtitlePresets.presets()
                    if custom.isEmpty {
                        Text("追加ボタンで作れます").font(.caption).foregroundStyle(.secondary)
                    }
                    ForEach(custom) { preset in
                        row(preset)
                    }
                }
            }
            .navigationTitle("字幕")
            .navigationSplitViewColumnWidth(min: 320, ideal: 380)
            .toolbar {
                Button {
                    adding = true
                } label: {
                    Label("追加", systemImage: "plus")
                }
                .help("字幕プリセットを追加します")
                .accessibilityLabel("字幕プリセットを追加")
            }
            .sheet(isPresented: $adding) { SubtitlePresetEditor(captions: captions) }
        } detail: {
            if let chosen {
                detail(chosen)
            } else {
                ContentUnavailableView("プリセットを選択", systemImage: "textformat")
            }
        }
        .onAppear { selection = captions.preset?.preset ?? SubtitlePresets.defaultID }
        .onChange(of: captions.preset?.preset) { _, applied in
            if let applied { selection = applied }
        }
    }

    /// A preset's row, with both ways to delete it: the right-click menu and a left swipe (full
    /// swipe included). Both call `removePreset`, so the two cannot drift apart (user, 2026-11-24).
    private func row(_ preset: SubtitlePreset, spoken: String? = nil) -> some View {
        let removable = UserSubtitlePresets.isRemovable(preset.id)
        return HStack(spacing: 10) {
            SubtitlePresetSample(preset: preset, size: 22)
                .frame(width: 96, alignment: .leading)
            VStack(alignment: .leading, spacing: 2) {
                Text(preset.name)
                Text(
                    "\(Int(preset.style.fontSize))pt・\(preset.colours.gradient ? "グラデーション" : "単色")"
                )
                .font(.caption).foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
            if captions.preset?.preset == preset.id {
                Image(systemName: "checkmark.circle.fill")
                    .foregroundStyle(.tint)
                    .accessibilityLabel("この動画に適用中")
            }
        }
        .frame(minHeight: Chrome.hit)
        .tag(preset.id)
        .accessibilityLabel(spoken ?? preset.name)
        .contextMenu {
            // A shipped preset is shown unavailable rather than left out, so the menu never
            // looks broken (user, 2026-11-24).
            Button(removable ? "削除" : "削除（同梱プリセットは削除できません）", role: .destructive) {
                captions.removePreset(id: preset.id)
            }
            .disabled(!removable)
        }
        .swipeActions(edge: .trailing, allowsFullSwipe: true) {
            if removable {
                Button("削除", role: .destructive) {
                    captions.removePreset(id: preset.id)
                }
                .accessibilityLabel("\(preset.name) を削除")
            }
        }
    }

    private func detail(_ preset: SubtitlePreset) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            SubtitlePresetSample(preset: preset, size: 54)
                .frame(maxWidth: .infinity, minHeight: 180)
                .background(.black.opacity(0.85), in: RoundedRectangle(cornerRadius: 12))
            Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 6) {
                GridRow {
                    Text("書式").foregroundStyle(.secondary)
                    Text(preset.kind.label)
                }
                GridRow {
                    Text("フォント").foregroundStyle(.secondary)
                    Text(preset.style.fontName)
                }
                GridRow {
                    Text("文字色").foregroundStyle(.secondary)
                    Text("\(preset.colours.top) → \(preset.colours.bottom)")
                }
                GridRow {
                    Text("フチ").foregroundStyle(.secondary)
                    Text("白 \(preset.style.whiteBorder.rounded())・黒 \(preset.style.rim.rounded())")
                }
                GridRow {
                    Text("影").foregroundStyle(.secondary)
                    Text("\(preset.colours.shadow) 不透明度 \(preset.colours.shadowOpacity)")
                }
            }
            .font(.callout)
            HStack(spacing: 12) {
                Button("この動画に適用") { captions.apply(preset: preset) }
                    .disabled(captions.movie == nil || captions.preset?.preset == preset.id)
                    .accessibilityHint("選択中の動画の字幕をこのプリセットにします")
                Button("既定（スタイル20）に戻す") { captions.clearPreset() }
                    .disabled(captions.movie == nil || captions.preset == nil)
                    .accessibilityHint("この動画のプリセットを取り消し、既定のスタイルに戻します")
                Text(captions.movie?.lastPathComponent ?? "動画が開かれていません")
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            if let issue = captions.issue {
                Text(issue).font(.callout).foregroundStyle(.red)
            }
            Spacer(minLength: 0)
        }
        .padding(20)
        .navigationTitle(preset.name)
    }
}

/// The preset's own colours over a sample line: the face gradient (or one colour) and its shadow.
struct SubtitlePresetSample: View {
    let preset: SubtitlePreset
    var size: Double = 32
    var text = "字幕のサンプル"

    private var face: AnyShapeStyle {
        let top = Color(nsColor: CaptionsModel.colour(preset.colours.top) ?? .white)
        let bottom = Color(nsColor: CaptionsModel.colour(preset.colours.bottom) ?? .white)
        return preset.colours.gradient
            ? AnyShapeStyle(
                LinearGradient(colors: [top, bottom], startPoint: .top, endPoint: .bottom))
            : AnyShapeStyle(top)
    }

    var body: some View {
        Text(text)
            .font(.system(size: size, weight: .bold))
            .foregroundStyle(face)
            .shadow(
                color: Color(nsColor: CaptionsModel.colour(preset.colours.shadow) ?? .black)
                    .opacity(preset.colours.shadowOpacity),
                radius: preset.colours.shadowSigma / 2,
                y: preset.colours.shadowOffsetY / 2
            )
            .accessibilityLabel("\(preset.name) の見本")
    }
}
