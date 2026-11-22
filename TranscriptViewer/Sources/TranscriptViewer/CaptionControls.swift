import AppKit
import CaptionRender
import SwiftUI

/// 字幕表示 beside the playback controls, with the caption look in a popover; nothing shows
/// for a movie without a caption plan.
struct CaptionControls: View {
    @Bindable var model: CaptionsModel
    @State var showsStyle = false

    var body: some View {
        if model.captions != nil {
            Toggle(isOn: $model.isShown) {
                Label("字幕表示", systemImage: "captions.bubble")
                    .labelStyle(.iconOnly)
                    .font(.title2)
                    .frame(width: Chrome.hit, height: Chrome.hit)
                    .contentShape(Rectangle())
            }
            .toggleStyle(.button)
            .buttonStyle(.borderless)
            .keyboardShortcut("c", modifiers: [])
            .help("C: 字幕プランの字幕を動画の上に表示（焼き込み済みの動画は既定でオフ）")
            .accessibilityLabel("字幕表示")
            .accessibilityIdentifier("captions-shown")
            if model.safePercents != nil {
                Toggle(isOn: $model.showsSafeZone) {
                    Label("セーフゾーン表示", systemImage: "rectangle.dashed")
                        .labelStyle(.iconOnly)
                        .font(.title2)
                        .frame(width: Chrome.hit, height: Chrome.hit)
                        .contentShape(Rectangle())
                }
                .toggleStyle(.button)
                .buttonStyle(.borderless)
                .help("字幕の上下左右の余白（セーフゾーン）を動画に重ねて表示（動画ごとに保存、書き出しには入りません）")
                .accessibilityLabel("セーフゾーン表示")
                .accessibilityIdentifier("captions-safe-zone")
            }
            Button {
                showsStyle = true
            } label: {
                Label("字幕の見た目", systemImage: "paintpalette")
                    .labelStyle(.iconOnly)
                    .font(.title2)
                    .frame(width: Chrome.hit, height: Chrome.hit)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.borderless)
            .help("アイコン表示・グラデーション・字幕の色")
            .accessibilityLabel("字幕の見た目")
            // Opens below the button, so the settings never cover the video above it.
            .popover(isPresented: $showsStyle, arrowEdge: .bottom, content: styleOptions)
            Button {
                model.alignCaptions()
            } label: {
                Label("字幕の位置を整える", systemImage: "text.alignleft")
                    .labelStyle(.iconOnly)
                    .font(.title2)
                    .frame(width: Chrome.hit, height: Chrome.hit)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.borderless)
            .disabled(model.aligningPlan)
            .help("字幕をアイコンの右端から同じ位置で始めます（プランの位置を書き換えます）")
            .accessibilityLabel("字幕の位置を整える")
        }
        if model.movie != nil {
            Button {
                chooseStandIn()
            } label: {
                Label("字幕の代わりの画像", systemImage: "photo")
                    .labelStyle(.iconOnly)
                    .font(.title2)
                    .frame(width: Chrome.hit, height: Chrome.hit)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.borderless)
            .help("字幕が出ていない間、選んだ画像を字幕の位置にフェードして表示します")
            .accessibilityLabel("字幕の代わりの画像")
            if model.standIn != nil {
                Button {
                    model.clearStandIn()
                } label: {
                    Label("代わりの画像を外す", systemImage: "photo.badge.minus")
                        .labelStyle(.iconOnly)
                        .font(.title2)
                        .frame(width: Chrome.hit, height: Chrome.hit)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.borderless)
                .help("字幕の代わりの画像を外す")
                .accessibilityLabel("代わりの画像を外す")
            }
            Button {
                model.reload()
            } label: {
                Label("字幕を読み込み直す", systemImage: "arrow.clockwise")
                    .labelStyle(.iconOnly)
                    .font(.title2)
                    .frame(width: Chrome.hit, height: Chrome.hit)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.borderless)
            .help("字幕プランのファイルを読み込み直す（ファイルが変わると自動でも読み込みます）")
            .accessibilityLabel("字幕を読み込み直す")
            .accessibilityIdentifier("captions-reload")
        }
        if let issue = model.issue ?? model.placementIssue ?? model.captions?.nameplateIssue
            ?? model.captions?.positionIssue
        {
            Image(systemName: "exclamationmark.triangle")
                .foregroundStyle(.orange)
                .help(issue)
                .accessibilityLabel("字幕の問題: \(issue)")
        }
    }

