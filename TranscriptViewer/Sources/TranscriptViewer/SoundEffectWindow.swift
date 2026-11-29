import AVFoundation
import AppKit
import SwiftUI
import TranscriptCore

/// Plays one library sound in the sound-effects window, so a person hears it before placing it.
@MainActor
enum SEPreview {
    private static var player: AVAudioPlayer?

    /// Starts `url` if it decodes. False when the file cannot play.
    static func play(_ url: URL) -> Bool {
        guard let made = try? AVAudioPlayer(contentsOf: url), made.prepareToPlay(),
            made.duration > 0
        else { return false }
        player?.stop()
        player = made
        made.play()
        return true
    }

    static func canStart(_ url: URL) -> Bool {
        guard let made = try? AVAudioPlayer(contentsOf: url) else { return false }
        return made.prepareToPlay() && made.duration > 0
    }
}

/// Where a click, drop or drag on the group timeline lands, in source-movie seconds, and the steps
/// the window shows so the registration flow is read instead of guessed (user, 2026-12-01).
enum SEPlacement {
    /// What the window tells a person to do, in order.
    static let steps = ["効果音を選ぶ", "波形をクリックかドロップで置く", "印をドラッグで動かす"]

    /// The second at `fraction` (0...1) of a `duration`-second movie, clamped to the movie.
    static func seconds(fraction: Double, duration: Double) -> Double {
        guard duration > 0, fraction.isFinite else { return 0 }
        return min(max(fraction, 0), 1) * duration
    }

    static func fraction(seconds: Double, duration: Double) -> Double {
        guard duration > 0, seconds.isFinite else { return 0 }
        return min(max(seconds / duration, 0), 1)
    }

    /// `seconds` moved by `points` of a `width`-point timeline.
    static func moved(seconds: Double, points: Double, width: Double, duration: Double) -> Double {
        guard duration > 0, width > 0, points.isFinite else { return max(0, seconds) }
        return Self.seconds(
            fraction: fraction(seconds: seconds, duration: duration) + points / width,
            duration: duration)
    }
}

/// The sound-effects window for the video being edited. It is a child of the video window and
/// floats above it, and it retargets when another video opens, so a placement never lands on the
/// movie that was open before (user, 2026-11-30, 2026-12-01).
@MainActor
enum SoundEffectWindow {
    private static var panel: NSPanel?
    /// The movie the panel currently edits; nil before the first open.
    private(set) static var movie: URL?
    static let title = "効果音"

    static func windowTitle(for movie: URL?) -> String {
        guard let movie else { return title }
        return "\(title) — \(movie.deletingPathExtension().lastPathComponent)"
    }

    static var panelTitle: String? { panel?.title }
    static var isOpen: Bool { panel?.isVisible == true }

    static func open(
        model: ExportModel, sounds: [SETrack], duration: Double, movie: URL?, parent: NSWindow?
    ) {
        // The panel is its own key window once focused, so the parent is never the panel itself.
        let target =
            (parent === panel ? parent?.parent : parent) ?? panel?.parent ?? NSApp.mainWindow
        let panel = self.panel ?? makePanel()
        self.panel = panel
        self.movie = movie
        panel.contentViewController = NSHostingController(
            rootView: SoundEffectWindowView(
                model: model, sounds: sounds, duration: duration, movie: movie))
        panel.title = windowTitle(for: movie)
        if let target { attach(panel, to: target) }
        panel.orderFrontRegardless()
    }

    /// Follows the open video: the same window shows the movie now being edited.
    static func refreshIfOpen(
        model: ExportModel, sounds: [SETrack], duration: Double, movie: URL?, parent: NSWindow?
    ) {
        guard isOpen else { return }
        open(model: model, sounds: sounds, duration: duration, movie: movie, parent: parent)
    }

    static func close() {
        if let panel { panel.parent?.removeChildWindow(panel) }
        panel?.close()
        panel = nil
        movie = nil
    }

    /// Whether the sound window is in front of `parent`: a child of the video window, or a
    /// floating panel sitting over that window's frame.
    static func isInFront(of parent: NSWindow) -> Bool {
        guard let panel, panel.isVisible, panel.level >= .floating else { return false }
        let child =
            panel.parent === parent
            && parent.childWindows?.contains { $0 === panel } == true
        return child || panel.frame.intersects(parent.frame)
    }

