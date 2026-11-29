import AppKit
import SwiftUI
import TranscriptCore

struct BGMThumbnail: View {
    let track: BGMTrack

    var body: some View {
        if let image = NSImage(contentsOf: track.thumbnailURL) {
            Image(nsImage: image).resizable().aspectRatio(contentMode: .fit)
        } else {
            Image(systemName: "music.note")
        }
    }
}

/// The video's BGM: a searchable chooser with artwork, and its volume.
struct VideoBGMControls: View {
    @Bindable var model: VideoBGMModel
    @State private var choosing = false

    /// One row: the chooser, its stop/resume button and the volume controls to its right
    /// (user, 2026-11-11), wrapping as little as possible.
    var body: some View {
        HStack(spacing: 8) {
            Text("BGM")
                .font(.headline)
                .accessibilityAddTraits(.isHeader)
            chooserButton
            stopButton
            Picker("BGM音量の調整方法", selection: $model.setting.mode) {
                Text("自動").tag(VideoBGMSetting.Mode.automatic)
                Text("手動").tag(VideoBGMSetting.Mode.manual)
            }
            .pickerStyle(.segmented)
            .controlSize(.large)
            .labelsHidden()
            .fixedSize()
            .frame(minHeight: Chrome.hit)
            .accessibilityLabel("BGM音量の調整方法")
            .help("自動: 再生位置の動画の音量に合わせます / 手動: 指定した音量で流します")
            volumeSlider
            Toggle("コンプレッサー", isOn: $model.setting.compressorEnabled)
                .toggleStyle(.checkbox)
                .help("有効にすると、声の大きさに応じてコンプレッサーがBGM音量を自動で抑えます")
                .accessibilityLabel("BGMコンプレッサー")
            leadInControls
            if model.hasSeparatedBed {
                Toggle(
                    "分離BGM",
                    isOn: Binding(
                        get: { model.setting.separatedBed },
                        set: { on in
                            model.setting.separatedBed = on
                            // Turning the bed on takes the default choice back, so a chosen
                            // library track never leaves the checkbox doing nothing.
                            if on { model.select(.libraryDefault) }
                        })
                )
                .toggleStyle(.checkbox)
                .help("この動画から分離したBGMを再生し、書き出しにも含めます（ライブラリのBGMを選ぶと、そちらが優先されます）")
                .accessibilityLabel("分離BGMを再生")
            }
            Spacer(minLength: 0)
        }
        .disabled(!model.controlsAvailable)
    }

    var chooserButton: some View {
        Button {
            choosing = true
        } label: {
            HStack(spacing: 8) {
                Group {
                    if let track = model.track {
                        BGMThumbnail(track: track)
                    } else {
                        Image(systemName: "music.note.slash")
                    }
                }
                .frame(width: 64, height: 36)
                .accessibilityHidden(true)
                Text(chosenLabel)
                    .lineLimit(2)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                Image(systemName: "chevron.down")
                    .foregroundStyle(.secondary)
                    .accessibilityHidden(true)
            }
            .frame(minWidth: 140, maxWidth: 420, minHeight: Chrome.hit, alignment: .leading)
            .contentShape(Rectangle())
        }
        .help("この動画で流すBGMを検索して選びます")
        .accessibilityLabel("BGMを選択")
        .accessibilityValue(chosenLabel)
        .accessibilityHint("検索とサムネイル付きの候補を開きます")
        // A popover is its own window, so typing there never triggers S, ← or →.
        .popover(isPresented: $choosing, content: picker)
    }

    var stopButton: some View {
        Button {
            model.stopped.toggle()
        } label: {
            Label(
                model.stopped ? "再開" : "BGMを止める",
                systemImage: model.stopped ? "play.circle" : "pause.circle"
            )
            .frame(minHeight: Chrome.hit)
            .contentShape(Rectangle())
        }
        .disabled(model.track == nil)
        .help("BGMの選択と音量はそのままで、BGMだけを止めます／再開します")
    }

    func picker() -> VideoBGMPicker { VideoBGMPicker(model: model, done: close) }

    func close() { choosing = false }

    var chosenLabel: String {
        switch model.setting.selection {
        case .off: "BGMなし"
        case .libraryDefault: model.track.map { "デフォルト: \($0.title)" } ?? "デフォルト（未設定）"
        case .track: model.track?.title ?? "見つからないBGM"
        }
    }

    @ViewBuilder var volumeSlider: some View {
        if model.setting.mode == .automatic {
            Slider(value: $model.setting.offsetDB, in: -36...0, step: 1)
                .controlSize(.large)
                .frame(minWidth: 100, maxWidth: 200, minHeight: Chrome.hit)
                .accessibilityLabel("動画の音声に対するBGMの大きさ")
                .accessibilityValue(automaticLabel)
            Text(automaticLabel)
                .font(.callout.monospacedDigit())
                .lineLimit(1)
                .accessibilityHidden(true)
                .help("動画の音声より何dB小さく流すか。事前計算した音量データを使います。データがない動画は標準的な音量を仮定します")
        } else {
            Slider(value: $model.setting.volume, in: 0...1)
                .controlSize(.large)
                .frame(minWidth: 100, maxWidth: 200, minHeight: Chrome.hit)
                .accessibilityLabel("BGM音量")
                .accessibilityValue(manualLabel)
            Text(manualLabel)
                .font(.callout.monospacedDigit())
                .lineLimit(1)
                .accessibilityHidden(true)
        }
    }