    private func chooseStandIn() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.png, .jpeg, .heic, .tiff]
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        model.useStandIn(url)
    }
}

extension CaptionControls {
    func styleOptions() -> some View { CaptionStyleOptions(model: model).padding() }

}

struct CaptionStyleOptions: View {
    @Bindable var model: CaptionsModel

    var body: some View {
        Form {
            // The position and the safe zone first, so they show as soon as the popover opens:
            // the text logo's rows had pushed them below its fold (user, 2026-11-12).
            positionOptions()
            lookOptions()
            if let banner = model.bannerStyle { bannerOptions(banner) }
        }
        // Grouped rows stay inside the popover's width, and the form scrolls when it is taller
        // than the screen allows (the clipped panel of 2026-11-12).
        .formStyle(.grouped)
        .controlSize(.small)
        .frame(width: Self.width, height: Self.height)
    }

    @ViewBuilder func lookOptions() -> some View {
        Toggle("アイコン表示", isOn: $model.showsNameplate)
            .disabled(!model.hasIcons)
            .accessibilityLabel("アイコン表示")
        Toggle(
            "字幕アニメーション（1文字ずつ表示）",
            isOn: Binding(get: { model.typesOn }, set: { model.setTypeOn($0) })
        )
        .help("この動画の字幕を1文字ずつ出すか、一気に出すか。文字ごとの時刻が無い字幕（2話者配信）はオンでも一気に出ます")
        .accessibilityLabel("字幕アニメーション")
        Toggle("グラデーション", isOn: $model.usesGradient)
            .accessibilityLabel("グラデーション")
        ColorPicker("上の色", selection: colour(\.top, \.topColour), supportsOpacity: false)
            .accessibilityLabel("字幕の上の色")
        TextField("上の色のコード", value: code(\.top, \.topColour), format: HexColourFormat())
            .accessibilityLabel("字幕の上の色のカラーコード（#RRGGBB）")
        Group {
            ColorPicker(
                "下の色", selection: colour(\.bottom, \.bottomColour), supportsOpacity: false
            )
            .accessibilityLabel("字幕の下の色")
            TextField(
                "下の色のコード", value: code(\.bottom, \.bottomColour), format: HexColourFormat()
            )
            .accessibilityLabel("字幕の下の色のカラーコード（#RRGGBB）")
        }
        .disabled(!model.usesGradient)
        ColorPicker("縁の色", selection: colour(\.border, \.borderColour), supportsOpacity: false)
            .accessibilityLabel("字幕の縁の色")
        TextField("縁の色のコード", value: code(\.border, \.borderColour), format: HexColourFormat())
            .accessibilityLabel("字幕の縁の色のカラーコード（#RRGGBB）")
        Section("グラデーション（初期値は字幕プランの値）") {
            fraction("上の位置", \.topLocation)
            fraction("下の位置", \.bottomLocation)
            fraction("なめらかさ", \.smoothness)
        }
        .disabled(!model.usesGradient)
        Section("影（初期値は字幕プランの値）") {
            Toggle("影", isOn: $model.showsShadow)
                .accessibilityLabel("字幕の影")
            Group {
                ColorPicker(
                    "影の色", selection: colour(\.shadowColourValue, \.shadowColour),
                    supportsOpacity: false
                )
                .accessibilityLabel("字幕の影の色")
                TextField(
                    "影の色のコード",
                    value: code(\.shadowColourValue, \.shadowColour), format: HexColourFormat()
                )
                .accessibilityLabel("字幕の影の色のカラーコード（#RRGGBB）")
                shadowSlider("ずらし", \.shadowOffsetY, in: CaptionsModel.shadowOffsetYRange)
                shadowSlider("ぼかし", \.shadowSigma, in: CaptionsModel.shadowSigmaRange)
                shadowSlider("濃さ", \.shadowOpacity, in: 0...1)
            }
            .disabled(!model.showsShadow)
        }
        Button("リセット") { model.reset() }
            .accessibilityLabel("字幕の見た目をリセット")
            .accessibilityHint("アイコン・グラデーション・色・影を字幕プランの設定に戻します")
    }

