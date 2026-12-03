import AppKit
import CaptionRender
import CryptoKit
import SwiftUI
import TranscriptCore
import UniformTypeIdentifiers

/// 字幕の編集: the titles at the playhead (text and speaker, or split into captions of their
/// own), captions inserted at the playhead, the rows block's position, the
/// space between rows, each speaker icon's image, place and size, the names' look under the
/// icons, the title logo and the text logo, saved beside the plan as `CaptionEdits`
/// (`<stem>.caption-edits.json`, chosen images copied beside it). The viewers and caption-burn
/// apply them when they read the plan; the plan itself and the movie stay as published.
struct CaptionEditButton: View {
    let captions: CaptionsModel
    let seconds: Double
    /// Runs after an edit is saved, so the transcript list is rebuilt from the new edits too.
    var saved: () -> Void = {}
    @State private var editing: CaptionEditDraft?
    @State private var replacing: CaptionBatchDraft?

    var body: some View {
        if let movie = captions.movie, captions.captions != nil {
            HStack(spacing: 0) {
                Button {
                    do {
                        editing = try CaptionEditDraft(movie: movie, seconds: seconds)
                    } catch {
                        captions.report("字幕の編集を開けません: \(error)")
                    }
                } label: {
                    Label("字幕を編集", systemImage: "character.cursor.ibeam")
                        .labelStyle(.iconOnly)
                        .font(.title2)
                        .frame(width: Chrome.hit, height: Chrome.hit)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.borderless)
                .help("再生位置の字幕の文字・話者・分割、字幕の挿入、字幕ブロックの位置、話者の間隔、アイコン・名前・ロゴ・文字ロゴ")
                .accessibilityLabel("字幕を編集")
                .accessibilityIdentifier("captions-edit")
                .sheet(item: $editing) { draft in
                    CaptionEditSheet(draft: draft) {
                        captions.reload()
                        saved()
                    }
                }
                // 字幕の一括置換: the whole movie's captions, previewed and undoable
                // (user, 2026-11-26).
                Button {
                    do {
                        let draft = try CaptionBatchDraft(movie: movie)
                        draft.reload = {
                            captions.reload()
                            saved()
                        }
                        replacing = draft
                    } catch {
                        captions.report("字幕の一括置換を開けません: \(error)")
                    }
                } label: {
                    Label("字幕を一括置換", systemImage: "text.badge.checkmark")
                        .labelStyle(.iconOnly)
                        .font(.title2)
                        .frame(width: Chrome.hit, height: Chrome.hit)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.borderless)
                .help("この動画の字幕すべてを検索して置換します（置換前後の確認、何度でも、元に戻せます）")
                .accessibilityLabel("字幕を一括置換")
                .accessibilityIdentifier("captions-batch-replace")
                .sheet(item: $replacing) { draft in
                    CaptionBatchReplaceSheet(draft: draft)
                }
            }
        }
    }
}

/// The raw plan, the saved edits and what the sheet changes, for one movie.
@MainActor @Observable
final class CaptionEditDraft: Identifiable {
    struct Line: Identifiable {
        let id: Int
        let title: MotionCaptionTitle
        var text: String
        var speaker: String
        /// The captions this title is split into; nil keeps it whole.
        var parts: [CaptionEdits.Piece]?
        /// Graphemes of `text` before the split.
        var splitAt: Int
        /// The title's move from its place (pixels, y down).
        var dx = 0
        var dy = 0
    }

    let movie: URL
    let plan: CaptionPlan
    var edits: CaptionEdits
    var lines: [Line]
    /// Every inserted caption, and which of them the sheet shows (those at the playhead).
    var added: [CaptionEdits.Piece]
    var shownAdded: [Int]
    /// The playhead's frame.
    let frame: Int
    var issue: String?

    var url: URL { DeliveryCaptions.sibling(of: movie, CaptionEdits.suffix) }
    var speakers: [CaptionSpeaker] { plan.speakers ?? [] }

