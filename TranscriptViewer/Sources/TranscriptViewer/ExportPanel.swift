import AppKit
import ImageIO
import SwiftUI
import TranscriptCore
import UniformTypeIdentifiers

/// The group's audio tabs: the bed it already had, and the sound effects in its sections
/// (user, 2026-11-30: an SE tab on top of the BGM).
enum GroupAudioTab: String, CaseIterable, Identifiable {
    case bgm = "BGM"
    case se = "効果音"
    var id: String { rawValue }
}

/// 書き出し: ranges of the open movie, marked at the playhead, typed in milliseconds or taken
/// from a clip, put in any order by dragging, previewed, and exported as one movie with the
/// captions as the player shows them.
struct ExportPanel: View {
    @Bindable var session: PlaybackSession
    var savePanel: () -> NSSavePanel = { NSSavePanel() }
    @State var showsClips = false
    @State var showsLinkPicker = false
    /// What a range's play button does at the range's end (user, 2026-11-20).
    @State var rangePlayMode: ClipCursor.Repeat = .stop
    @State var linkSearch = ""
    @State var linkMovie: URL?
    /// What the link picker shows: every listed video, the deliveries, or the unedited originals.
    @State var linkKind: LinkKind = .all
    /// Only the open recording's own videos, so a group's siblings are one click away.
    @State var linkSameRecording = false
    /// The range whose image settings are open in their own window (user, 2026-11-22).
    @State var imageSheet: ExportRange?

    /// The registered sound-effect library, read once when the panel opens.
    @State var seSounds: [SETrack] = []
    /// The sound chosen for the next placement, and the second typed for it (user, 2026-12-01).
    @State var seChoice: String?
    @State var seSeconds = ""
    /// Set while a debug export runs, so its finished file is shown in Finder.

    /// The window's undo manager, handed to the clip model so ⌘Z takes back a clip edit
    /// (user, 2026-12-02).
    @Environment(\.undoManager) private var undoManager

    var model: ExportModel { session.export }