    @ViewBuilder func positionOptions() -> some View {
        Section("位置（動画ごとに保存）") {
            Picker(
                "位置", selection: Binding(get: { model.layout.mode }, set: { model.place($0) })
            ) {
                ForEach(Self.modes) { choice in
                    Text(choice.label).tag(choice.mode)
                        .selectionDisabled(choice.mode == .aboveFace && !model.hasFaces)
                }
            }
            // Segments, never a pop-up menu: highlighting a menu item whose title is a
            // non-ASCII Swift string traps in the Swift runtime (crash of 2026-11-03).
            .pickerStyle(.segmented)
            .labelsHidden()
            .accessibilityLabel("字幕の位置")
            if !model.hasFaces {
                Text("顔の位置データ（faces.json）がないため「顔の上」は使えません")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            HStack {
                ForEach(Self.nudges) { nudge in
                    Button {
                        model.nudge(x: nudge.x, y: nudge.y)
                    } label: {
                        Image(systemName: nudge.symbol)
                    }
                    .accessibilityLabel(nudge.label)
                    .help(nudge.label)
                }
            }
            TextField("横 px", value: offsetX, format: .number)
                .accessibilityLabel("字幕の横のずらし（ピクセル、右が正）")
            TextField("縦 px", value: offsetY, format: .number)
                .accessibilityLabel("字幕の縦のずらし（ピクセル、下が正）")
            Button("位置をリセット") { model.resetPosition() }
                .accessibilityHint("字幕プランの位置に戻し、ずらしを消します")
        }
        Section("セーフゾーン（字幕の余白、動画ごとに保存）") {
            Toggle("画面に重ねて表示", isOn: $model.showsSafeZone)
                .accessibilityLabel("セーフゾーンを画面に重ねて表示")
                .help("表示しなくても、字幕はセーフゾーンを避けて置かれます")
            if let safe = model.safePercents {
                Toggle("左右を連動", isOn: $model.linksSafeSides)
                    .accessibilityLabel("セーフゾーンの左右を同じ値にする")
                safeStepper("左", safeSide(safe, \.left))
                safeStepper("右", safeSide(safe, \.right))
                safeStepper("上", safeSide(safe, \.top), of: "高さ")
                safeStepper("下", safeSide(safe, \.bottom), of: "高さ")
                Text("左右の改行は書き出し時にこの幅で決め直します。上下は目安で、字幕は動きません")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                Button("既定値で設定") { model.setSafeZone(CaptionsModel.defaultSafeZone) }
            }
        }
        if !model.speakers.isEmpty {
            Section("話者ごとの位置") {
                ForEach(model.speakers, id: \.id) { speaker in speakerPosition(speaker) }
            }
        }
    }

    static let width = 460.0
    static let height = 640.0

    struct Choice: Identifiable {
        let mode: CaptionLayout.Mode
        let label: String
        var id: String { label }
    }

    struct Nudge: Identifiable {
        let label: String
        let symbol: String
        let x: Double
        let y: Double
        var id: String { label }
    }

    static let modes = [
        Choice(mode: .plan, label: "今の位置"), Choice(mode: .aboveFace, label: "顔の上"),
        Choice(mode: .bottom, label: "下部"), Choice(mode: .top, label: "上部"),
        Choice(mode: .center, label: "中央"),
    ]
    /// Canvas pixels per press.
    static let step = 10.0
    static let nudges = [
        Nudge(label: "字幕を左へ10px", symbol: "arrow.left", x: -step, y: 0),
        Nudge(label: "字幕を右へ10px", symbol: "arrow.right", x: step, y: 0),
        Nudge(label: "字幕を上へ10px", symbol: "arrow.up", x: 0, y: -step),
        Nudge(label: "字幕を下へ10px", symbol: "arrow.down", x: 0, y: step),
    ]

    /// A speaker's own kind of position (全体と同じ: the whole layout's) and offsets.
    func speakerPosition(_ speaker: CaptionSpeaker) -> some View {
        let options = model.speakerOptions(speaker.id)
        // The name on its own line above the segments, so neither squeezes the other.
        return VStack(alignment: .leading) {
            Text(speaker.name).lineLimit(1).truncationMode(.tail)
            Picker(
                speaker.name,
                selection: Binding(
                    get: { options?.mode }, set: { model.place(speaker.id, $0) })
            ) {
                Text("全体と同じ").tag(CaptionLayout.Mode?.none)
                ForEach(Self.modes) { choice in
                    Text(choice.label).tag(Optional(choice.mode))
                        .selectionDisabled(choice.mode == .aboveFace && !model.hasFaces)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .accessibilityLabel("\(speaker.name)の字幕の位置")
            HStack {
                Text("横 px")
                TextField(
                    "横 px",
                    value: Binding(
                        get: { model.speakerOptions(speaker.id)?.offsetX ?? 0 },
                        set: { model.setOffset(speaker.id, x: $0) }), format: .number
                )
                .labelsHidden()
                .frame(width: 72)
                .accessibilityLabel("\(speaker.name)の字幕の横のずらし（ピクセル）")
                Text("縦 px")
                TextField(
                    "縦 px",
                    value: Binding(
                        get: { model.speakerOptions(speaker.id)?.offsetY ?? 0 },
                        set: { model.setOffset(speaker.id, y: $0) }), format: .number
                )
                .labelsHidden()
                .frame(width: 72)
                .accessibilityLabel("\(speaker.name)の字幕の縦のずらし（ピクセル、下が正）")
                Spacer()
                Button("戻す") { model.resetPosition(speaker.id) }
                    .accessibilityLabel("\(speaker.name)の位置を全体と同じに戻す")
            }
        }
    }

    /// The saved horizontal offset in a numeric field; a typed value is saved.
    var offsetX: Binding<Double> {
        Binding(get: { model.layout.offsetX ?? 0 }, set: { model.setOffset(x: $0) })
    }

    /// The saved vertical offset (+ down) in a numeric field; a typed value is saved.
    var offsetY: Binding<Double> {
        Binding(get: { model.layout.offsetY ?? 0 }, set: { model.setOffset(y: $0) })
    }

    /// A fraction of the gradient as a slider and a percentage that can be typed.
    /// One side of the safe zone, saved at once; a linked left or right moves the other too.
    func safeSide(
        _ safe: CaptionsModel.SafePercents,
        _ side: WritableKeyPath<CaptionsModel.SafePercents, Double>
    )
        -> Binding<Double>
    {
        Binding(
            get: { safe[keyPath: side] },
            set: { value in
                var changed = safe
                changed[keyPath: side] = value
                if model.linksSafeSides, side == \.left || side == \.right {
                    (changed.left, changed.right) = (value, value)
                }
                model.setSafeZone(changed)
            })
    }

    /// One side's margin in percent of the width (or the height), 0 to 40 as the native app's.
    /// A slider and a number per side, like the other look values; both draw at once.
    func safeStepper(_ side: String, _ value: Binding<Double>, of length: String = "幅")
        -> some View
    {
        LabeledContent(side) {
            HStack {
                Slider(value: value, in: 0...CaptionEdits.safeZoneLimit, step: 0.5)
                    .accessibilityLabel("セーフゾーンの\(side)（\(length)に対する割合）")
                TextField(
                    "%", value: value, format: .number.precision(.fractionLength(0...1))
                )
                .frame(width: 56)
                .accessibilityLabel("セーフゾーンの\(side)（%、数値）")
            }
        }
    }

    func fraction(_ label: String, _ value: ReferenceWritableKeyPath<CaptionsModel, Double>)
        -> some View
    {
        LabeledContent(label) {
            HStack {
                Slider(
                    value: Binding(
                        get: { model[keyPath: value] }, set: { model[keyPath: value] = $0 }),
                    in: 0...1
                )
                .accessibilityLabel("グラデーションの\(label)")
                TextField(
                    "%",
                    value: Binding(
                        get: { model[keyPath: value] * 100 },
                        set: { model[keyPath: value] = $0 / 100 }),
                    format: .number.precision(.fractionLength(0...1))
                )
                .frame(width: 56)
                .accessibilityLabel("グラデーションの\(label)（パーセント）")
            }
        }
    }

    /// A shadow length or opacity as a slider and a typed number.
    func shadowSlider(
        _ label: String, _ value: ReferenceWritableKeyPath<CaptionsModel, Double>,
        in range: ClosedRange<Double>
    ) -> some View {
        let binding = Binding(
            get: { model[keyPath: value] }, set: { model[keyPath: value] = $0 })
        return LabeledContent(label) {
            HStack {
                Slider(value: binding, in: range)
                    .accessibilityLabel("字幕の影の\(label)")
                TextField("", value: binding, format: .number.precision(.fractionLength(0...2)))
                    .frame(width: 64)
                    .accessibilityLabel("字幕の影の\(label)（数値）")
            }
        }
    }

    /// The text logo's colours, outlines and shadow, drawn as they change and saved with the
    /// video's caption edits; each outline stays between its neighbours so the style is valid.
    func bannerOptions(_ style: MotionCaptionStyle) -> some View {
        let inner = style.whiteBorder - style.keyline
        let outer = style.rim - style.whiteBorder
        return Section("文字ロゴ（動画ごとに保存）") {
            ForEach(
                [
                    ("上の色", "gradientTop", style.gradientTop),
                    ("下の色", "gradientBottom", style.gradientBottom),
                    ("内側の縁の色", "whiteBorderColor", style.whiteBorderColor ?? "#FFFFFF"),
                    ("外側の縁の色", "rimColor", style.rimColor ?? "#000000"),
                ], id: \.1
            ) { title, key, hex in
                ColorPicker(
                    title,
                    selection: Binding(
                        get: { Color(nsColor: CaptionsModel.colour(hex) ?? .white) },
                        set: { picked in
                            if let hex = CaptionsModel.hex(NSColor(picked)) {
                                model.setBannerStyle(key, hex)
                            }
                        }),
                    supportsOpacity: false
                )
                .accessibilityLabel("文字ロゴの\(title)")
                TextField(
                    "\(title)のコード",
                    value: Binding(get: { hex }, set: { model.setBannerStyle(key, $0) }),
                    format: HexColourFormat()
                )
                .accessibilityLabel("文字ロゴの\(title)のカラーコード（#RRGGBB）")
            }
            bannerSlider(
                "太さ",
                Binding(get: { style.faceGrow }, set: { model.setBannerWeight($0) }),
                in: 0...max(16, style.faceGrow))
            // Each outline's own width; the inner one pushes the outer one out with it.
            bannerSlider(
                "内側の縁の幅",
                Binding(
                    get: { inner },
                    set: {
                        model.setBannerStyle([
                            "whiteBorder": style.keyline + $0, "rim": style.keyline + $0 + outer,
                        ])
                    }),
                in: 0...max(40, inner))
            bannerSlider(
                "外側の縁の幅",
                Binding(
                    get: { outer },
                    set: { model.setBannerStyle("rim", style.whiteBorder + $0) }),
                in: 0...max(40, outer))
            bannerSlider("影の濃さ", "shadowOpacity", style.shadowOpacity, in: 0...1)
        }
    }

    /// One plan-style length or opacity of the text logo as a slider and a typed number.
    func bannerSlider(
        _ label: String, _ key: String, _ value: Double, in range: ClosedRange<Double>
    ) -> some View {
        bannerSlider(
            label, Binding(get: { value }, set: { model.setBannerStyle(key, $0) }), in: range)
    }

    /// A text logo value as a slider and a typed number.
    func bannerSlider(_ label: String, _ binding: Binding<Double>, in range: ClosedRange<Double>)
        -> some View
    {
        return LabeledContent(label) {
            HStack {
                Slider(value: binding, in: range)
                    .accessibilityLabel("文字ロゴの\(label)")
                TextField("", value: binding, format: .number.precision(.fractionLength(0...2)))
                    .frame(width: 64)
                    .accessibilityLabel("文字ロゴの\(label)（数値）")
            }
        }
    }

    /// The colour code of `shown`; a typed code is saved as the `#RRGGBB` override in `stored`.
    func code(
        _ shown: KeyPath<CaptionsModel, String>,
        _ stored: ReferenceWritableKeyPath<CaptionsModel, String?>
    ) -> Binding<String> {
        Binding(get: { model[keyPath: shown] }, set: { model[keyPath: stored] = $0 })
    }

    /// The picker's colour of `shown`, saved as an `#RRGGBB` override in `stored`.
    func colour(
        _ shown: KeyPath<CaptionsModel, String>,
        _ stored: ReferenceWritableKeyPath<CaptionsModel, String?>
    ) -> Binding<Color> {
        Binding(
            get: { Color(nsColor: CaptionsModel.colour(model[keyPath: shown]) ?? .white) },
            set: { picked in
                guard let hex = CaptionsModel.hex(NSColor(picked)) else { return }
                model[keyPath: stored] = hex
            })
    }
}

/// `#RRGGBB` as typed into a colour code field: any case, with or without `#`; anything else
/// is refused, so the field shows the colour it had.
struct HexColourFormat: ParseableFormatStyle {
    struct Strategy: ParseStrategy {
        func parse(_ value: String) throws -> String {
            guard let hex = CaptionsModel.typedHex(value) else { throw CocoaError(.formatting) }
            return hex
        }
    }

    var parseStrategy: Strategy { Strategy() }

    func format(_ value: String) -> String { value }
}

/// One chip per speaker under the playback controls (plan version 2): each shows or hides that
/// speaker's captions and icon.
struct SpeakerChips: View {
    @Bindable var model: CaptionsModel

    struct Chip: Identifiable {
        /// Characters of a name shown on its chip; longer names end in "…".
        static let shownCharacters = 8

        let id: String
        let name: String
        let colour: String

        var label: String {
            name.count > Self.shownCharacters
                ? String(name.prefix(Self.shownCharacters)) + "…" : name
        }
    }

    var body: some View {
        if !chips.isEmpty {
            HStack(spacing: 8) {
                ForEach(chips) { chip in
                    Toggle(
                        isOn: Binding(
                            get: { model.isShowing(chip.id) }, set: { model.show(chip.id, $0) })
                    ) {
                        Label(chip.label, systemImage: "circle.fill")
                            .foregroundStyle(
                                Color(nsColor: CaptionsModel.colour(chip.colour) ?? .gray))
                    }
                    .toggleStyle(.button)
                    .controlSize(.large)
                    // Its whole label, never squeezed by the row; a long name shows in full here.
                    .fixedSize()
                    .help("\(chip.name)の字幕を表示/非表示")
                    .accessibilityLabel("話者 \(chip.name) の字幕を表示")
                }
                Spacer()
            }
        }
    }

    /// One chip per speaker in lane order, then 未割当 when some speech has no speaker.
    var chips: [Chip] {
        model.speakers.map { Chip(id: $0.id, name: $0.name, colour: $0.colorBottom) }
            + (model.hasUnassigned
                ? [Chip(id: CaptionPlan.unassigned, name: "未割当", colour: "#9A9A9A")] : [])
    }
}