    private static func makePanel() -> NSPanel {
        let panel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 620, height: 640),
            styleMask: [.titled, .closable, .resizable, .utilityWindow],
            backing: .buffered, defer: false)
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        return panel
    }

    /// Child of the video window, kept floating. The frame is set only when the parent changes,
    /// so a person's resize survives reopening (user, 2026-12-01).
    private static func attach(_ panel: NSPanel, to parent: NSWindow) {
        if !parent.isVisible { parent.orderFront(nil) }
        if panel.parent !== parent {
            panel.parent?.removeChildWindow(panel)
            parent.addChildWindow(panel, ordered: .above)
            let frame = parent.frame
            panel.setFrame(
                NSRect(x: frame.midX - 310, y: frame.maxY - 700, width: 620, height: 640),
                display: true)
        }
        // addChildWindow copies the parent's level, which would put this behind the video.
        panel.level = .floating
    }
}

/// The sound-effects editor for one video and one of its groups: pick a sound, place it on the
/// group's timeline by click, drop or typed second, then drag its mark to fine-tune (user, 2026-12-01).
struct SoundEffectWindowView: View {
    @Bindable var model: ExportModel
    let sounds: [SETrack]
    let duration: Double
    let movie: URL?

    @State private var query = ""
    @State private var category: String?
    @State private var selected: String?
    @State private var gain = 1.0
    @State private var previewFailed = false
    @State private var needsSelection = false
    @State private var typed = ""