    init(movie: URL, seconds: Double) throws {
        self.movie = movie
        plan = try CaptionPlan.decode(Data(contentsOf: DeliveryCaptions.planURL(for: movie)))
        let url = DeliveryCaptions.sibling(of: movie, CaptionEdits.suffix)
        let loaded =
            FileManager.default.fileExists(atPath: url.path)
            ? try CaptionEdits.decode(Data(contentsOf: url)) : CaptionEdits()
        edits = loaded
        let frame = Int(seconds * Double(plan.rate))
        self.frame = frame
        let saved = loaded.titles
        let plan = plan
        let showing = { (start: Int, end: Int) in start <= frame && frame < end }
        lines = plan.titles.enumerated()
            .compactMap { index, title in
                let edit = saved.first { $0.matches(title) }
                if edit?.removed == true { return nil }
                guard
                    showing(title.startFrame, title.endFrame)
                        || edit?.parts?.contains(where: { showing($0.startFrame, $0.endFrame) })
                            == true
                else { return nil }
                let text = edit?.newText ?? title.text
                return Line(
                    id: index, title: title, text: text,
                    speaker: edit?.newSpeaker ?? title.speaker ?? CaptionPlan.unassigned,
                    parts: edit?.parts, splitAt: max(1, text.count / 2),
                    dx: edit?.dx ?? 0, dy: edit?.dy ?? 0)
            }
        let added = loaded.added ?? []
        self.added = added
        shownAdded = added.indices.filter { showing(added[$0].startFrame, added[$0].endFrame) }
    }

    /// `line` split after its `splitAt` graphemes at the playhead (inside the title): the first
    /// part shown until then, the second from then, both by the line's speaker.
    func split(_ line: inout Line, handingOver: Bool = false) {
        let graphemes = Array(line.text)
        let title = line.title
        guard graphemes.count >= 2, title.endFrame - title.startFrame >= 2 else { return }
        let cut = min(max(line.splitAt, 1), graphemes.count - 1)
        let at = min(max(frame, title.startFrame + 1), title.endFrame - 1)
        let speaker = line.speaker == CaptionPlan.unassigned ? nil : line.speaker
        line.parts = [
            .init(
                text: String(graphemes[..<cut]), speaker: speaker, startFrame: title.startFrame,
                endFrame: at),
            .init(
                text: String(graphemes[cut...]),
                speaker: handingOver
                    ? speakers.first(where: { $0.id != line.speaker })?.id ?? speaker : speaker,
                startFrame: at, endFrame: title.endFrame),
        ]
    }

    /// A new caption at the playhead for the first speaker, shown for two seconds or until that
    /// speaker's next title; its text is typed in the sheet.
    func insert() {
        let speaker = speakers.first?.id
        let next =
            plan.titles.filter { $0.speaker == speaker && $0.startFrame > frame }.map(\.startFrame)
            .min() ?? plan.frames
        let end = min(frame + 2 * plan.rate, next, plan.frames)
        guard end > frame else {
            issue = "ここには字幕を挿入できません（動画の終わりか次の字幕の直前）"
            return
        }
        added.append(.init(text: "", speaker: speaker, startFrame: frame, endFrame: end))
        shownAdded.append(added.count - 1)
    }

    func removeAdded(_ index: Int) {
        guard added.indices.contains(index) else { return }
        added.remove(at: index)
        shownAdded = shownAdded.filter { $0 != index }.map { $0 > index ? $0 - 1 : $0 }
    }

    /// The plan title is not shown again. A later save keeps the omission.
    func deleteLine(_ id: Int) {
        guard let index = lines.firstIndex(where: { $0.id == id }) else { return }
        let line = lines.remove(at: index)
        edits.titles.removeAll { $0.matches(line.title) }
        edits.titles.append(
            .init(
                startFrame: line.title.startFrame, speaker: line.title.speaker,
                text: line.title.text,
                removed: true))
    }

    /// One part of a split is dropped. The last part drops the whole title.
    func deletePart(_ id: Int, at part: Int) {
        guard let index = lines.firstIndex(where: { $0.id == id }), var parts = lines[index].parts,
            parts.indices.contains(part)
        else { return }
        parts.remove(at: part)
        if parts.isEmpty {
            deleteLine(id)
        } else {
            lines[index].parts = parts
        }
    }

    func icon(_ speaker: String) -> CaptionEdits.Icon { edits.icons[speaker] ?? .init() }

    /// The caption block's width as a share of the frame: what the side margins leave.
    var blockWidth: Double {
        get { 100 - (edits.safeLeftPercent ?? 0) - (edits.safeRightPercent ?? 0) }
        set {
            let margin = max(0, (100 - newValue) / 2)
            edits.safeLeftPercent = margin
            edits.safeRightPercent = margin
        }
    }