    var body: some View {
        @Bindable var model = session.export
        VStack(alignment: .leading, spacing: 8) {
            // One block that spends the window's width instead of its height: the mark buttons, the
            // group and image position, the playback and link controls, and the group's audio were
            // separate rows (user, 2026-12-02).
            clipControls(model: model)
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: {
                    ClipToolbarProbe.height = $0
                }
                .task {
                    guard seSounds.isEmpty,
                        let root = SELibrary.root(near: Bundle.main.bundleURL)
                    else { return }
                    seSounds = SELibrary.load(in: root).sounds
                }
                // The SE window edits one video; another video opening retargets it instead of
                // leaving the previous movie's placements on screen (user, 2026-12-01).
                .onChange(of: session.selectedVideoID) { _, _ in
                    SoundEffectWindow.refreshIfOpen(
                        model: model, sounds: seSounds, duration: session.sliderUpperBound,
                        movie: session.selectedVideo?.movieURL,
                        parent: NSApp.keyWindow ?? NSApp.mainWindow)
                }
            // The list below is capped so this surface keeps its own height instead of being
            // squeezed to nothing, button included (user, 2026-12-01).
            List {
                ForEach(model.items) { item in
                    if let range = item.range {
                        row(binding(range), number: number(of: range))
                    } else if let link = item.link {
                        linkRow(link)
                    } else if let movie = item.inserted {
                        movieRow(movie)
                    }
                }
                .onMove { model.move(from: $0, to: $1) }
            }
            .dropDestination(for: URL.self) { urls, _ in
                droppedMovies(urls)
            }
            .frame(minHeight: 120, maxHeight: 280)
            .accessibilityLabel("書き出す内容（ドラッグで並べ替え）")
            .onChange(of: session.currentSeconds) { _, seconds in
                model.previewImage(at: seconds, captions: session.captions)
            }
            .sheet(item: $imageSheet) { range in
                ClipImageSheet(
                    model: model, captions: session.captions, range: range,
                    image: model.image(for: range))
            }
            if let status = model.status {
                HStack {
                    // A failure names the folder and the system's reason: wrap instead of
                    // cutting them off, and let the text be copied.
                    Text(status)
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                        .help(status)
                        .accessibilityLabel(status)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            } else if let problem = model.problem(captions: session.captions), !model.ranges.isEmpty
            {
                Text(problem).font(.callout).foregroundStyle(.orange)
            }
        }
        // New exports write their transcript beside the movie before the catalog refresh.
        .onAppear { session.export.undoManager = undoManager }
        .onChange(of: model.finished) { _, finished in
            guard finished != nil else { return }
            session.refreshLibrary()
        }
    }

    func showClips() { showsClips = true }

    /// The group's BGM as one line: `BGM: 1–4, 6 再生 / 5 停止`.
    func bgmSummary(_ group: ExportGroup) -> String {
        let playing = group.ranges.enumerated().filter { !$0.element.bgmMuted }.map {
            $0.offset + 1
        }
        let paused = group.ranges.enumerated().filter { $0.element.bgmMuted }.map { $0.offset + 1 }
        return "BGM: \(Self.span(playing)) 再生 / \(Self.span(paused)) 停止"
    }

    /// `[1, 2, 3, 5]` as `1–3, 5`.
    static func span(_ numbers: [Int]) -> String {
        var parts: [String] = []
        var index = 0
        while index < numbers.count {
            var last = index
            while last + 1 < numbers.count, numbers[last + 1] == numbers[last] + 1 { last += 1 }
            parts.append(
                last == index ? "\(numbers[index])" : "\(numbers[index])–\(numbers[last])")
            index = last + 1
        }
        return parts.isEmpty ? "なし" : parts.joined(separator: ", ")
    }

    func clipList() -> some View {
        VStack(alignment: .leading) { clipItems(session.clips.clips) }.padding()
    }

    func clipItems(_ clips: [ClipPoint]) -> some View {
        ForEach(clips) { clip in
            Button(clip.title) {
                model.add(clip)
                showsClips = false
            }
        }
    }

    /// The clip tab's controls, wrapped across the window's whole width: one line where they fit,
    /// the next line only for what does not (user, 2026-12-02).
    func clipControls(model: ExportModel) -> some View {
        WrapHStack(spacing: 8, lineSpacing: 6) {
            markControls(model: model)
            groupSelector(model: model)
            groupEffectRow(model: model)
            groupAudioItems(model: model)
        }
    }

    @ViewBuilder
    func markControls(model: ExportModel) -> some View {
        Button("開始をマーク", systemImage: "arrow.right.to.line") {
            model.markStart(at: session.currentSeconds)
        }
        .help("現在位置を範囲の開始にします")
        Button("終了をマーク", systemImage: "arrow.left.to.line") {
            model.markEnd(at: session.currentSeconds)
        }
        .disabled(model.pendingStart == nil)
        .help("開始から現在位置までを範囲に追加します")
        if let start = model.pendingStart {
            Text("開始 \(PlaybackClock.label(start))")
                .font(.callout.monospacedDigit())
                .accessibilityLabel("マークした開始 \(PlaybackClock.label(start))")
        }
        // A popover of buttons, not a Menu: highlighting a menu item whose title is a
        // non-ASCII Swift string traps in the Swift runtime (crash of 2026-11-03).
        Button("おすすめから追加", systemImage: "scissors", action: showClips)
            .disabled(session.clips.clips.isEmpty)
            .help("おすすめの範囲をそのまま追加します")
            .popover(isPresented: $showsClips, content: clipList)
        Button("動画を差し込む…", systemImage: "film") { chooseMovie() }
            .help("区間の間に別の動画を差し込みます。Finderからこの一覧へドラッグしても差し込めます")
        Divider().frame(height: 16)
    }

    @ViewBuilder
    func groupSelector(model: ExportModel) -> some View {
        Text("切り抜きグループ:")
            .font(.callout)
            .foregroundStyle(.secondary)
        Picker(
            "切り抜きグループ",
            selection: Binding(
                get: { model.selectedGroupIndex },
                set: { model.selectGroup(at: $0) }
            )
        ) {
            ForEach(model.groups.indices, id: \.self) { index in
                Text(model.groups[index].name).tag(index)
            }
        }
        .pickerStyle(.segmented)
        .labelsHidden()
        .fixedSize()
        .accessibilityLabel("切り抜きグループ")
        Button {
            model.addGroup()
        } label: {
            Image(systemName: "plus")
        }
        .buttonStyle(.borderless)
        .help("新しい切り抜きグループを追加します")
        .accessibilityLabel("切り抜きグループを追加")
        if model.groups.count > 1 {
            Button {
                model.removeGroup(at: model.selectedGroupIndex)
            } label: {
                Image(systemName: "minus")
            }
            .buttonStyle(.borderless)
            .help("現在の切り抜きグループを削除します")
            .accessibilityLabel("切り抜きグループを削除")
        }
        Divider().frame(height: 16)
        // Where this group's clip images sit; the initial position is the centre
        // (user, 2026-11-22).
        Text("画像の位置:")
            .font(.callout)
            .foregroundStyle(.secondary)
        Picker(
            "画像の左右",
            selection: Binding(
                get: { model.imageAnchor.horizontal },
                set: {
                    model.imageAnchor = ImageAnchor(
                        horizontal: $0, vertical: model.imageAnchor.vertical)
                })
        ) {
            ForEach(ImageAnchor.Horizontal.allCases, id: \.self) { Text($0.label).tag($0) }
        }
        .labelsHidden()
        .fixedSize()
        .accessibilityLabel("画像の左右の位置")
        Picker(
            "画像の上下",
            selection: Binding(
                get: { model.imageAnchor.vertical },
                set: {
                    model.imageAnchor = ImageAnchor(
                        horizontal: model.imageAnchor.horizontal, vertical: $0)
                })
        ) {
            ForEach(ImageAnchor.Vertical.allCases, id: \.self) { Text($0.label).tag($0) }
        }
        .labelsHidden()
        .fixedSize()
        .accessibilityLabel("画像の上下の位置")
        Divider().frame(height: 16)
    }

    /// The group's audio as items of the same block, so a wide window can keep it on the line
    /// above instead of giving it a row of its own (user, 2026-12-02).
    @ViewBuilder
    func groupAudioItems(model: ExportModel) -> some View {
        Divider().frame(height: 16)
        Picker(
            "グループ音",
            selection: Binding(
                get: { model.groupAudioTab }, set: { model.groupAudioTab = $0 })
        ) {
            ForEach(GroupAudioTab.allCases) { tab in
                Text(tab.rawValue).tag(tab)
            }
        }
        .pickerStyle(.segmented)
        .labelsHidden()
        .fixedSize()
        .accessibilityLabel("BGMと効果音の切り替え")
        switch model.groupAudioTab {
        case .bgm:
            groupBGMPicker(model: model)
        case .se:
            // One cluster, not items: its heading row carries the anchor `--self-check-se`
            // measures (2026-12-01).
            groupSERow(model: model)
        }
        // Which segments pause the bed, so the settings read without opening every row
        // (user, 2026-11-26).
        if model.groups.indices.contains(model.selectedGroupIndex) {
            let group = model.groups[model.selectedGroupIndex]
            if !group.ranges.isEmpty {
                Text(bgmSummary(group))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .help(bgmSummary(group))
                    .accessibilityLabel(bgmSummary(group))
            }
        }
    }

    /// The group's own bed: a library track, or the video's. A group that sets nothing keeps the
    /// video's bed, and a link plays the linked group's bed (user, 2026-11-29). Sized to its own
    /// title so it never truncates to "この動画の…" (user, 2026-12-02).
    func groupBGMPicker(model: ExportModel) -> some View {
        Picker(
            "グループBGM",
            selection: Binding(
                get: { model.groupBGM.track ?? "" },
                set: { model.setGroupBGM(track: $0.isEmpty ? nil : $0) })
        ) {
            Text("この動画のBGM").tag("")
            ForEach(session.videoBGM.library.tracks) { track in
                Text(track.title).tag(track.id)
            }
        }
        .frame(minWidth: 200, maxWidth: 300)
        .accessibilityLabel("このグループのBGM")
        .help("このグループだけ別のBGMを鳴らします（リンクしたグループはリンク先のBGMが優先）")
    }

    /// Opens the sound-effects window for the open video, in front of it (user, 2026-11-30,
    /// 2026-12-01: one window per video, retargeted when another video opens).
    func openSoundWindow() {
        SoundEffectWindow.open(
            model: model, sounds: seSounds, duration: session.sliderUpperBound,
            movie: session.selectedVideo?.movieURL,
            parent: NSApp.keyWindow ?? NSApp.mainWindow)
    }

    /// The group's sound effects, registered here or on the group timeline, not inside a cut
    /// interval (user, 2026-11-30, 2026-12-01).
    @ViewBuilder
    func groupSERow(model: ExportModel) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            // The window's button sits on the heading row so a narrow sidebar cannot push it off
            // the right edge of the register row (user, 2026-12-01: could not find the button).
            HStack(spacing: 6) {
                Text("この動画の効果音")
                    .font(.callout)
                    .accessibilityLabel("この動画の効果音")
                Spacer(minLength: 4)
                Button("効果音ウィンドウ…", action: openSoundWindow)
                    .font(.caption)
                    .fixedSize()
                    .accessibilityLabel("効果音ウィンドウ")
                    .accessibilityIdentifier("se-window-button")
            }
            // A Button's own identifier never reaches the accessibility tree here, so the row is the
            // anchor a check can measure: present, and inside the pane's width (2026-12-01).
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("se-heading-row")
            HStack(spacing: 6) {
                Picker(
                    "効果音",
                    selection: Binding(
                        get: { seChoice },
                        set: { chosen in
                            seChoice = chosen
                            if let chosen { model.armedSound = chosen }
                        })
                ) {
                    Text("効果音を選ぶ").tag(String?.none)
                    ForEach(seSounds) { sound in
                        Text(sound.title).tag(String?.some(sound.id))
                    }
                }
                .frame(minWidth: 110, maxWidth: 190)
                .accessibilityLabel("登録する効果音")
                TextField("秒", text: $seSeconds)
                    .frame(width: 52)
                    .textFieldStyle(.roundedBorder)
                    .accessibilityLabel("効果音を置く秒")
                Button("この秒に登録") { registerSE(model: model, at: seSecondsValue) }
                    .font(.caption)
                    .fixedSize()
                    .disabled(seChoice == nil)
                Button("今の位置") { registerSE(model: model, at: session.currentSeconds) }
                    .font(.caption)
                    .fixedSize()
                    .disabled(seChoice == nil)
                Spacer(minLength: 0)
            }
            Text("① 効果音を選ぶ → ② 秒を入れるか「今の位置」 → ③ 波形の印をドラッグで調整")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if model.groupSounds.isEmpty {
                Text("このグループには、まだ効果音がありません")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            ForEach(model.groupSounds) { sound in
                HStack(spacing: 6) {
                    Text(seTitle(sound.track))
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
                    .accessibilityLabel("\(seTitle(sound.track))の音量")
                    Button(role: .destructive) {
                        model.removeGroupSound(sound.id)
                    } label: {
                        Image(systemName: "trash")
                    }
                    .buttonStyle(.borderless)
                    .accessibilityLabel("\(seTitle(sound.track))を削除")
                    Spacer()
                }
            }
        }
    }