    private var categories: [String] { SELibrary.categories(sounds) }
    private var matches: [SETrack] {
        let pool = category.map { chosen in sounds.filter { $0.category == chosen } } ?? sounds
        return Array(SELibrary.search(pool, query: query).prefix(40))
    }
    private var videoName: String {
        movie?.deletingPathExtension().lastPathComponent ?? "この動画"
    }
    private var groupName: String {
        model.groups.indices.contains(model.selectedGroupIndex)
            ? model.groups[model.selectedGroupIndex].name : "1"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            header
            Text(SEPlacement.steps.joined(separator: " → "))
                .font(.caption)
                .foregroundStyle(.secondary)
                .accessibilityLabel("手順: " + SEPlacement.steps.joined(separator: "、"))
            SoundEffectTimelineView(
                model: model, sounds: sounds, duration: duration,
                place: { track, seconds in place(track, seconds) },
                needsSelection: { needsSelection = true })
            if needsSelection {
                warning("先に効果音を選んでください", label: "先に効果音を選んでください")
            }
            if previewFailed {
                warning("再生できません", label: "効果音を再生できません")
            }
            typedPlacement
            placedList
            Divider()
            libraryHeader
            libraryList
        }
        .padding(12)
        .frame(minWidth: 600, minHeight: 600)
    }

    private var header: some View {
        HStack(alignment: .top, spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text("この動画: \(videoName)")
                    .font(.headline)
                    .accessibilityLabel("この動画 \(videoName)")
                Text("グループ \(groupName) に登録 ・ 選択中: \(selected.map(title) ?? "なし")")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .accessibilityLabel(
                        "グループ \(groupName) に登録 ・ 選択中: \(selected.map(title) ?? "なし")")
            }
            Spacer()
            Button("選択中の音を再生") { play(selected) }
                .disabled(selected == nil)
                .accessibilityLabel("選択中の効果音を再生")
        }
    }

    /// The non-drag path: the same placement, typed, so nothing depends on a mouse gesture.
    private var typedPlacement: some View {
        HStack(spacing: 6) {
            Text("秒を指定して登録:")
                .font(.caption)
                .foregroundStyle(.secondary)
            TextField("秒", text: $typed)
                .frame(width: 72)
                .textFieldStyle(.roundedBorder)
                .accessibilityLabel("効果音を置く秒")
            Button("この秒に登録") {
                guard let seconds = typedSeconds else {
                    needsSelection = true
                    return
                }
                place(selected, seconds)
            }
            .disabled(selected == nil)
            Text("音量")
                .font(.caption2)
                .foregroundStyle(.secondary)
            Slider(value: $gain, in: 0...2)
                .frame(width: 90)
                .accessibilityLabel("次に置く効果音の音量")
            Text(String(format: "%.2f", gain))
                .font(.caption2.monospacedDigit())
                .foregroundStyle(.secondary)
            Spacer()
        }
    }

    private var placedList: some View {
        VStack(alignment: .leading, spacing: 3) {
            if model.groupSounds.isEmpty {
                Text("このグループには、まだ効果音がありません")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            ForEach(model.groupSounds) { sound in
                HStack(spacing: 6) {
                    Text(title(sound.track))
                        .font(.caption)
                        .frame(width: 140, alignment: .leading)
                    Text(String(format: "%.2f秒", sound.at))
                        .font(.caption.monospacedDigit())
                    Slider(
                        value: Binding(
                            get: { sound.gain },
                            set: { model.setGroupSoundGain($0, sound: sound.id) }), in: 0...2
                    )
                    .frame(width: 90)
                    .accessibilityLabel("\(title(sound.track))の音量")
                    if let file = sounds.first(where: { $0.id == sound.track })?.audioURL {
                        Button("再生") { previewFailed = !SEPreview.play(file) }
                            .font(.caption)
                            .accessibilityLabel("\(title(sound.track))を再生")
                    }
                    Button(role: .destructive) {
                        model.removeGroupSound(sound.id)
                    } label: {
                        Image(systemName: "trash")
                    }
                    .buttonStyle(.borderless)
                    .accessibilityLabel("\(title(sound.track))を削除")
                    Spacer()
                }
            }
        }
    }

    private var libraryHeader: some View {
        HStack(spacing: 6) {
            Text("効果音ライブラリ")
                .font(.caption)
                .foregroundStyle(.secondary)
            Picker("カテゴリ", selection: $category) {
                Text("すべて").tag(String?.none)
                ForEach(categories, id: \.self) { name in
                    Text(name).tag(String?.some(name))
                }
            }
            .fixedSize()
            .accessibilityLabel("効果音のカテゴリ")
            TextField("検索", text: $query)
                .textFieldStyle(.roundedBorder)
                .accessibilityLabel("効果音を検索")
        }
    }

    private var libraryList: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 2) {
                ForEach(matches) { sound in
                    libraryRow(sound)
                }
            }
        }
    }

    /// A library row can be clicked (then the timeline places it) or dragged straight onto the
    /// timeline, so both paths are visible (user, 2026-12-01).
    private func libraryRow(_ sound: SETrack) -> some View {
        HStack(spacing: 6) {
            Image(systemName: "line.3.horizontal")
                .font(.caption2)
                // Secondary, not tertiary: tertiary label is 2.19:1 on the window background and
                // WCAG AA wants 3:1 for a component that shows something is draggable
                // (user, 2026-12-01: A11y AA must be mechanically checked).
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
            Button {
                select(sound)
            } label: {
                HStack {
                    Text(sound.title).font(.body)
                    Text(sound.category).font(.caption).foregroundStyle(.secondary)
                    Spacer()
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.borderless)
            .accessibilityLabel("\(sound.title)を選ぶ")
            Button("再生") {
                select(sound)
                previewFailed = !SEPreview.play(sound.audioURL)
            }
            .accessibilityLabel("\(sound.title)を再生")
        }
        .padding(.horizontal, 6)
        .padding(.vertical, 4)
        .background(selected == sound.id ? Color.accentColor.opacity(0.18) : Color.clear)
        .clipShape(RoundedRectangle(cornerRadius: 6))
        .draggable(sound.id) {
            Text(sound.title)
                .padding(6)
                .background(.regularMaterial)
                .clipShape(RoundedRectangle(cornerRadius: 4))
        }
    }

    private func warning(_ text: String, label: String) -> some View {
        Text(text)
            .font(.caption)
            .foregroundStyle(.orange)
            .accessibilityLabel(label)
    }

    private var typedSeconds: Double? {
        let text = typed.trimmingCharacters(in: .whitespaces)
            .replacingOccurrences(of: "秒", with: "")
        guard let seconds = Double(text), seconds.isFinite else { return nil }
        return max(0, seconds)
    }

    private func select(_ sound: SETrack) {
        selected = sound.id
        model.armedSound = sound.id
        needsSelection = false
    }

    private func play(_ id: String?) {
        guard let file = sounds.first(where: { $0.id == id })?.audioURL else {
            needsSelection = true
            return
        }
        previewFailed = !SEPreview.play(file)
    }

    private func place(_ track: String?, _ seconds: Double) {
        guard let track else {
            needsSelection = true
            return
        }
        needsSelection = false
        selected = track
        model.addGroupSound(track, at: seconds, gain: gain)
    }

    private func title(_ id: String) -> String {
        sounds.first { $0.id == id }?.title ?? id
    }
}