    /// The names' look, starting from the plan style when the edits have none yet.
    var label: CaptionEdits.Label {
        get { edits.label ?? .init() }
        set { edits.label = newValue }
    }

    /// Copies `image` beside the movie under a name of its content, so an edit never overwrites
    /// another image, and returns that name and its SHA-256.
    func adopt(_ image: URL, as role: String) throws -> (name: String, digest: String) {
        let data = try Data(contentsOf: image)
        guard NSImage(data: data) != nil else { throw CaptionEditError.notAnImage }
        let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        let stem = movie.deletingPathExtension().lastPathComponent
        let ext = image.pathExtension.isEmpty ? "png" : image.pathExtension.lowercased()
        let name = "\(stem).\(role)-\(digest.prefix(12)).\(ext)"
        let target = movie.deletingLastPathComponent().appending(path: name)
        if !FileManager.default.fileExists(atPath: target.path) {
            try data.write(to: target, options: .withoutOverwriting)
        }
        return (name, digest)
    }

    /// The text logo's style with one plan-style key changed (a plan style's JSON key).
    func setBannerStyle(_ key: String, _ value: Any) {
        guard let style = edits.banner?.style.replacing(key, with: value) else { return }
        edits.banner?.style = style
    }

    /// The text logo at `size`, every outline and the shadow scaled with it.
    func setBannerSize(_ size: Double) {
        guard let style = edits.banner?.style, style.fontSize > 0, size > 0 else { return }
        let factor = size / style.fontSize
        setBannerStyle("fontSize", size)
        for (key, value) in [
            ("faceGrow", style.faceGrow), ("keyline", style.keyline),
            ("whiteBorder", style.whiteBorder), ("rim", style.rim),
            ("shadowOffsetY", style.shadowOffsetY), ("shadowSigma", style.shadowSigma),
        ] {
            setBannerStyle(key, value * factor)
        }
    }

    /// A first text logo in the captions' style at the top centre.
    func addBanner() {
        edits.banner = .init(
            text: "タイトル", top: (Double(plan.height) * 0.025).rounded(), style: plan.style)
    }

    /// A chosen icon image for `speaker`, drawn in place of the plan's.
    func replaceIcon(_ speaker: String, with image: URL) throws {
        let adopted = try adopt(image, as: "speaker-\(speaker)")
        setIcon(speaker) {
            $0.image = adopted.name
            $0.imageSha256 = adopted.digest
        }
    }

    /// A chosen logo image; a first logo is placed at the top centre, 60% of the width.
    func replaceLogo(with image: URL) throws {
        let adopted = try adopt(image, as: "logo")
        guard let picture = NSImage(contentsOf: image), picture.size.width > 0 else {
            throw CaptionEditError.notAnImage
        }
        let box =
            edits.logo.map { logo in
                [
                    logo.box[0], logo.box[1], logo.box[2],
                    Int((Double(logo.box[2]) * picture.size.height / picture.size.width).rounded()),
                ]
            }
            ?? {
                let width = Int(Double(plan.width) * 0.6)
                return [
                    (plan.width - width) / 2, Int(Double(plan.height) * 0.025), width,
                    Int((Double(width) * picture.size.height / picture.size.width).rounded()),
                ]
            }()
        edits.logo = .init(image: adopted.name, imageSha256: adopted.digest, box: box)
    }

    /// The logo box scaled about its top centre, its shape kept.
    func scaleLogo(to width: Int) {
        guard var logo = edits.logo, logo.box[2] > 0 else { return }
        let height = Int((Double(logo.box[3]) * Double(width) / Double(logo.box[2])).rounded())
        logo.box = [logo.box[0] + (logo.box[2] - width) / 2, logo.box[1], width, max(1, height)]
        edits.logo = logo
    }

    /// Every edit undone (splits and inserted captions too) except the logos, the names' look,
    /// the margins and 字幕アニメーション, which the pipeline set up.
    func clear() {
        added = []
        shownAdded = []
        for index in lines.indices {
            lines[index].parts = nil
            (lines[index].dx, lines[index].dy) = (0, 0)
        }
        edits = CaptionEdits(
            logo: edits.logo, label: edits.label, banner: edits.banner,
            safeLeftPercent: edits.safeLeftPercent, safeRightPercent: edits.safeRightPercent,
            safeTopPercent: edits.safeTopPercent, safeBottomPercent: edits.safeBottomPercent,
            typeOn: edits.typeOn)
    }