    var manualLabel: String { "\(Int((model.setting.volume * 100).rounded()))%" }

    /// Skip the track's volume-free opening, and where it should start instead (user, 2026-11-23).
    @ViewBuilder var leadInControls: some View {
        Toggle("冒頭の無音をスキップ", isOn: $model.setting.skipLeadIn)
            .toggleStyle(.checkbox)
            .help("BGMの冒頭が無音のとき、聞こえ始めから流します。開始位置を指定すると、そちらを使います")
            .accessibilityLabel("BGM冒頭の無音をスキップ")
        if model.setting.skipLeadIn {
            TextField(
                "開始位置",
                value: $model.setting.startSeconds,
                format: .number.precision(.fractionLength(0...1))
            )
            .textFieldStyle(.roundedBorder)
            .frame(width: 58)
            .frame(minHeight: Chrome.hit)
            .help("BGMを始める位置（秒）。0なら無音の終わりから始めます")
            .accessibilityLabel("BGM開始位置（秒）")
            Text("秒")
            if model.setting.startSeconds == 0, let detected = model.detectedLeadIn {
                Text("無音 \(detected.formatted(.number.precision(.fractionLength(1))))秒")
                    .font(.callout.monospacedDigit())
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .help("測った冒頭の無音の長さ。ここからBGMを始めます")
            }
        }
    }

    var automaticLabel: String {
        let offset = "声との差 \(Int(model.setting.offsetDB))dB"
        return model.isLoading ? "\(offset)・読込中" : offset
    }

}

/// The chooser's content: the default, none, and every track, filtered as you type. Up and down
/// move through the shown list and audition each choice while the list is open (user, 2026-11-11).
struct VideoBGMPicker: View {
    @Bindable var model: VideoBGMModel
    let done: () -> Void
    @State private var keyMonitor: Any?

    var body: some View {
        VStack(spacing: 0) {
            TextField("タイトル・チャンネル名で検索", text: $model.query)
                .textFieldStyle(.roundedBorder)
                .accessibilityLabel("BGMを検索")
                .padding(8)
            // Opens scrolled to the chosen track and follows the arrows (user, 2026-11-13).
            ScrollViewReader { proxy in
                List {
                    row(.libraryDefault, title: "デフォルト", detail: model.defaultTrack?.title ?? "未設定")
                    row(.off, title: "BGMなし", detail: nil)
                    ForEach(model.results) { track in
                        row(
                            .track(track.id), title: track.title, detail: track.channel,
                            track: track)
                    }
                }
                .accessibilityLabel("BGM候補")
                .onAppear { proxy.scrollTo(model.setting.selection, anchor: .center) }
                .onChange(of: model.setting.selection) { _, selection in
                    proxy.scrollTo(selection)
                }
            }
        }
        .frame(width: 420, height: 480)
        .onAppear(perform: watchArrows)
        .onDisappear(perform: stopWatchingArrows)
    }

    /// Arrows switch the choice and play it even while the search field has focus.
    func watchArrows() {
        guard keyMonitor == nil else { return }
        keyMonitor = NSEvent.addLocalMonitorForEvents(
            matching: .keyDown, handler: arrowEvent)
    }

    /// The local monitor's handler: an arrow is consumed, anything else goes on.
    func arrowEvent(_ event: NSEvent) -> NSEvent? {
        let code = event.keyCode
        let handled = MainActor.assumeIsolated { handleArrow(code: code) }
        return handled ? nil : event
    }

    func stopWatchingArrows() {
        if let keyMonitor { NSEvent.removeMonitor(keyMonitor) }
        keyMonitor = nil
        model.endAudition()
    }

    /// True when `code` is an arrow this list uses (up 126, down 125).
    func handleArrow(code: UInt16) -> Bool {
        switch code {
        case 126:
            step(-1)
            return true
        case 125:
            step(1)
            return true
        default:
            return false
        }
    }

    /// The choices in the list's order.
    var candidates: [VideoBGMSetting.Selection] {
        [.libraryDefault, .off] + model.results.map { .track($0.id) }
    }

    func step(_ delta: Int) {
        guard
            let next = Self.stepped(
                model.setting.selection, in: candidates, by: delta)
        else { return }
        model.select(next)
        model.audition()
    }

    /// The choice `delta` entries from `current`, wrapping at either end.
    static func stepped(
        _ current: VideoBGMSetting.Selection, in candidates: [VideoBGMSetting.Selection],
        by delta: Int
    ) -> VideoBGMSetting.Selection? {
        guard !candidates.isEmpty else { return nil }
        let index = candidates.firstIndex(of: current) ?? (delta >= 0 ? -1 : 0)
        let count = candidates.count
        return candidates[((index + delta) % count + count) % count]
    }

    func row(
        _ selection: VideoBGMSetting.Selection, title: String, detail: String?,
        track: BGMTrack? = nil
    ) -> some View {
        Button {
            model.select(selection)
            done()
        } label: {
            HStack(spacing: 8) {
                Group {
                    if let track { BGMThumbnail(track: track) } else { Color.clear }
                }
                .frame(width: 80, height: 45)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).lineLimit(2)
                    if let detail { Text(detail).font(.caption).foregroundStyle(.secondary) }
                }
                Spacer()
                if model.setting.selection == selection { Image(systemName: "checkmark") }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .frame(minHeight: Chrome.hit)
        .id(selection)
        .accessibilityLabel("BGM候補 \(title)")
    }
}