/// The group's timeline: its cut ranges, a ruler in seconds, and one mark per registered sound.
/// Clicking or dropping places the chosen sound; dragging a mark moves it (user, 2026-12-01).
struct SoundEffectTimelineView: View {
    @Bindable var model: ExportModel
    let sounds: [SETrack]
    let duration: Double
    /// Places `track` (nil: whatever is armed) at a source-movie second.
    let place: (String?, Double) -> Void
    let needsSelection: () -> Void

    @State private var dragging: (id: UUID, seconds: Double)?

    var body: some View {
        GeometryReader { geometry in
            let width = max(geometry.size.width, 1)
            let height = geometry.size.height
            ZStack(alignment: .topLeading) {
                RoundedRectangle(cornerRadius: 6)
                    .fill(Color.secondary.opacity(0.14))
                rangeShading(width: width, height: height)
                ruler(width: width)
                marks(width: width, height: height)
            }
            .contentShape(Rectangle())
            .gesture(
                SpatialTapGesture().onEnded { value in
                    guard duration > 0 else { return }
                    place(
                        nil,
                        SEPlacement.seconds(
                            fraction: Double(value.location.x / width), duration: duration))
                }
            )
            .dropDestination(for: String.self) { ids, location in
                guard duration > 0, let id = ids.first,
                    sounds.contains(where: { $0.id == id })
                else { return false }
                place(
                    id,
                    SEPlacement.seconds(
                        fraction: Double(location.x / width), duration: duration))
                return true
            }
        }
        .frame(height: 112)
        .accessibilityLabel("グループの波形。クリックかドロップで効果音を置き、印をドラッグで動かします")
    }

    private func rangeShading(width: CGFloat, height: CGFloat) -> some View {
        ForEach(model.ranges) { range in
            let x0 = SEPlacement.fraction(seconds: range.start, duration: duration) * width
            let x1 = SEPlacement.fraction(seconds: range.end, duration: duration) * width
            Rectangle()
                .fill(Color.accentColor.opacity(0.16))
                .frame(width: max(x1 - x0, 1), height: height)
                .offset(x: x0)
                .accessibilityLabel(
                    "切り抜き区間 \(PlaybackClock.label(range.start))–\(PlaybackClock.label(range.end))")
        }
    }

    private func ruler(width: CGFloat) -> some View {
        ForEach(Array(stride(from: 0.0, through: 1.0, by: 0.25).enumerated()), id: \.offset) {
            _, fraction in
            let x = CGFloat(fraction) * width
            VStack(spacing: 0) {
                Rectangle()
                    .fill(Color.secondary.opacity(0.35))
                    .frame(width: 1, height: 6)
                Text(PlaybackClock.label(duration * fraction))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            .offset(x: min(max(x - 14, 0), max(width - 28, 0)))
        }
    }

    private func marks(width: CGFloat, height: CGFloat) -> some View {
        ForEach(model.groupSounds) { sound in
            let seconds = dragging?.id == sound.id ? (dragging?.seconds ?? sound.at) : sound.at
            let x = SEPlacement.fraction(seconds: seconds, duration: duration) * width
            VStack(spacing: 0) {
                Text(title(sound.track))
                    .font(.caption2)
                    .lineLimit(1)
                    .padding(.horizontal, 4)
                    .background(.background.opacity(0.92))
                    .clipShape(RoundedRectangle(cornerRadius: 3))
                Rectangle()
                    .fill(Color.orange)
                    .frame(width: 2, height: max(height - 26, 12))
            }
            .frame(width: 76)
            .offset(x: min(max(x - 38, 0), max(width - 76, 0)), y: 14)
            // A tap on a mark must not place another sound under it.
            .onTapGesture {}
            .gesture(
                DragGesture()
                    .onChanged { value in
                        dragging = (
                            sound.id,
                            SEPlacement.moved(
                                seconds: sound.at, points: Double(value.translation.width),
                                width: Double(width), duration: duration)
                        )
                    }
                    .onEnded { _ in
                        if let dragging, dragging.id == sound.id {
                            model.setGroupSoundAt(dragging.seconds, sound: sound.id)
                        }
                        dragging = nil
                    }
            )
            .accessibilityLabel(
                "登録済み効果音 \(title(sound.track)) \(String(format: "%.2f", seconds))秒（ドラッグで移動）")
        }
    }

    private func title(_ id: String) -> String {
        sounds.first { $0.id == id }?.title ?? id
    }
}