    func setIcon(_ speaker: String, _ change: (inout CaptionEdits.Icon) -> Void) {
        var icon = self.icon(speaker)
        change(&icon)
        edits.icons[speaker] = icon == .init() ? nil : icon
    }

    /// The edits with these lines' changes; a line back to its plan text and speaker drops out.
    func merged() -> CaptionEdits {
        var merged = edits
        for line in lines {
            let title = line.title
            merged.titles.removeAll { $0.matches(title) }
            if let parts = line.parts {
                merged.titles.append(
                    .init(
                        startFrame: title.startFrame, speaker: title.speaker, text: title.text,
                        parts: parts.map(Self.trimmed)))
                continue
            }
            let speaker = line.speaker == CaptionPlan.unassigned ? nil : line.speaker
            let text = line.text.trimmingCharacters(in: .whitespacesAndNewlines)
            guard text != title.text || speaker != title.speaker || line.dx != 0 || line.dy != 0
            else { continue }
            merged.titles.append(
                .init(
                    startFrame: title.startFrame, speaker: title.speaker, text: title.text,
                    newText: text == title.text || text.isEmpty ? nil : text,
                    newSpeaker: speaker == title.speaker ? nil : speaker,
                    dx: line.dx == 0 ? nil : line.dx, dy: line.dy == 0 ? nil : line.dy))
        }
        merged.added = added.isEmpty ? nil : added.map(Self.trimmed)
        return merged
    }

    static func trimmed(_ piece: CaptionEdits.Piece) -> CaptionEdits.Piece {
        var piece = piece
        piece.text = piece.text.trimmingCharacters(in: .whitespacesAndNewlines)
        return piece
    }

    /// Writes the edits once they apply to the plan; false (with `issue`) otherwise.
    func save() -> Bool {
        let merged = merged()
        do {
            for font in [merged.label?.fontName, merged.banner?.style.fontName].compactMap({ $0 })
            where NSFont(name: font, size: 12) == nil {
                throw CaptionEditError.noFont(font)
            }
            let pieces = (merged.added ?? []) + merged.titles.flatMap { $0.parts ?? [] }
            if pieces.contains(where: { $0.text.isEmpty }) { throw CaptionEditError.noText }
            _ = try CaptionEdits.decode(merged.encoded()).applied(to: plan)
            if merged.isEmpty {
                try CaptionEdits.remove(beside: movie)
            } else {
                try merged.store(beside: movie)
            }
            edits = merged
            return true
        } catch {
            issue = "保存できません: \(error)"
            return false
        }
    }
}

enum CaptionEditError: Error, CustomStringConvertible {
    case notAnImage
    case noFont(String)
    case noText

    var description: String {
        switch self {
        case .noText: "分割・挿入した字幕に文字を入れてください"
        case .notAnImage: "画像として読めません"
        case .noFont(let name): "フォント \(name) がありません（PostScript 名で指定）"
        }
    }
}

