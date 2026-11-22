import AppKit
import SwiftUI
import TranscriptCore
import UniformTypeIdentifiers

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
    /// Set while a debug export runs, so its finished file is shown in Finder.

    var model: ExportModel { session.export }

    var body: some View {
        @Bindable var model = session.export
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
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
                Spacer()
            }
            groupSelector(model: model)
            groupEffectRow(model: model)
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
            .frame(minHeight: 120)
            .accessibilityLabel("書き出す内容（ドラッグで並べ替え）")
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
        .onChange(of: model.finished) { _, finished in
            guard finished != nil else { return }
            session.refreshLibrary()
        }
    }

    func showClips() { showsClips = true }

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

    @ViewBuilder
    func groupSelector(model: ExportModel) -> some View {
        HStack(spacing: 6) {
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
            Spacer()
        }
    }

    /// How the current group meets what comes before it, its fade length, and the group of
    /// another movie joined after it.
    @ViewBuilder
    func groupEffectRow(model: ExportModel) -> some View {
        let group =
            model.groups.indices.contains(model.selectedGroupIndex)
            ? model.groups[model.selectedGroupIndex] : nil
        HStack(spacing: 6) {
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
            Spacer()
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
    /// (user, 2026-11-19).
    @ViewBuilder
    func linkMenu(_ link: LinkedGroup) -> some View {
        Button("動画に移動") {
            session.moveToMovie(link.movie)
        }
        .help("このグループの動画をビューアで開きます")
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
                        transition: nil, fadeSeconds: 0.5)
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
                movie: link.movie, ranges: ranges, transition: nil, fadeSeconds: 0.5)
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

    /// The selector box beside the link button: every other listed video's saved groups, one
    /// submenu per video, so a group links in one click (user, 2026-11-20).
    @ViewBuilder
    func linkGroupChoices(model: ExportModel) -> some View {
        let choices = linkChoices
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

    /// Another movie and one of its clip groups, chosen by hand: a search field over the listed
    /// videos, then that movie's saved groups.
    @ViewBuilder
    func linkPicker(model: ExportModel) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("リンクする動画")
                .font(.headline)
            TextField("タイトルで絞り込む", text: $linkSearch)
                .frame(width: 360)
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
                }
                .buttonStyle(.plain)
            }
            .frame(width: 360, height: 150)
            if let linkMovie {
                Text("グループ")
                    .font(.headline)
                let groups = LoopClipFiles.savedGroups(of: linkMovie)
                if groups.isEmpty {
                    Text("この動画には保存された切り抜きグループがありません")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(groups) { group in
                        Button {
                            model.addLink(LinkedGroup(movie: linkMovie, group: group.name))
                            showsLinkPicker = false
                        } label: {
                            HStack(spacing: 8) {
                                Text("グループ \(group.name)")
                                Text(groupTimes(group))
                                    .font(.callout.monospacedDigit())
                                    .foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            }
        }
        .padding(12)
    }

    /// The listed videos other than the open one, narrowed by `linkSearch`.
    var linkCandidates: [VideoTranscript] {
        let query = linkSearch.trimmingCharacters(in: .whitespacesAndNewlines)
        return session.videos.filter { video in
            video.movieURL != model.movie
                && (query.isEmpty || video.title.localizedCaseInsensitiveContains(query))
        }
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
            Spacer()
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
        // Put every canonical review export in its own listable folder when possible.
        let music = model.includesBGM ? session.videoBGM.exportMusic(over: model.ranges) : nil
        var place: URL?
        if let first = model.ranges.first,
            let suggested = LoopClipFiles.output(
                movie: movie, recordingID: session.selectedVideo?.recordingID, start: first.start),
            (try? FileManager.default.createDirectory(
                at: suggested.deletingLastPathComponent(), withIntermediateDirectories: true))
                != nil
        {
            place = suggested.deletingLastPathComponent()
            panel.directoryURL = place
            name = suggested.lastPathComponent
        }
        panel.nameFieldStringValue = name
        guard panel.runModal() == .OK, let output = panel.url else {
            // Only the folders made above, and only while empty.
            if let place {
                rmdir(place.path(percentEncoded: false))
                rmdir(place.deletingLastPathComponent().path(percentEncoded: false))
            }
            return
        }
        model.export(
            to: output, captions: session.captions, music: music,
            cues: session.selectedVideo?.cues ?? [])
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
                    Toggle("BGMをループで入れる", isOn: $model.includesBGM)
                        .help("「\(track.title)」を動画の末尾と先頭がつながるように調整して動画に入れます")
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