    /// The second typed for a placement; the playhead when the field is empty or not a number.
    private var seSecondsValue: Double {
        let text = seSeconds.trimmingCharacters(in: .whitespaces)
            .replacingOccurrences(of: "秒", with: "")
        guard let seconds = Double(text), seconds.isFinite else { return session.currentSeconds }
        return max(0, seconds)
    }

    private func registerSE(model: ExportModel, at seconds: Double) {
        guard let seChoice else { return }
        model.addGroupSound(seChoice, at: max(0, seconds))
    }

    private func seTitle(_ id: String) -> String {
        seSounds.first { $0.id == id }?.title ?? id
    }

    @ViewBuilder
    func groupEffectRow(model: ExportModel) -> some View {
        let group =
            model.groups.indices.contains(model.selectedGroupIndex)
            ? model.groups[model.selectedGroupIndex] : nil
        // No group-wide switch: each interval carries its own, shown on its row and set
        // from its right-click menu (user, 2026-11-21).
        Picker("区間を再生", selection: $rangePlayMode) {
            Text("この区間をループ").tag(ClipCursor.Repeat.range)
            Text("次の区間へ").tag(ClipCursor.Repeat.next)
            Text("この区間で停止").tag(ClipCursor.Repeat.stop)
        }
        .pickerStyle(.segmented)
        .fixedSize()
        .help("区間の再生ボタンを押したときの動き: 同じ区間を繰り返す・次の区間へ進む・この区間で止める")
        Divider().frame(height: 16)
        Menu {
            linkGroupChoices(model: model)
        } label: {
            Label("グループを選ぶ", systemImage: "list.bullet.rectangle")
        }
        .fixedSize()
        // 24pt high, not 22: WCAG AA's target size is the floor a control has to meet
        // (user, 2026-12-01: A11y AA must be mechanically checked).
        .frame(minHeight: 24)
        .help("他の動画の保存グループを選んでこのグループにリンクします（動画ごとの一覧）")
        Button("他の動画のグループをリンク…", systemImage: "link") {
            linkMovie = nil
            showsLinkPicker = true
        }
        .help("別の動画の切り抜きグループをこのグループに追加します（位置は一覧で並べ替え）")
        .popover(isPresented: $showsLinkPicker, arrowEdge: .bottom) {
            linkPicker(model: model)
        }
        if let group, !group.links.isEmpty {
            Text("リンク \(group.links.count)")
                .font(.callout)
                .foregroundStyle(.secondary)
                .help("このグループにリンクした動画のグループ数")
        }
    }

    /// The range item with this id, edited through the model.
    func binding(_ range: ExportRange) -> Binding<ExportRange> {
        Binding(
            get: { model.ranges.first { $0.id == range.id } ?? range },
            set: { model.update($0) })
    }

    func number(of range: ExportRange) -> Int {
        (model.ranges.firstIndex { $0.id == range.id } ?? 0) + 1
    }