struct CaptionEditSheet: View {
    @Bindable var draft: CaptionEditDraft
    let saved: () -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        // The sections scroll (the clipped panel of 11-12); 保存 stays below them, always shown.
        VStack(spacing: 0) {
            ScrollView { content.padding() }
            Divider()
            footer.padding()
        }
        .frame(width: 560, height: Self.height)
    }

    /// Most of the screen's height: the sections are long, and a short sheet hid 保存 (user, 11-12).
    static var height: CGFloat {
        ((NSScreen.main?.visibleFrame.height ?? 900) * 0.85).rounded()
    }

    /// The issue, if any, and the buttons that end the edit.
    var footer: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let issue = draft.issue {
                Text(issue).foregroundStyle(.red).font(.caption)
            }
            HStack {
                Button("編集をすべて消す") { draft.clear() }
                    .help("ロゴ・文字ロゴ・名前の書式・セーフゾーン・字幕アニメーションは残します")
                Spacer()
                Button("キャンセル") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("保存") {
                    if draft.save() {
                        saved()
                        dismiss()
                    }
                }
                .keyboardShortcut(.defaultAction)
            }
        }
    }

    var content: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("字幕の編集").font(.headline)
            if draft.lines.isEmpty {
                Text("再生位置に字幕はありません").foregroundStyle(.secondary)
            }
            ForEach($draft.lines) { $line in
                if let parts = line.parts {
                    GroupBox("分割した字幕") {
                        VStack(alignment: .leading) {
                            ForEach(parts.indices, id: \.self) { index in
                                pieceEditor(
                                    Binding(
                                        get: { $line.wrappedValue.parts?[index] ?? parts[index] },
                                        set: { $line.wrappedValue.parts?[index] = $0 }),
                                    name: "分割 \(index + 1)")
                                Button("この分割を削除") { draft.deletePart(line.id, at: index) }
                                Divider()
                            }
                            Button("分割を戻す") { line.parts = nil }
                        }
                    }
                } else {
                    VStack(alignment: .leading) {
                        // Segments, never a pop-up menu: a non-ASCII menu item traps when
                        // highlighted (crash of 2026-11-03). Every title has a speaker.
                        if !draft.speakers.isEmpty {
                            Picker("話者", selection: $line.speaker) {
                                ForEach(draft.speakers, id: \.id) { Text($0.name).tag($0.id) }
                            }
                            .pickerStyle(.segmented)
                            .labelsHidden()
                            .accessibilityLabel("字幕の話者")
                        }
                        TextField("字幕", text: $line.text, axis: .vertical)
                            .lineLimit(1...6)
                            .shiftReturnInsertsLine()
                            .accessibilityLabel("字幕の文字")
                        Grid(alignment: .leading) {
                            stepperRow("字幕の左右", $line.dx, step: 4)
                            stepperRow("字幕の上下（下へ +）", $line.dy, step: 4)
                        }
                        splitRow($line)
                        Button("字幕を削除") { draft.deleteLine(line.id) }
                            .help("この字幕を表示しない。保存すると残ります")
                    }
                }
            }
            insertSection
            Divider()
            // Without speakers the captions' own 位置 (横/縦 px) moves the block.
            if !draft.speakers.isEmpty {
                Grid(alignment: .leading) {
                    stepperRow("ブロックの左右", $draft.edits.offsetX, step: 8)
                    stepperRow("ブロックの上下", $draft.edits.offsetY, step: 8)
                    stepperRow("話者の間隔", $draft.edits.spacing, step: 4)
                }
            }
            // The caption block's width is its side margins' other side (user, 2026-12-01).
            GridRow {
                Text("字幕の幅")
                Slider(
                    value: Binding(
                        get: { draft.blockWidth }, set: { draft.blockWidth = $0 }),
                    in: 40...100)
                Text(String(format: "%.0f%%", draft.blockWidth)).monospacedDigit()
            }
            .accessibilityLabel("字幕の幅")
            ForEach(draft.speakers.filter { $0.iconBox != nil }, id: \.id) { speaker in
                GroupBox(speaker.name + " のアイコン") {
                    Grid(alignment: .leading) {
                        stepperRow(
                            "左右",
                            Binding(
                                get: { draft.icon(speaker.id).dx },
                                set: { value in draft.setIcon(speaker.id) { $0.dx = value } }),
                            step: 4)
                        stepperRow(
                            "上下",
                            Binding(
                                get: { draft.icon(speaker.id).dy },
                                set: { value in draft.setIcon(speaker.id) { $0.dy = value } }),
                            step: 4)
                        GridRow {
                            Text("画像")
                            HStack {
                                Button("画像を選ぶ…") {
                                    choose { try draft.replaceIcon(speaker.id, with: $0) }
                                }
                                if draft.icon(speaker.id).image != nil {
                                    Button("元の画像") {
                                        draft.setIcon(speaker.id) {
                                            $0.image = nil
                                            $0.imageSha256 = nil
                                        }
                                    }
                                }
                            }
                        }
                        GridRow {
                            Text("大きさ（名前も比例）")
                            Slider(
                                value: Binding(
                                    get: { draft.icon(speaker.id).scale },
                                    set: { value in
                                        draft.setIcon(speaker.id) { $0.scale = value }
                                    }),
                                in: 0.25...3)
                            Text(String(format: "%.0f%%", draft.icon(speaker.id).scale * 100))
                                .monospacedDigit()
                        }
                    }
                }
            }
            if draft.speakers.contains(where: { $0.iconBox != nil }) { labelSection }
            bannerSection
            logoSection
        }
    }

    /// Where to split a line (graphemes before the cut, shown as 前｜後) and the button that
    /// splits it at the playhead.
    func splitRow(_ line: Binding<CaptionEditDraft.Line>) -> some View {
        let graphemes = Array(line.wrappedValue.text)
        let cut = min(max(line.wrappedValue.splitAt, 1), max(graphemes.count - 1, 1))
        return HStack {
            Stepper(value: line.splitAt, in: 1...max(graphemes.count - 1, 1)) {
                Text(String(graphemes.prefix(cut)) + "｜" + String(graphemes.dropFirst(cut)))
                    .lineLimit(1)
            }
            .accessibilityLabel("分割する位置（文字）")
            Button("再生位置で分割") { draft.split(&line.wrappedValue) }
                .disabled(graphemes.count < 2)
                .help("区切りの前を今の字幕の始まりから再生位置まで、後ろを再生位置から終わりまでに分けます")
            if draft.speakers.count > 1 {
                Button("後ろを別の話者に") { draft.split(&line.wrappedValue, handingOver: true) }
                    .disabled(graphemes.count < 2)
                    .help("再生位置で分割し、後ろをもう一人の話者の字幕にします（文字・時刻は分割のあとで直せます）")
            }
        }
    }

    /// The inserted captions at the playhead, and the button that inserts one there.
    var insertSection: some View {
        GroupBox("挿入した字幕") {
            VStack(alignment: .leading) {
                ForEach(draft.shownAdded, id: \.self) { index in
                    pieceEditor(
                        Binding(
                            get: {
                                draft.added.indices.contains(index)
                                    ? draft.added[index]
                                    : .init(text: "", speaker: nil, startFrame: 0, endFrame: 1)
                            },
                            set: { value in
                                if draft.added.indices.contains(index) {
                                    draft.added[index] = value
                                }
                            }),
                        name: "挿入")
                    Button("この字幕を削除") { draft.removeAdded(index) }
                    Divider()
                }
                Button("再生位置に字幕を挿入") { draft.insert() }
                    .help("文字認識の無いところにも、再生位置から表示する字幕を足します")
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    /// One caption of its own: speaker, text, when it shows and where (from its row).
    func pieceEditor(_ piece: Binding<CaptionEdits.Piece>, name: String) -> some View {
        VStack(alignment: .leading) {
            if !draft.speakers.isEmpty {
                Picker(
                    "話者",
                    selection: Binding(
                        get: { piece.wrappedValue.speaker ?? CaptionPlan.unassigned },
                        set: { piece.wrappedValue.speaker = $0 })
                ) {
                    ForEach(draft.speakers, id: \.id) { Text($0.name).tag($0.id) }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .accessibilityLabel("\(name)の話者")
            }
            TextField("字幕の文字", text: piece.text, axis: .vertical)
                .lineLimit(1...6)
                .shiftReturnInsertsLine()
                .accessibilityLabel("\(name)の文字")
            Grid(alignment: .leading) {
                frameRow("表示開始", piece.startFrame, of: name)
                frameRow("表示終了", piece.endFrame, of: name)
                stepperRow("左右", piece.dx, step: 4)
                stepperRow("上下（下へ +）", piece.dy, step: 4)
            }
        }
    }

    /// A frame of the movie, stepped by a tenth of a second or set to the playhead.
    func frameRow(_ title: String, _ value: Binding<Int>, of owner: String) -> some View {
        let rate = draft.plan.rate
        return GridRow {
            Text(title)
            HStack {
                Stepper(value: value, in: 0...draft.plan.frames, step: max(1, rate / 10)) {
                    Text(Self.clock(value.wrappedValue, rate: rate)).monospacedDigit()
                }
                .accessibilityLabel("\(owner)の\(title)")
                Button("再生位置") { value.wrappedValue = draft.frame }
                    .accessibilityLabel("\(owner)の\(title)を再生位置に")
            }
        }
    }

    /// `m:ss.s` of a frame.
    static func clock(_ frame: Int, rate: Int) -> String {
        let seconds = Double(frame) / Double(max(rate, 1))
        return "\(Int(seconds) / 60):"
            + String(format: "%04.1f", seconds.truncatingRemainder(dividingBy: 60))
    }

    /// Picks an image file and hands it to `use`; a failure is shown in the sheet.
    func choose(_ use: (URL) throws -> Void) {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.png, .jpeg, .heic, .tiff]
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do { try use(url) } catch { draft.issue = "画像を使えません: \(error)" }
    }

    /// The names under the icons, drawn in the captions' style at a share of the icon's width.
    var labelSection: some View {
        GroupBox("名前（アイコンの下）") {
            Grid(alignment: .leading) {
                GridRow {
                    Text("名前を描く")
                    Toggle(
                        "名前を描く",
                        isOn: Binding(
                            get: { draft.edits.label != nil },
                            set: { draft.edits.label = $0 ? .init() : nil })
                    )
                    .labelsHidden()
                }
                if draft.edits.label != nil {
                    GridRow {
                        Text("大きさ（アイコン比）")
                        Slider(value: $draft.label.share, in: 0.08...0.4)
                        Text(String(format: "%.0f%%", draft.label.share * 100)).monospacedDigit()
                    }
                    GridRow {
                        Text("書体（PostScript 名）")
                        TextField(
                            "字幕と同じ",
                            text: Binding(
                                get: { draft.label.fontName ?? "" },
                                set: { draft.label.fontName = $0.isEmpty ? nil : $0 }))
                    }
                    colourRow("上の色", labelColour(\.colorTop), empty: "話者の色", of: "名前")
                    colourRow("下の色", labelColour(\.colorBottom), empty: "話者の色", of: "名前")
                    lengthRow("黒い縁", labelLength(\.keyline, draft.plan.style.keyline), of: "名前")
                    lengthRow(
                        "白い縁", labelLength(\.whiteBorder, draft.plan.style.whiteBorder), of: "名前")
                    lengthRow("外側の黒", labelLength(\.rim, draft.plan.style.rim), of: "名前")
                    GridRow {
                        Text("影の濃さ")
                        Slider(
                            value: Binding(
                                get: {
                                    draft.label.shadowOpacity ?? draft.plan.style.shadowOpacity
                                },
                                set: { draft.label.shadowOpacity = $0 }),
                            in: 0...1)
                    }
                }
            }
        }
    }

    func labelColour(_ key: WritableKeyPath<CaptionEdits.Label, String?>) -> Binding<String?> {
        Binding(get: { draft.label[keyPath: key] }, set: { draft.label[keyPath: key] = $0 })
    }

    func labelLength(_ key: WritableKeyPath<CaptionEdits.Label, Double?>, _ base: Double)
        -> Binding<Double>
    {
        Binding(get: { draft.label[keyPath: key] ?? base }, set: { draft.label[keyPath: key] = $0 })
    }

    /// A colour as `#RRGGBB`; empty keeps `empty` (the speaker's or the style's).
    func colourRow(_ title: String, _ value: Binding<String?>, empty: String, of owner: String)
        -> some View
    {
        GridRow {
            Text(title)
            TextField(
                empty,
                text: Binding(
                    get: { value.wrappedValue ?? "" },
                    set: { value.wrappedValue = $0.isEmpty ? nil : $0.uppercased() })
            )
            .accessibilityLabel("\(owner)の\(title)（#RRGGBB、空なら\(empty)）")
        }
    }

    /// An outline width in canvas pixels.
    func lengthRow(_ title: String, _ value: Binding<Double>, of owner: String) -> some View {
        GridRow {
            Text(title)
            Stepper(value: value, in: 0...40, step: 0.5) {
                Text(String(format: "%.1f px", value.wrappedValue)).monospacedDigit()
            }
            .accessibilityLabel("\(owner)の\(title)")
        }
    }

    /// One plan-style length of the text logo.
    func bannerLength(_ key: KeyPath<MotionCaptionStyle, Double>, _ name: String) -> Binding<Double>
    {
        Binding(
            get: { draft.edits.banner?.style[keyPath: key] ?? 0 },
            set: { draft.setBannerStyle(name, $0) })
    }

    func bannerColour(_ key: KeyPath<MotionCaptionStyle, String>, _ name: String)
        -> Binding<String?>
    {
        Binding(
            get: { draft.edits.banner?.style[keyPath: key] },
            set: { value in value.map { draft.setBannerStyle(name, $0) } })
    }

    /// The text logo: drawn like a caption for the whole movie, the same look controls as the
    /// names (font, size, colours, outlines, shadow) and its place.
    var bannerSection: some View {
        GroupBox("文字ロゴ（字幕と同じ描き方で上に重ねる）") {
            Grid(alignment: .leading) {
                GridRow {
                    Text("文字ロゴを描く")
                    Toggle(
                        "文字ロゴを描く",
                        isOn: Binding(
                            get: { draft.edits.banner != nil },
                            set: { shown in
                                if shown { draft.addBanner() } else { draft.edits.banner = nil }
                            })
                    )
                    .labelsHidden()
                }
                if let banner = draft.edits.banner {
                    GridRow {
                        Text("文字")
                        TextField(
                            "文字",
                            text: Binding(
                                get: { banner.text }, set: { draft.edits.banner?.text = $0 })
                        )
                        .accessibilityLabel("文字ロゴの文字")
                    }
                    GridRow {
                        Text("書体（PostScript 名）")
                        TextField(
                            "書体",
                            text: Binding(
                                get: { banner.style.fontName },
                                set: { draft.setBannerStyle("fontName", $0) })
                        )
                        .accessibilityLabel("文字ロゴの書体")
                    }
                    GridRow {
                        Text("大きさ（縁と影も比例）")
                        Stepper(
                            value: Binding(
                                get: { banner.style.fontSize }, set: { draft.setBannerSize($0) }),
                            in: 8...400, step: 4
                        ) {
                            Text(String(format: "%.0f px", banner.style.fontSize)).monospacedDigit()
                        }
                        .accessibilityLabel("文字ロゴの大きさ")
                    }
                    colourRow(
                        "上の色", bannerColour(\.gradientTop, "gradientTop"), empty: "今の色",
                        of: "文字ロゴ")
                    colourRow(
                        "下の色", bannerColour(\.gradientBottom, "gradientBottom"), empty: "今の色",
                        of: "文字ロゴ")
                    lengthRow("黒い縁", bannerLength(\.keyline, "keyline"), of: "文字ロゴ")
                    lengthRow("白い縁", bannerLength(\.whiteBorder, "whiteBorder"), of: "文字ロゴ")
                    lengthRow("外側の黒", bannerLength(\.rim, "rim"), of: "文字ロゴ")
                    GridRow {
                        Text("影の濃さ")
                        Slider(value: bannerLength(\.shadowOpacity, "shadowOpacity"), in: 0...1)
                            .accessibilityLabel("文字ロゴの影の濃さ")
                    }
                    stepperRow(
                        "左右（中央から）",
                        Binding(
                            get: { Int(banner.x) }, set: { draft.edits.banner?.x = Double($0) }),
                        step: 8)
                    stepperRow(
                        "上端",
                        Binding(
                            get: { Int(banner.top) }, set: { draft.edits.banner?.top = Double($0) }),
                        step: 8)
                }
            }
        }
    }

    /// The title logo: its image, place and width (its shape kept).
    var logoSection: some View {
        GroupBox("ロゴ（動画の上に重ねる）") {
            Grid(alignment: .leading) {
                GridRow {
                    Text("画像")
                    HStack {
                        Button("画像を選ぶ…") { choose { try draft.replaceLogo(with: $0) } }
                        if draft.edits.logo != nil {
                            Button("ロゴを外す") { draft.edits.logo = nil }
                        }
                    }
                }
                if let logo = draft.edits.logo {
                    stepperRow(
                        "左右",
                        Binding(get: { logo.box[0] }, set: { draft.edits.logo?.box[0] = $0 }),
                        step: 8)
                    stepperRow(
                        "上下",
                        Binding(get: { logo.box[1] }, set: { draft.edits.logo?.box[1] = $0 }),
                        step: 8)
                    stepperRow(
                        "幅",
                        Binding(get: { logo.box[2] }, set: { draft.scaleLogo(to: max(16, $0)) }),
                        step: 16)
                }
            }
        }
    }

    func stepperRow(_ title: String, _ value: Binding<Int>, step: Int) -> some View {
        GridRow {
            Text(title)
            Stepper(value: value, in: -1000...1000, step: step) {
                Text("\(value.wrappedValue) px").monospacedDigit()
            }
            .accessibilityLabel(title)
        }
    }
}

extension View {
    /// Shift+Return types a line break, as Option+Return does in a text field; Return alone still
    /// ends the edit (保存 is the default button).
    func shiftReturnInsertsLine() -> some View {
        onKeyPress(.return, phases: .down) { press in
            guard press.modifiers.contains(.shift) else { return .ignored }
            NSApp.sendAction(
                #selector(NSTextView.insertNewlineIgnoringFieldEditor(_:)), to: nil, from: nil)
            return .handled
        }
    }
}