    /// A linked group in the list: the other movie's date and time, its group and that group's
    /// times on the original video (user, 2026-11-19).
    func linkRow(_ link: LinkedGroup) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "link")
                .foregroundStyle(.secondary)
            VStack(alignment: .leading, spacing: 2) {
                Text(linkDate(link))
                    .lineLimit(1)
                    .help(link.movie.path(percentEncoded: false))
                if let ranges = link.ranges {
                    Text(
                        "グループ \(link.group)・"
                            + ranges.map { PlaybackClock.range($0.start, $0.end) }
                            .joined(separator: "、")
                    )
                    .font(.callout.monospacedDigit())
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                } else {
                    Text("この動画にグループ \(link.group) がありません")
                        .font(.callout)
                        .foregroundStyle(.orange)
                }
            }
            Spacer()
            if let own = link.transition {
                Text(own.label)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .help("このリンクの切り替え（右クリックで変更）")
                    .accessibilityLabel("リンクしたグループの切り替え: \(own.label)")
                if own.fades {
                    TextField(
                        "秒",
                        value: Binding(
                            get: { link.fadeSeconds ?? 0.5 },
                            set: { model.setFadeSeconds($0, forLink: link.id) }
                        ),
                        format: .number.precision(.fractionLength(0...1))
                    )
                    .frame(width: 52)
                    .font(.caption.monospacedDigit())
                    .accessibilityLabel("リンクしたグループの切り替えの長さ（秒）")
                    Text("秒")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            Button {
                play(link)
            } label: {
                Image(systemName: "play.circle")
            }
            .buttonStyle(.borderless)
            .disabled(link.ranges?.isEmpty ?? true)
            .help("この動画のグループを順に再生します")
            .accessibilityLabel("リンクしたグループを再生")
            Button {
                model.removeLink(link.id)
            } label: {
                Image(systemName: "xmark.circle")
            }
            .buttonStyle(.borderless)
            .help("リンクを外します")
            .accessibilityLabel("リンクを外す")
        }
        .contextMenu { linkMenu(link) }
    }

    /// Right-click on a linked group: jump the viewer to the movie that group belongs to
    /// (user, 2026-11-19), and choose the animation this link meets what came before it with
    /// (user, 2026-11-23). Plain buttons, never a Menu: a highlighted Japanese menu title
    /// crashes (2026-11-03).
    @ViewBuilder
    func linkMenu(_ link: LinkedGroup) -> some View {
        Button("動画に移動") {
            session.moveToMovie(link.movie)
        }
        .help("このグループの動画をビューアで開きます")
        Divider()
        ForEach(GroupTransition.allCases) { transition in
            Button(
                (link.transition == transition ? "✓ " : "") + "このグループの切り替え: "
                    + transition.label
            ) {
                model.setTransition(
                    link.transition == transition ? nil : transition, forLink: link.id)
            }
        }
        Button((link.transition == nil ? "✓ " : "") + "このグループの切り替え: 所属グループに従う") {
            model.setTransition(nil, forLink: link.id)
        }
        if let transition = link.transition, transition.fades {
            Divider()
            Button("フェードの長さを 0.5 秒に戻す") {
                model.setFadeSeconds(nil, forLink: link.id)
            }
            .disabled(link.fadeSeconds == nil)
        }
    }

    /// A movie dropped between the ranges: played whole, moved with the list's own reordering.
    func movieRow(_ movie: InsertedMovie) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "film")
                .foregroundStyle(.secondary)
            VStack(alignment: .leading, spacing: 2) {
                Text(movie.url.deletingPathExtension().lastPathComponent)
                    .lineLimit(1)
                    .help(movie.url.path(percentEncoded: false))
                Text("差し込んだ動画・\(PlaybackClock.label(movie.duration))")
                    .font(.callout.monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Button {
                session.playJoin([
                    ExportJoin.Piece(
                        movie: movie.url,
                        ranges: [ExportRange(start: 0, end: movie.duration)],
                        transition: nil, fadeSeconds: 0.5, imageAnchor: model.imageAnchor)
                ])
            } label: {
                Image(systemName: "play.circle")
            }
            .buttonStyle(.borderless)
            .help("差し込んだ動画を再生します")
            .accessibilityLabel("差し込んだ動画を再生")
            Button {
                model.remove(.movie(movie))
            } label: {
                Image(systemName: "xmark.circle")
            }
            .buttonStyle(.borderless)
            .help("差し込んだ動画を取り除きます")
            .accessibilityLabel("差し込んだ動画を取り除く")
        }
    }

    /// A movie chosen from disk joins the group between its ranges.
    func chooseMovie() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.movie, .mpeg4Movie, .quickTimeMovie]
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        guard panel.runModal() == .OK else { return }
        for url in panel.urls { insert(url) }
    }

    /// Finder drops land here, in the order they were dropped.
    func droppedMovies(_ urls: [URL]) -> Bool {
        let movies = urls.filter { url in
            (try? url.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true
        }
        for url in movies { insert(url) }
        return !movies.isEmpty
    }

    private func insert(_ url: URL) {
        Task { await model.insertMovie(url) }
    }

    /// Plays another movie's linked group in its own order, switching the opened movie to it.
    func play(_ link: LinkedGroup) {
        guard let ranges = link.ranges, !ranges.isEmpty else { return }
        session.playJoin([
            ExportJoin.Piece(
                movie: link.movie, ranges: ranges, transition: nil, fadeSeconds: 0.5,
                imageAnchor: model.imageAnchor)
        ])
    }

    /// The other movie's broadcast date and time: from the library, or from its canonical
    /// filename when the movie is no longer listed.
    func linkDate(_ link: LinkedGroup) -> String {
        if let stamp = session.videos.first(where: { $0.movieURL == link.movie })?.broadcastStartJST
        {
            return stamp
        }
        let stem = link.movie.deletingPathExtension().lastPathComponent
        guard stem.count > 19 else { return stem }
        return String(stem.prefix(19)).replacingOccurrences(of: "_", with: " ")
    }

    /// One entry of the selector box beside the link button.
    struct LinkChoice: Identifiable {
        let video: VideoTranscript
        let groups: [ExportGroup]
        var id: URL { video.movieURL }
    }

    /// What the link picker lists: every video, the deliveries, or the unedited originals.
    enum LinkKind: String, CaseIterable, Identifiable {
        case all, delivery, original

        var id: String { rawValue }

        var label: String {
            switch self {
            case .all: "すべて"
            case .delivery: "納品物"
            case .original: "元動画"
            }
        }

        /// A delivery carries a canonical dated `-review` name; an original is the unedited
        /// source movie, which has no captions to summarize.
        func matches(_ video: VideoTranscript) -> Bool {
            switch self {
            case .all: true
            case .delivery: video.recordingID != nil
            case .original: video.isOriginalOnly
            }
        }
    }

    /// The selector box beside the link button: every other listed video's saved groups, one
    /// submenu per video, so a group links in one click (user, 2026-11-20).
    @ViewBuilder
    func linkGroupChoices(model: ExportModel) -> some View {
        let choices = linkChoices
        // The menu is a capped slice of the library; the picker filters all of it.
        Button("検索して選ぶ…（\(linkCandidates.count)件）") {
            linkMovie = nil
            showsLinkPicker = true
        }
        Divider()
        if choices.isEmpty {
            Text("リンクできる動画がありません")
        } else {
            ForEach(choices) { choice in
                Menu(choice.video.title) {
                    if choice.groups.isEmpty {
                        Text("保存されたグループがありません")
                    } else {
                        ForEach(choice.groups) { group in
                            Button("グループ \(group.name)（\(groupTimes(group))）") {
                                model.addLink(
                                    LinkedGroup(movie: choice.video.movieURL, group: group.name))
                            }
                        }
                    }
                }
            }
        }
    }

    /// What the selector box offers: the other listed videos and their saved groups, newest
    /// first and capped so the menu stays usable (the search popover covers the rest).
    var linkChoices: [LinkChoice] {
        linkCandidates.prefix(40).map { video in
            LinkChoice(video: video, groups: LoopClipFiles.savedGroups(of: video.movieURL))
        }
    }

    /// A group's ranges as times on the original video, for the link picker.
    func groupTimes(_ group: ExportGroup) -> String {
        group.ranges.map { PlaybackClock.range($0.start, $0.end) }.joined(separator: "、")
    }

    /// The picker's size. It used to size itself to its content: a 360-wide box whose group rows
    /// ran past its edge, so a movie with several groups could not be chosen (user, 2026-11-23).
    static let linkPickerWidth: CGFloat = 460
    static let linkPickerHeight: CGFloat = 540
    static let linkPickerMovieListHeight: CGFloat = 150
    static let linkPickerGroupListHeight: CGFloat = 160

    /// Another movie and one of its clip groups, chosen by hand: a search field over the listed
    /// videos, then that movie's saved groups.
    @ViewBuilder
    func linkPicker(model: ExportModel) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Text("リンクする動画")
                    .font(.headline)
                Text("\(linkCandidates.count)件")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            }
            TextField("録画ID・配信日時・チャンネル・タイトルで絞り込む", text: $linkSearch)
                .accessibilityIdentifier("link-picker-search")
            HStack(spacing: 8) {
                Picker("種類", selection: $linkKind) {
                    ForEach(LinkKind.allCases) { Text($0.label).tag($0) }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .fixedSize()
                .accessibilityLabel("リンクする動画の種類")
                Toggle("この録画のみ", isOn: $linkSameRecording)
                    .toggleStyle(.checkbox)
                    .help("開いている動画と同じ録画の動画だけを出します（グループの仲間を探す）")
                Spacer(minLength: 0)
            }
            if linkCandidates.isEmpty {
                Text("一致する動画がありません")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .frame(
                        maxWidth: .infinity, minHeight: Self.linkPickerMovieListHeight,
                        alignment: .topLeading
                    )
                    .accessibilityIdentifier("link-picker-empty")
            } else {
                List(linkCandidates) { video in
                    Button {
                        linkMovie = video.movieURL
                    } label: {
                        HStack(spacing: 6) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(video.title)
                                    .lineLimit(1)
                                if let stamp = video.broadcastStartJST {
                                    Text(stamp)
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                            }
                            Spacer()
                            if linkMovie == video.movieURL {
                                Image(systemName: "checkmark")
                            }
                        }
                        // The row's whole width selects it: a plain button answers only on its
                        // own glyphs, so the rest of the row was a dead click (user, 2026-11-25).
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
                .frame(minHeight: Self.linkPickerMovieListHeight)
                .accessibilityIdentifier("link-picker-movies")
            }
            if let linkMovie {
                let groups = LoopClipFiles.savedGroups(of: linkMovie)
                HStack(spacing: 6) {
                    Text("グループ")
                        .font(.headline)
                    Text("\(groups.count)件")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
                if groups.isEmpty {
                    Text("この動画には保存された切り抜きグループがありません")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else {
                    // A list, not a stack of buttons: a movie with more groups than fit has to
                    // scroll instead of running past the window (user, 2026-11-23).
                    List(groups) { group in
                        Button {
                            model.addLink(LinkedGroup(movie: linkMovie, group: group.name))
                            showsLinkPicker = false
                        } label: {
                            HStack(spacing: 8) {
                                Text("グループ \(group.name)")
                                Text(groupTimes(group))
                                    .font(.callout.monospacedDigit())
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                                Spacer(minLength: 0)
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("グループ \(group.name)をリンク")
                    }
                    .frame(minHeight: Self.linkPickerGroupListHeight)
                    .accessibilityIdentifier("link-picker-groups")
                }
            }
        }
        .padding(12)
        .frame(
            width: Self.linkPickerWidth, height: Self.linkPickerHeight,
            alignment: .topLeading)
    }

    /// The listed videos other than the open one, narrowed by the search text, the kind and the
    /// open recording, with the open recording's own videos first so a group's siblings are one
    /// click away (user, 2026-11-25).
    var linkCandidates: [VideoTranscript] {
        Self.siblingsFirst(
            Self.linkCandidates(
                in: session.videos, openMovie: model.movie, search: linkSearch,
                kind: linkKind, sameRecordingOnly: linkSameRecording,
                channel: { session.channels.label(for: $0) }),
            openMovie: model.movie)
    }

    /// The filter behind the picker, apart from the view so it can be checked: the search text
    /// matches what the sidebar shows of a video (title, recording, broadcast time, channel), not
    /// only its title, so a date or a recording ID finds the group it belongs to (user,
    /// 2026-11-25: filtering the other videos' groups by title alone was unusable).
    static func linkCandidates(
        in videos: [VideoTranscript], openMovie: URL?, search: String,
        kind: LinkKind = .all, sameRecordingOnly: Bool = false,
        channel: (VideoTranscript) -> String? = { _ in nil }
    ) -> [VideoTranscript] {
        let query = linkKey(search)
        let openRecording = openMovie.flatMap { RecordingIdentity(movie: $0)?.recordingID }
        return videos.filter { video in
            guard video.movieURL != openMovie, kind.matches(video) else { return false }
            if sameRecordingOnly, let openRecording, video.recordingID != openRecording {
                return false
            }
            guard !query.isEmpty else { return true }
            return [
                video.title, video.recordingID ?? "", video.broadcastStartJST ?? "",
                channel(video) ?? "",
            ].contains { linkKey($0).contains(query) }
        }
    }

    /// The open recording's own videos first, the rest as the library lists them.
    static func siblingsFirst(_ videos: [VideoTranscript], openMovie: URL?) -> [VideoTranscript] {
        guard let open = openMovie.flatMap({ RecordingIdentity(movie: $0)?.recordingID })
        else { return videos }
        return videos.filter { $0.recordingID == open }
            + videos.filter { $0.recordingID != open }
    }

    /// A search key that ignores what a user types differently from the library: spaces,
    /// underscores, colons and hyphens (`2026-10-20 21:59:25 JST` reads as `20261020215925`).
    static func linkKey(_ text: String) -> String {
        text.lowercased().filter { !" _:-".contains($0) }
    }

    /// One edge's BGM fade, in seconds, for a segment: the segment's own value, else the group's
    /// default, with 0 kept as "no fade" (user, 2026-11-26).
    func bgmFadeField(
        _ range: Binding<ExportRange>, number: Int, edge: BGMFadeEdge
    ) -> some View {
        let label = edge == .start ? "入" : "抜"
        func current() -> Double {
            edge == .start
                ? (range.wrappedValue.bgmFadeIn ?? model.bgmDefaultFade)
                : (range.wrappedValue.bgmFadeOut ?? model.bgmDefaultFade)
        }
        // The value read live and the step buttons beside it: a click on the field itself only
        // took focus inside the row, so a fade could not be set by clicking at all
        // (user, 2026-11-26).
        let step: (Double) -> Void = { delta in
            model.setBGMFade(min(max(current() + delta, 0), 3), edge: edge, for: range.wrappedValue)
        }
        return HStack(spacing: 1) {
            Text(label)
                .font(.caption2)
                .foregroundStyle(.secondary)
            Button {
                step(-0.05)
            } label: {
                Image(systemName: "minus")
            }
            .buttonStyle(.borderless)
            .accessibilityLabel("範囲\(number)のBGM\(label)フェードを0.05秒短く")
            TextField(
                "秒",
                value: Binding(
                    get: current, set: { model.setBGMFade($0, edge: edge, for: range.wrappedValue) }
                ),
                format: .number.precision(.fractionLength(0...2))
            )
            .frame(width: 40)
            .font(.caption.monospacedDigit())
            .accessibilityLabel("範囲\(number)のBGM\(edge == .start ? "入り" : "抜け")フェード（秒）")
            Button {
                step(0.05)
            } label: {
                Image(systemName: "plus")
            }
            .buttonStyle(.borderless)
            .accessibilityLabel("範囲\(number)のBGM\(label)フェードを0.05秒長く")
        }
        .help("この区間のBGMの\(edge == .start ? "入り" : "抜け")秒数（0でフェードなし）")
    }

    func row(_ range: Binding<ExportRange>, number: Int) -> some View {
        HStack(spacing: 8) {
            Text("\(number)").font(.callout.monospacedDigit()).frame(width: 24)
            TextField("開始 ms", value: range.startMilliseconds, format: .number)
                .frame(width: 100)
                .accessibilityLabel("範囲\(number)の開始（ミリ秒）")
                .onSubmit { model.saveGroups() }
            Stepper(
                "", value: range.startMilliseconds,
                in: 0...max(0, range.wrappedValue.endMilliseconds - 10), step: 100
            )
            .labelsHidden()
            .accessibilityLabel("範囲\(number)の開始を100ミリ秒単位で微調整")
            Text("〜")
            TextField("終了 ms", value: range.endMilliseconds, format: .number)
                .frame(width: 100)
                .accessibilityLabel("範囲\(number)の終了（ミリ秒）")
                .onSubmit { model.saveGroups() }
            Stepper(
                "", value: range.endMilliseconds,
                in: (range.wrappedValue.startMilliseconds + 10)...Int.max, step: 100
            )
            .labelsHidden()
            .accessibilityLabel("範囲\(number)の終了を100ミリ秒単位で微調整")
            Text(PlaybackClock.range(range.wrappedValue.start, range.wrappedValue.end))
                .font(.callout.monospacedDigit())
                .foregroundStyle(.secondary)
            if let own = range.wrappedValue.transition {
                Text(own.label)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .help("この区間の切り替え（右クリックで変更）")
                    .accessibilityLabel("範囲\(number)の切り替え: \(own.label)")
                if own.fades {
                    TextField(
                        "秒",
                        value: Binding(
                            get: { range.wrappedValue.fadeSeconds ?? 0.5 },
                            set: { model.setFadeSeconds($0, for: range.wrappedValue) }
                        ),
                        format: .number.precision(.fractionLength(0...1))
                    )
                    .frame(width: 52)
                    .font(.caption.monospacedDigit())
                    .accessibilityLabel("範囲\(number)の切り替えの長さ（秒）")
                    Text("秒")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            if session.captions.marshmallowEnabled || session.captions.marshmallowSidecar != nil {
                Toggle(
                    "マシュマロ",
                    isOn: Binding(
                        get: { range.wrappedValue.showsMarshmallow },
                        set: {
                            range.wrappedValue.showsMarshmallow = $0
                            model.saveGroups()
                            syncMarshmallow()
                        }
                    )
                )
                .toggleStyle(.checkbox)
                .font(.caption)
                .help("この区間でマシュマロ画像を表示します")
                if range.wrappedValue.showsMarshmallow {
                    Toggle(
                        "字幕表示",
                        isOn: Binding(
                            get: { range.wrappedValue.showsCaptionsInMarshmallow },
                            set: {
                                range.wrappedValue.showsCaptionsInMarshmallow = $0
                                model.saveGroups()
                                syncMarshmallow()
                            }
                        )
                    )
                    .toggleStyle(.checkbox)
                    .font(.caption)
                    .help("マシュマロ画像を表示している区間で字幕を表示するかを切り替えます")
                    let maxSeconds = max(0.5, range.wrappedValue.duration)
                    HStack(spacing: 4) {
                        Text("表示")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        TextField(
                            "秒",
                            value: Binding(
                                get: {
                                    range.wrappedValue.marshmallowDurationSeconds ?? maxSeconds
                                },
                                set: { value in
                                    let clamped = min(max(value, 0.1), maxSeconds)
                                    range.wrappedValue.marshmallowDurationSeconds =
                                        clamped >= maxSeconds - 0.05 ? nil : clamped
                                    model.saveGroups()
                                    syncMarshmallow()
                                }
                            ),
                            format: .number.precision(.fractionLength(0...1))
                        )
                        .frame(width: 52)
                        .font(.caption.monospacedDigit())
                        .accessibilityLabel("範囲\(number)のマシュマロ表示時間（秒）")
                        Stepper(
                            "",
                            value: Binding(
                                get: {
                                    range.wrappedValue.marshmallowDurationSeconds ?? maxSeconds
                                },
                                set: { value in
                                    let clamped = min(max(value, 0.5), maxSeconds)
                                    range.wrappedValue.marshmallowDurationSeconds =
                                        clamped >= maxSeconds - 0.05 ? nil : clamped
                                    model.saveGroups()
                                    syncMarshmallow()
                                }
                            ),
                            in: 0.5...maxSeconds,
                            step: 0.5
                        )
                        .labelsHidden()
                        .accessibilityLabel("範囲\(number)のマシュマロ表示時間を調整")
                        Text("秒")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    .help("区間の先頭フレームからマシュマロを表示する長さ（既定は区間全体）")
                }
            }
            // The bed, per segment: off leaves this segment without the BGM and the next one
            // brings it back (user, 2026-11-26).
            Toggle(
                "BGM",
                isOn: Binding(
                    get: { !range.wrappedValue.bgmMuted },
                    set: { model.setBGM(muted: !$0, for: range.wrappedValue) })
            )
            .toggleStyle(.checkbox)
            .font(.caption)
            .accessibilityLabel("範囲\(number)でBGMを鳴らす")
            .help("この区間でBGMを鳴らします（オフで無音、次の区間で戻ります）")
            // The state in words, so the checkbox alone is never the only cue (user, 2026-11-26).
            Text(range.wrappedValue.bgmMuted ? "停止" : "再生")
                .font(.caption2)
                .foregroundStyle(range.wrappedValue.bgmMuted ? .orange : .secondary)
                .accessibilityLabel("範囲\(number)のBGM: \(range.wrappedValue.bgmMuted ? "停止" : "再生")")
            // The movie's own sound, on the same rule as the bed: a section plays without the
            // speaker, keeping the bed and the placed effects (user, 2026-12-03).
            Toggle(
                "話者",
                isOn: Binding(
                    get: { !range.wrappedValue.speakerMuted },
                    set: { model.setSpeakerMuted(!$0, for: range.wrappedValue) })
            )
            .toggleStyle(.checkbox)
            .font(.caption)
            .accessibilityLabel("範囲\(number)で話者の音声を鳴らす")
            .help("この区間で話者の音声を鳴らします（オフで消音、BGMと効果音は鳴ります）")
            Text(range.wrappedValue.speakerMuted ? "消音" : "再生")
                .font(.caption2)
                .foregroundStyle(range.wrappedValue.speakerMuted ? .orange : .secondary)
                .accessibilityLabel(
                    "範囲\(number)の話者音声: \(range.wrappedValue.speakerMuted ? "消音" : "再生")")
            // Every segment shows its level and its edges, silent ones included: a paused
            // segment's fades are exactly the pause and the resume (user, 2026-11-26).
            HStack(spacing: 2) {
                Text("音量")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                TextField(
                    "",
                    value: Binding(
                        get: { range.wrappedValue.bgmLevel ?? 1 },
                        set: { model.setBGMLevel($0, for: range.wrappedValue) }),
                    format: .number.precision(.fractionLength(0...2))
                )
                .frame(width: 40)
                .font(.caption.monospacedDigit())
                .disabled(range.wrappedValue.bgmMuted)
                .accessibilityLabel("範囲\(number)のBGM音量（0〜1）")
            }
            .help("この区間のBGM音量（0〜1、既定は1）")
            bgmFadeField(range, number: number, edge: .start)
            bgmFadeField(range, number: number, edge: .end)
            Spacer()
            clipImageControls(range, number: number)
            Button {
                session.play(
                    preview(from: range.wrappedValue, mode: rangePlayMode),
                    repeatMode: rangePlayMode)
            } label: {
                Image(systemName: "play.circle")
            }
            .buttonStyle(.borderless)
            .accessibilityLabel("範囲\(number)を再生")
            Button {
                model.remove(range.wrappedValue)
            } label: {
                Image(systemName: "trash")
            }
            .buttonStyle(.borderless)
            .accessibilityLabel("範囲\(number)を削除")
        }
        .padding(.vertical, 2)
        .background(RoundedRectangle(cornerRadius: 6).fill(fill(range.wrappedValue)))
        .contentShape(RoundedRectangle(cornerRadius: 6))
        .simultaneousGesture(
            TapGesture().modifiers(.command).onEnded { model.togglePick(range.wrappedValue) }
        )
        .contextMenu { rangeMenu(range.wrappedValue) }
        .accessibilityAddTraits(
            model.pickedRanges.contains(range.wrappedValue.id) ? .isSelected : [])
    }

    /// The range's own registered image: pick one, adjust it, or take it out (user, 2026-11-22).
    @ViewBuilder
    func clipImageControls(_ range: Binding<ExportRange>, number: Int) -> some View {
        let image = model.image(for: range.wrappedValue)
        Button {
            chooseClipImage(for: range.wrappedValue)
        } label: {
            if let image {
                Image(nsImage: NSImage(cgImage: image, size: .zero))
                    .resizable()
                    .aspectRatio(contentMode: .fit)
                    .frame(width: 26, height: 26)
                    .clipShape(RoundedRectangle(cornerRadius: 4))
            } else {
                Image(systemName: "photo")
            }
        }
        .buttonStyle(.borderless)
        .help("この区間に表示する画像を選びます（区間ごとに1枚）")
        .accessibilityLabel("範囲\(number)の画像を選ぶ")
        if image != nil {
            Button {
                imageSheet = range.wrappedValue
            } label: {
                Image(systemName: "slider.horizontal.3")
            }
            .buttonStyle(.borderless)
            .help("この区間の画像の大きさと位置を調整します")
            .accessibilityLabel("範囲\(number)の画像を調整")
            Button {
                model.clearImage(for: range.wrappedValue)
            } label: {
                Image(systemName: "photo.badge.minus")
            }
            .buttonStyle(.borderless)
            .help("この区間の画像を外します")
            .accessibilityLabel("範囲\(number)の画像を外す")
        }
    }

    /// Asks for one image and registers it for this range alone.
    func chooseClipImage(for range: ExportRange) {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.image]
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url,
            let source = CGImageSourceCreateWithURL(url as CFURL, nil),
            let image = CGImageSourceCreateImageAtIndex(source, 0, nil)
        else { return }
        try? model.register(image: image, for: range)
    }

    /// The playing range is tinted; a Cmd-clicked one shows it is picked (user, 2026-11-20).
    func fill(_ range: ExportRange) -> Color {
        if isPlaying(range) { return Color.accentColor.opacity(0.22) }
        return model.pickedRanges.contains(range.id) ? Color.accentColor.opacity(0.12) : Color.clear
    }

    /// Whether the playhead sits inside `range` while the video plays.
    func isPlaying(_ range: ExportRange) -> Bool {
        guard session.player.rate != 0 else { return false }
        return session.currentSeconds >= range.start && session.currentSeconds < range.end
    }

    /// A range's right-click menu: a new clip group from the picked ranges or from this one
    /// (user, 2026-11-20).
    @ViewBuilder
    func rangeMenu(_ range: ExportRange) -> some View {
        Button("選択した区間で新しい切り抜きグループを作成（\(model.pickedInOrder.count)件）") {
            model.newGroup(from: model.pickedInOrder)
            model.pickedRanges = []
        }
        .disabled(model.pickedInOrder.isEmpty)
        Button("この区間だけで新しい切り抜きグループを作成") {
            model.newGroup(from: [range])
            model.pickedRanges = []
        }
        Divider()
        // The animation is chosen per interval, not per group (user, 2026-11-20). Plain
        // buttons, never a Menu: highlighting a menu item with a Japanese title crashes
        // (2026-11-03).
        ForEach(GroupTransition.allCases) { transition in
            Button(
                (range.transition == transition ? "✓ " : "") + "この区間の切り替え: "
                    + transition.label
            ) {
                model.setTransition(range.transition == transition ? nil : transition, for: range)
            }
        }
        Button((range.transition == nil ? "✓ " : "") + "この区間の切り替え: グループに従う") {
            model.setTransition(nil, for: range)
        }
        Divider()
        Button("区間の選択を解除") { model.pickedRanges = [] }
            .disabled(model.pickedRanges.isEmpty)
        Button("この区間を削除", role: .destructive) { model.remove(.range(range)) }
    }

    /// The range to play, with the ranges after it when the mode carries on (user, 2026-11-20).
    func preview(from range: ExportRange, mode: ClipCursor.Repeat) -> ClipPoint {
        let chosen = model.ranges
        guard mode == .next, let index = chosen.firstIndex(where: { $0.id == range.id })
        else { return model.preview([range]) }
        return model.preview(Array(chosen[index...]))
    }

    func syncMarshmallow() {
        let rate =
            session.captions.captions?.plan.rate
            ?? session.captions.marshmallowSidecar?.rate ?? 30
        let chosen = model.marshmallowIntervals(rate: rate)
        if !chosen.isEmpty {
            session.captions.updateMarshmallowIntervals(chosen)
        }
    }

    @ViewBuilder
    var marshmallowPopover: some View {
        @Bindable var captions = session.captions
        VStack(alignment: .leading, spacing: 10) {
            Text("マシュマロ画像の生成・微調整")
                .font(.headline)
            HStack(spacing: 8) {
                Button("スクリーンショットからOCR生成…", systemImage: "doc.viewfinder") {
                    let panel = NSOpenPanel()
                    panel.allowedContentTypes = [.image]
                    panel.canChooseDirectories = false
                    panel.allowsMultipleSelection = false
                    guard panel.runModal() == .OK, let url = panel.url else { return }
                    let rate = captions.captions?.plan.rate ?? 30
                    let intervals = model.marshmallowIntervals(rate: rate)
                    captions.generateMarshmallow(screenshot: url, intervals: intervals)
                }
                .disabled(captions.generatingMarshmallow)
                Spacer()
                Button("テキスト・レイアウトで再生成", systemImage: "arrow.clockwise") {
                    let rate = captions.captions?.plan.rate ?? 30
                    let intervals = model.marshmallowIntervals(rate: rate)
                    captions.generateMarshmallow(screenshot: nil, intervals: intervals)
                }
                .disabled(
                    captions.generatingMarshmallow
                        || captions.marshmallowText.trimmingCharacters(
                            in: .whitespacesAndNewlines
                        ).isEmpty)
            }
            Text("本文（改行・空行を保持）")
                .font(.caption)
                .foregroundStyle(.secondary)
            TextEditor(text: $captions.marshmallowText)
                .font(.body)
                .frame(width: 420, height: 180)
            HStack(spacing: 12) {
                Text(String(format: "文字サイズ比 %.3f", captions.marshmallowTextShare))
                    .font(.caption.monospacedDigit())
                    .frame(width: 120, alignment: .leading)
                Slider(value: $captions.marshmallowTextShare, in: 0.025...0.065)
            }
            HStack(spacing: 12) {
                Text(String(format: "行間 %.2f", captions.marshmallowSpacing))
                    .font(.caption.monospacedDigit())
                    .frame(width: 120, alignment: .leading)
                Slider(value: $captions.marshmallowSpacing, in: 1.2...2.6)
            }
            HStack(spacing: 12) {
                Text(String(format: "左右余白比 %.3f", captions.marshmallowTextInset))
                    .font(.caption.monospacedDigit())
                    .frame(width: 120, alignment: .leading)
                Slider(value: $captions.marshmallowTextInset, in: 0.03...0.15)
            }
        }
        .padding(14)
    }

    func export() {
        guard let movie = model.movie else { return }
        var name = movie.deletingPathExtension().lastPathComponent + "-export.mp4"
        let panel = savePanel()
        panel.allowedContentTypes = [.mpeg4Movie]
        panel.canCreateDirectories = true
        // The selected group's own BGM settings ride with the bed, so the write silences the
        // segments the group marks off (user, 2026-11-26).
        let bed =
            model.groups.indices.contains(model.selectedGroupIndex)
            ? model.groups[model.selectedGroupIndex] : nil
        let music =
            model.includesBGM
            ? ExportModel.withBGM(
                session.videoBGM.exportMusic(over: model.ranges)?.looping(model.loopsBGM), bed)
            : nil
        // The panel writes the selected group, so its file carries the group's name beside the
        // movie: a `-loop-<start second>` name said nothing about which group was written and
        // picked a second folder when the first existed (user, 2026-12-03).
        if let bed, !bed.name.isEmpty {
            name = movie.deletingPathExtension().lastPathComponent + "-group-\(bed.name).mp4"
            panel.directoryURL = movie.deletingLastPathComponent()
        }
        panel.nameFieldStringValue = name
        guard panel.runModal() == .OK, let output = panel.url else { return }
        // The panel already asked whether to replace the file it found there, so the write
        // clears that target itself (user, 2026-11-29).
        model.export(
            to: output, captions: session.captions, music: music,
            cues: session.listedCues, replacing: true)
    }
}

/// The bar that writes the export, pinned to the bottom of the detail area whenever the export
/// tab is open: a window too short for the whole panel used to clip the 書き出し button away
/// (user, 2026-11-21). Its own view, outside the panel's frame, so the window's height takes the
/// list's room and never this bar's.
struct ExportFooter: View {
    @Bindable var session: PlaybackSession
    var savePanel: () -> NSSavePanel = { NSSavePanel() }
    @State var showsMarshmallowSheet = false

    /// The crop switch keeps the window: turning it off forgets the saved window, turning it on
    /// restores the largest centred one.
    private var cropOn: Binding<Bool> {
        Binding(
            get: { session.export.crop != nil },
            set: { on in
                if on != (session.export.crop != nil) { session.export.toggleCrop() }
            })
    }

    var model: ExportModel { session.export }
    /// The panel's own helpers (the marshmallow sheet, the save panel) are shared, not copied.
    var panel: ExportPanel { ExportPanel(session: session, savePanel: savePanel) }

    var body: some View {
        @Bindable var model = session.export
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                Text("\(model.ranges.count) 範囲・合計 \(PlaybackClock.label(model.duration))")
                    .font(.callout.monospacedDigit())
                Button("順に再生", systemImage: "play") {
                    session.playJoin(model.joinPieces, restartBGM: true)
                }
                .disabled(model.joinPieces.allSatisfy(\.ranges.isEmpty))
                Toggle("720p出力", isOn: $model.outputs720p)
                    .help("短辺を720pxにして書き出します（オフで元の解像度）")
                Toggle("字幕", isOn: $model.includesCaptions)
                    .help("字幕を動画に書き込みます（オフで字幕なし）")
                Toggle("BGM", isOn: $model.includesBGM)
                    .help("選んだBGMを動画に入れます（オフで映像の音だけ）")
                Toggle("高画質化", isOn: $model.highQuality)
                    .help("書き出した動画を1080pに高画質化します（オフで書き出したまま）")
                if model.highQuality {
                    Picker("高画質化の計算", selection: $model.qualityTarget) {
                        ForEach(QualityTarget.allCases) { Text($0.label).tag($0) }
                    }
                    .labelsHidden()
                    .fixedSize()
                    .accessibilityLabel("高画質化の計算")
                    .help(
                        "高画質化を計算するマシン。自動は負荷を見てMac・my-win・Colabに区間ごとに割り当てます"
                    )
                }
                // A landscape movie can be played and written as a 9:16 window; the range is
                // adjusted on the playing player itself (user, 2026-11-21).
                if model.cropAvailable || model.crop != nil {
                    Toggle("クロップ", isOn: cropOn)
                        .help("横長の動画を9:16の縦長範囲で再生・書き出しします（範囲は「クロップ範囲…」で調整）")
                    Button("クロップ範囲…", systemImage: "crop") {
                        if model.crop == nil { model.toggleCrop() }
                        model.showsCropEditor = true
                    }
                    .help("再生したまま、プレーヤー上の枠をドラッグして位置を、スライダーで幅を変えます")
                }
                Toggle(
                    "マシュマロ画像",
                    isOn: Binding(
                        get: { session.captions.marshmallowEnabled },
                        set: {
                            session.captions.marshmallowEnabled = $0
                            panel.syncMarshmallow()
                        }
                    )
                )
                .help("この動画でマシュマロ画像の生成・区間表示を有効にします")
                Button("マシュマロ設定…", systemImage: "text.bubble") {
                    showsMarshmallowSheet = true
                }
                .popover(isPresented: $showsMarshmallowSheet, arrowEdge: .bottom) {
                    panel.marshmallowPopover
                }
                if session.captions.captions?.plan.burned == true, session.captions.isShown {
                    Toggle("二重焼き込みを許可", isOn: $model.allowsBurned)
                        .help("この動画は字幕が焼き込み済みです。オンにすると字幕がもう一度書き込まれます")
                }
                if let track = session.videoBGM.track {
                    Toggle("BGMをループで入れる", isOn: $model.loopsBGM)
                        .help("「\(track.title)」を動画の長さまで繰り返します（オフで1回だけ流します）")
                        .disabled(!model.includesBGM)
                    // The group's default fade for a segment that sets none; 0 is a hard edge.
                    HStack(spacing: 4) {
                        Text("BGMフェード")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        TextField(
                            "秒",
                            value: Binding(
                                get: { model.bgmDefaultFade },
                                set: { model.setBGMDefaultFade($0) }),
                            format: .number.precision(.fractionLength(0...2))
                        )
                        .frame(width: 52)
                        .font(.caption.monospacedDigit())
                        .accessibilityLabel("グループの区間BGMフェード（秒）")
                        Text("秒")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    .disabled(!model.includesBGM)
                    .help("各区間のBGMの入り／抜けの既定秒数（0でフェードなし）")
                }
                Spacer()
                if model.isExporting {
                    ProgressView(value: model.progress)
                        .frame(width: 160)
                        .accessibilityLabel("書き出しの進捗")
                    Button("キャンセル", role: .cancel) { model.cancel() }
                } else {
                    Button("書き出し…", systemImage: "square.and.arrow.up") { panel.export() }
                        .disabled(model.problem(captions: session.captions) != nil)
                        .help(
                            model.problem(captions: session.captions)
                                ?? "範囲を並べた順に連結して書き出します")
                }
                // The bar holds the button, not the report: the panel above carries the status
                // text, and a fixed-height bar would cut it off.
                if model.finished != nil {
                    Button("Finderで表示") { model.revealFinished() }
                }
            }
        }
        .accessibilityIdentifier("export-footer")
    }
}
