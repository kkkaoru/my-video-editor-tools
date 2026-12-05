import AVKit
import AppKit
import SwiftUI
import TranscriptCore

/// The join boundary's transition, drawn over the playing picture: the incoming piece's own
/// first frame fading in, or black dipping through, as the written movie's crossfade does
/// (user, 2026-11-23). It never takes the mouse, so the player's controls keep working.
final class JoinFadeView: NSView {
    let incoming = AVPlayerLayer()
    private let black = NSView()

    init() {
        super.init(frame: .zero)
        wantsLayer = true
        layer?.backgroundColor = NSColor.clear.cgColor
        incoming.videoGravity = .resizeAspect
        incoming.opacity = 0
        layer?.addSublayer(incoming)
        black.wantsLayer = true
        black.layer?.backgroundColor = NSColor.black.cgColor
        black.alphaValue = 0
        addSubview(black)
        alphaValue = 0
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    override func hitTest(_ point: NSPoint) -> NSView? { nil }

    override func layout() {
        super.layout()
        incoming.frame = bounds
        black.frame = bounds
    }

    /// `progress` runs 0…1 across the transition; a dip through black spends its middle fully
    /// black instead of showing the incoming piece through the outgoing one.
    func apply(_ fade: PlaybackSession.JoinFade?) {
        guard let fade else {
            alphaValue = 0
            incoming.opacity = 0
            black.alphaValue = 0
            return
        }
        alphaValue = 1
        incoming.opacity = fade.throughBlack ? 0 : Float(fade.progress)
        black.alphaValue = fade.throughBlack ? 1 - abs(2 * fade.progress - 1) : 0
    }
}

struct PlayerSurface: NSViewRepresentable {
    let player: AVPlayer
    var selectedMovie: URL?
    var captions = CaptionOverlaySettings()
    var reportCaptionIssue: (String) -> Void = { _ in }
    /// The crop window playback shows, or nil for the whole frame; while it is being adjusted the
    /// whole frame shows with the window drawn over it, so the picture never jumps away
    /// (user, 2026-11-21).
    var crop: CropWindow?
    var cropFrame: (width: Int, height: Int)?
    var editingCrop = false
    var moveCrop: (CropWindow) -> Void = { _ in }
    /// The join boundary's transition, and the incoming piece's muted player that supplies its
    /// picture (user, 2026-11-23).
    var fade: PlaybackSession.JoinFade?
    var fadePlayer: AVPlayer?

    @MainActor final class Coordinator {
        let playerView = AVPlayerView()
        let zoom: CropZoomView
        let overlay = CropOverlayView()
        let fadeView = JoinFadeView()
        let captionOverlay = CaptionOverlayView()
        let diagnostics = PlaybackDiagnostic.Field.allCases.map { field in
            // AX diagnostics have a small native frame, without visible developer text.
            let label = PlaybackDiagnosticLabel(labelWithString: " ")
            label.field = field
            return label
        }

        init() {
            zoom = CropZoomView(content: playerView)
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSStackView {
        let native = context.coordinator.playerView
        native.controlsStyle = .inline
        native.showsFullScreenToggleButton = true
        // AVKit's skip buttons jump 15 s and take no other interval: they become frame steps, and
        // one-second steps sit beside the 10 s ones below (user, 2026-11-08).
        native.showsFrameSteppingButtons = true
        // Picture in Picture keeps the video in its own floating window above every app.
        native.allowsPictureInPicturePlayback = true
        native.setAccessibilityLabel("動画プレーヤー")
        if let content = native.contentOverlayView {
            context.coordinator.captionOverlay.frame = content.bounds
            content.addSubview(context.coordinator.captionOverlay)
        }
        // The crop window is dragged on the player itself: the overlay sits above the picture and
        // takes the mouse only inside the window (user, 2026-11-21).
        let overlay = context.coordinator.overlay
        overlay.frame = context.coordinator.zoom.bounds
        overlay.autoresizingMask = [.width, .height]
        context.coordinator.zoom.addSubview(overlay)
        // The join's transition draws over the picture, in the same box.
        let fadeView = context.coordinator.fadeView
        fadeView.frame = native.frame
        fadeView.autoresizingMask = [.width, .height]
        context.coordinator.zoom.addSubview(fadeView, positioned: .above, relativeTo: native)
        for diagnostic in context.coordinator.diagnostics {
            diagnostic.nativePlayerView = native
            diagnostic.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
            diagnostic.textColor = .secondaryLabelColor
            diagnostic.setAccessibilityElement(true)
            diagnostic.setAccessibilityRole(.staticText)
            diagnostic.setAccessibilityLabel(diagnostic.field.label)
            diagnostic.setAccessibilityIdentifier(
                "playback-media-state-\(diagnostic.field.rawValue)")
            diagnostic.setContentHuggingPriority(.required, for: .vertical)
        }
        let diagnostics = NSStackView(views: context.coordinator.diagnostics)
        diagnostics.spacing = 8
        let stack = NSStackView(views: [context.coordinator.zoom, diagnostics])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 4
        // Full width unless the crop window's shape takes over, which is required and wins here.
        let fullWidth = context.coordinator.zoom.widthAnchor.constraint(
            equalTo: stack.widthAnchor)
        fullWidth.priority = .defaultHigh
        fullWidth.isActive = true
        update(context.coordinator)
        return stack
    }

    func updateNSView(_: NSStackView, context: Context) { update(context.coordinator) }

    /// Whatever height the layout offers: the stack's own fitting height would keep the player
    /// taller than a short window allows, and its clipped top hid the text logo (2026-11-12).
    func sizeThatFits(_ proposal: ProposedViewSize, nsView _: NSStackView, context _: Context)
        -> CGSize?
    {
        guard let width = proposal.width, let height = proposal.height,
            width.isFinite, height.isFinite
        else { return nil }
        return CGSize(width: width, height: height)
    }

    static func dismantleNSView(_: NSStackView, coordinator: Coordinator) {
        coordinator.captionOverlay.stopObserving()
    }

    private func update(_ coordinator: Coordinator) {
        for diagnostic in coordinator.diagnostics {
            diagnostic.expectedPlayer = player
            diagnostic.selectedMovie = selectedMovie
        }
        if coordinator.playerView.player !== player {
            coordinator.playerView.player = player
        }
        coordinator.captionOverlay.report = reportCaptionIssue
        coordinator.captionOverlay.apply(captions, player: player)
        coordinator.fadeView.frame = coordinator.playerView.frame
        coordinator.fadeView.incoming.player = fadePlayer
        coordinator.fadeView.apply(fade)
        coordinator.zoom.frameSize = cropFrame
        coordinator.zoom.cropWindow = editingCrop ? nil : crop
        // The box takes the window's shape while the crop plays, so the window fills it.
        coordinator.zoom.aspectRatio = (editingCrop ? nil : crop).flatMap {
            $0.height > 0 ? CGFloat($0.width) / CGFloat($0.height) : nil
        }
        coordinator.overlay.frameSize = cropFrame
        coordinator.overlay.cropWindow = crop
        coordinator.overlay.isHidden = !editingCrop
        coordinator.overlay.moved = moveCrop
    }
}

/// The timeline in a scroll area measured to be never taller than it, so no blank space opens
/// above the BGM controls (2026-11-09: a bare scroll view took every spare point).
struct TimelineArea<Content: View>: View {
    let clipsOpen: Bool
    let content: Content
    @State var height: CGFloat = 0

    init(clipsOpen: Bool, @ViewBuilder content: () -> Content) {
        self.clipsOpen = clipsOpen
        self.content = content()
    }

    var body: some View {
        let heights = Chrome.timelineHeights(content: height, clipsOpen: clipsOpen)
        ScrollView {
            content
                .onGeometryChange(for: CGFloat.self) {
                    $0.size.height
                } action: {
                    height = $0
                }
        }
        .frame(minHeight: heights.min, maxHeight: heights.max)
    }
}

/// The video list's order: segments, not a pop-up menu, since AppKit traps when it highlights a
/// menu item with a Japanese title (2026-11-03).
struct VideoOrderControls: View {
    @Binding var key: VideoOrder.Key
    @Binding var newestFirst: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Picker("動画の並び順", selection: $key) {
                Text("配信日").tag(VideoOrder.Key.broadcast)
                Text("ファイル作成日").tag(VideoOrder.Key.fileCreation)
            }
            Picker("並びの向き", selection: $newestFirst) {
                Text("新しい順").tag(true)
                Text("古い順").tag(false)
            }
        }
        .pickerStyle(.segmented)
        .labelsHidden()
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
    }
}

/// One listed video's pipeline progress, exactly as the runner reports it: the step receipts it
/// counted, the step it finished last and the one it will run next.
struct PipelineProgressRow: View {
    let job: VideoIntakeModel.Job

    var body: some View {
        let counts = job.stepCounts
        HStack(spacing: 6) {
            if let counts {
                ProgressView(value: Double(counts.done), total: Double(counts.total))
                    .progressViewStyle(.linear)
                    .frame(width: 56)
                Text("\(counts.done)/\(counts.total)")
                    .font(.caption2.monospacedDigit())
            }
            Text(job.isRunning ? "処理中" : job.state)
                .font(.caption2)
                .foregroundStyle(job.isRunning ? .orange : .secondary)
            if let last = job.lastStep {
                Text(last)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
        }
        .help(job.detail + (job.finish.map { "\n\($0)" } ?? ""))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(accessibilityText)
    }

    var accessibilityText: String {
        let counts = job.stepCounts.map { "\($0.done)/\($0.total) 工程" } ?? "工程数不明"
        let last = job.lastStep.map { "・最終 \($0)" } ?? ""
        let next = job.nextStep.map { "・次 \($0)" } ?? ""
        return "処理の進み具合 \(job.isRunning ? "処理中" : job.state) \(counts)\(last)\(next)"
    }
}

/// A queued recording this list has no movie for yet: its fetch and pipeline progress, so the
/// newest video is visible while it is being made instead of only after its delivery exists.
struct PendingIntakeRow: View {
    let job: VideoIntakeModel.Job

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(job.id)
                .font(.callout.monospacedDigit())
                .lineLimit(1)
            PipelineProgressRow(job: job)
        }
        .frame(maxWidth: .infinity, minHeight: Chrome.hit, alignment: .leading)
        .accessibilityLabel("取り込み中 \(job.id)")
    }
}

struct TranscriptRootView: View {
    @Bindable var session: PlaybackSession
    /// The 動画 window's queue status, so a listed video shows the progress the runner reports.
    var intake: VideoIntakeModel? = nil
    @Environment(\.openWindow) private var openWindow
    var directoryPanel: () -> NSOpenPanel = { NSOpenPanel() }
    var revealInFinder: (URL) -> Void = { NSWorkspace.shared.activateFileViewerSelecting([$0]) }
    var copyPath: (String) -> Void = { path in
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(path, forType: .string)
    }
    /// The player's height, dragged by the user and kept across launches.
    @AppStorage("TranscriptViewer.playerHeight") var playerHeight = Double(Chrome.playerHeight)
    /// The video list's order, kept across launches.
    @AppStorage("TranscriptViewer.videoOrder") var videoOrder = VideoOrder.Key.broadcast
    /// The live captures sheet: registering a stream and watching its chunks arrive.
    @State private var showsLiveCapture = false
    @AppStorage("TranscriptViewer.videoNewestFirst") var videoNewestFirst = true
    @State var seamlessLoopMovie: SeamlessLoopMovie?
    /// The preset picker over the player, so a preset is chosen without the sidebar
    /// (user, 2026-11-24).
    @State var showsSubtitlePresets = false

    /// The list in the chosen order; `session.videos` stays newest first for the summary batch
    /// and the first selection.
    var listedVideos: [VideoTranscript] {
        VideoOrder.sorted(
            session.videos, by: videoOrder, newestFirst: videoNewestFirst,
            created: session.movieCreationDates)
    }

    /// One row per source: the chunks of a live capture are one movie to a person, and two
    /// deliveries of one stream are one item (user, 2026-12-05).
    /// The chunks of a source whose nested rows are open; closed by default, so a live capture
    /// stays one item until it is asked for (user, 2026-12-05).
    @State private var expandedChunks: Set<String> = []

    /// One row of the list: the platform's mark and the date on one line, since the sidebar
    /// carries no platform text (user, 2026-12-05).
    @ViewBuilder
    private func chunkRow(_ video: VideoTranscript, index: Int, count: Int) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 6) {
                platformMark(video.platform)
                Text(
                    (video.broadcastStartJST ?? "配信日時不明")
                        + (count > 1 ? "　\(index + 1)/\(count)" : "")
                )
                .font(.system(size: 22))
                .lineLimit(1)
                .minimumScaleFactor(0.7)
                // The date keeps its room; only the toggle yields (user, 2026-12-05).
                .layoutPriority(1)
                Spacer(minLength: 0)
                // The chunks toggle rides on the first line, so an item stays two lines tall
                // instead of adding a row of its own (user, 2026-12-05).
                if index == 0, count > 1 {
                    let key = video.sourceKey
                    Button {
                        if expandedChunks.contains(key) {
                            expandedChunks.remove(key)
                        } else {
                            expandedChunks.insert(key)
                        }
                    } label: {
                        HStack(spacing: 2) {
                            Image(
                                systemName: expandedChunks.contains(key)
                                    ? "chevron.down" : "chevron.right")
                            Text(expandedChunks.contains(key) ? "閉じる" : "\(count)本")
                        }
                        .font(.system(size: 12))
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("この配信の\(count)本を表示します")
                }
            }
            // The runner's own numbers, only for a video the queues still hold.
            if let job = intake?.job(forMovie: video.movieURL) {
                PipelineProgressRow(job: job)
            }
        }
        .padding(.vertical, 1)
        .frame(maxWidth: .infinity, alignment: .leading)
        .listRowInsets(EdgeInsets(top: 1, leading: 8, bottom: 1, trailing: 8))
        .contentShape(Rectangle())
        .tag(video.id)
        .contextMenu { fileMenu(for: video) }
        .accessibilityLabel(
            (["動画", video.platform, video.broadcastStartJST ?? "配信日時不明"]
                + [
                    session.durations.label(for: video.movieURL).map { "長さ \($0)" },
                    session.channels.label(for: video), video.title,
                ].compactMap { $0 })
                .joined(separator: " "))
    }

    /// The platform as a mark: YouTube's red play and TikTok's cyan/red note, drawn here
    /// because the checkout ships no platform images (user, 2026-12-05).
    @ViewBuilder
    private func platformMark(_ platform: String) -> some View {
        if platform.localizedCaseInsensitiveContains("tiktok") {
            ZStack {
                Image(systemName: "music.note").offset(x: 1.5).foregroundStyle(.cyan)
                Image(systemName: "music.note").offset(x: -1.5).foregroundStyle(.red)
                Image(systemName: "music.note").foregroundStyle(.white)
            }
            .font(.system(size: 15, weight: .bold))
            .frame(width: 22, height: 22)
            .accessibilityHidden(true)
        } else {
            ZStack {
                RoundedRectangle(cornerRadius: 4)
                    .fill(.red)
                    .frame(width: 24, height: 17)
                Image(systemName: "play.fill")
                    .font(.system(size: 8))
                    .foregroundStyle(.white)
            }
            .frame(width: 24, height: 22)
            .accessibilityHidden(true)
        }
    }

    var listedSources: [(video: VideoTranscript, chunks: [VideoTranscript])] {
        var order: [String] = []
        var grouped: [String: [VideoTranscript]] = [:]
        for video in listedVideos {
            if grouped[video.sourceKey] == nil { order.append(video.sourceKey) }
            grouped[video.sourceKey, default: []].append(video)
        }
        return order.map { key in
            // The earliest chunk is what a source row opens, so the rest follow it in order.
            let videos = (grouped[key] ?? []).sorted {
                ($0.recordingID ?? $0.title) < ($1.recordingID ?? $1.title)
            }
            return (videos[0], videos)
        }
    }

    /// The queues' recordings this list holds no movie for yet, so a fetch in progress is visible.
    var pendingJobs: [VideoIntakeModel.Job] {
        // A source download has no `-review` identity, so its own row claims the job by filename.
        let covered =
            session.videos.compactMap(\.recordingID)
            + session.videos.compactMap { intake?.job(forMovie: $0.movieURL)?.id }
        return intake?.pendingJobs(held: covered) ?? []
    }

    var body: some View {
        NavigationSplitView(columnVisibility: $session.columnVisibility) {
            VStack(spacing: 0) {
                // The second row under フォルダを開く / 再読み込み / 検索: what to browse and fetch
                // (user, 2026-11-18).
                HStack(spacing: 8) {
                    Button("動画") { openWindow(id: VideoIntakeView.windowID) }
                        .accessibilityLabel("動画の取り込みを開く")
                        .accessibilityHint("TikTok と YouTube から動画を取り込み、処理の進行を操作します")
                    Button("BGM") { openWindow(id: BGMLibraryView.windowID) }
                        .accessibilityLabel("BGMライブラリを開く")
                        .accessibilityHint("保存したBGMを検索して再生します")
                    // The per-video sound effects, beside BGM and ジングル: the details panel has no
                    // room for that surface (user, 2026-12-01). The title stays one short word
                    // because this row truncates anything longer to an ellipsis.
                    Button("効果音") { session.showAudioWindow() }
                        .accessibilityLabel("効果音ウィンドウを開く")
                        .accessibilityHint("開いている動画のBGMと効果音を編集します")
                        .disabled(session.selectedVideo == nil)
                    Button("ジングル") { openWindow(id: JingleLibraryView.windowID) }
                        .accessibilityLabel("ジングルライブラリを開く")
                        .accessibilityHint("保存したジングルをプレビューします")
                    Button("字幕") { openWindow(id: SubtitleLibraryView.windowID) }
                        .accessibilityLabel("字幕プリセットを開く")
                        .accessibilityHint("登録済みの字幕スタイルと配色を選び、開いている動画に適用します")
                    // The running build, in one window a person can read and copy; an agent reads
                    // the same line with `TranscriptViewer --build-id` (user, 2026-11-30).
                    Button("ビルド") { openWindow(id: BuildInfoView.windowID) }
                        .accessibilityLabel("ビルド情報を開く")
                        .accessibilityHint("実行中のビルドID・ビルド時刻・コミットを表示します")
                    Spacer(minLength: 0)
                }
                .frame(minHeight: Chrome.hit)
                .padding(.horizontal, 12)
                .padding(.vertical, 4)
                VideoOrderControls(key: $videoOrder, newestFirst: $videoNewestFirst)
                List(selection: $session.selectedVideoID) {
                    ForEach(listedSources, id: \.video.id) { source in
                        Section {
                            // One row per URL, with its chunks nested and closed by default: the
                            // chunks of a live capture are one item to a person, and opening them
                            // must not need a second list (user, 2026-12-05).
                            chunkRow(source.chunks[0], index: 0, count: source.chunks.count)
                            if source.chunks.count > 1,
                                expandedChunks.contains(source.video.sourceKey)
                            {
                                ForEach(
                                    Array(source.chunks.enumerated().dropFirst()),
                                    id: \.element.id
                                ) { index, video in
                                    chunkRow(video, index: index, count: source.chunks.count)
                                }
                            }
                            // A drawn rule, because a sidebar list draws no separators of its own
                            // (user, 2026-12-05): each item's boundary stays visible.
                            Divider()
                        }
                    }
                    // A fetched video has no movie until its pipeline delivers one, so without
                    // these rows the newest video shows no progress in this list (user, 2026-11-26).
                    if !pendingJobs.isEmpty {
                        Section("取り込み中") {
                            ForEach(pendingJobs) { job in
                                PendingIntakeRow(job: job)
                            }
                        }
                    }
                }
                .accessibilityLabel("動画一覧")
                .onCopyCommand { copiedSelection() }
                .task(id: session.videos.map(\.title)) {
                    await session.channels.load(titles: session.videos.map(\.title))
                }
                // The order this list shows is the order playback follows when a movie ends.
                .task(id: listedVideos.map(\.id)) {
                    session.listedOrder = listedVideos.map(\.id)
                }
                // A sidebar still scanning and a library holding no movie used to draw the same
                // blank list, so neither could be told from a list that never loaded (user,
                // 2026-11-23).
                .overlay {
                    if listedVideos.isEmpty && pendingJobs.isEmpty {
                        ContentUnavailableView {
                            Label(
                                session.isScanning ? "読み込み中…" : "動画がありません",
                                systemImage: session.isScanning ? "hourglass" : "film")
                        } description: {
                            Text(
                                session.isScanning
                                    ? "\(session.libraryPath) を読み込んでいます"
                                    : "「フォルダを開く」でフォルダを選ぶか、「再読み込み」を押してください（\(session.libraryPath)）"
                            )
                        }
                        .accessibilityIdentifier("video-list-state")
                    }
                }
                .navigationTitle("動画")
                Text("ライブラリ: \(session.libraryName)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 12)
                HStack {
                    if session.narrativeSummary.isBatchRunning {
                        Button("一括生成を停止") { session.summaryBatchRun = nil }
                            .disabled(session.summaryBatchRun == nil)
                    } else {
                        Button("新しい順にすべて要約") { session.summaryBatchRun = UUID() }
                            .disabled(session.videos.isEmpty || session.isScanning)
                            .accessibilityIdentifier("generate-library-summaries")
                            .help("読み込み済み動画だけを新しい順に処理します。完了済みは再利用します。")
                    }
                    Spacer()
                }
                .padding(12)
                if let progress = session.narrativeSummary.libraryProgress {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(
                            "要約：処理済み \(progress.completed)/\(progress.total)・成功 \(progress.succeeded)・失敗 \(progress.failures.count)"
                        )
                        .accessibilityIdentifier("summary-batch-progress")
                        if let date = progress.currentDate {
                            Text("生成中：\(date)")
                        } else if progress.wasCancelled {
                            Text("一括生成を停止しました。完了した要約は再利用できます。")
                        } else if !progress.isRunning {
                            Text(
                                progress.failures.isEmpty
                                    ? "読み込み済み動画の要約が完了しました。" : "失敗した動画があります。再実行で未完了分を試します。")
                        }
                    }
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(12)
                    .help(progress.failures.joined(separator: "\n"))
                }
                if let notice = session.volumeNotice {
                    Text(notice)
                        .font(.callout)
                        .foregroundStyle(.orange)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 12)
                        .accessibilityIdentifier("volume-notice")
                }
                if !session.scanIssues.isEmpty {
                    Text("未読込 \(session.scanIssues.count) 件")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 8)
                        .help(session.scanIssues.joined(separator: "\n"))
                        .accessibilityLabel("未読込 \(session.scanIssues.count) 件")
                        .accessibilityHint("カーソルを合わせると理由を表示します")
                }
            }
            .toolbar {
                Button("フォルダを開く") {
                    session.chooseFolder(panel: directoryPanel())
                }
                .frame(minHeight: Chrome.hit)
                .accessibilityHint("動画とCSV/SRT字幕が入ったフォルダを選びます")
                Button("再読み込み") {
                    session.refreshLibrary()
                }
                .frame(minHeight: Chrome.hit)
                .disabled(session.isScanning)
                .keyboardShortcut("r", modifiers: [.command])
                .accessibilityLabel("ライブラリを再読み込み")
                .accessibilityHint("追加された動画とCSV/SRT字幕を読み直します")
                Button("検索") {
                    session.showsSearch = true
                }
                .frame(minHeight: Chrome.hit)
                .keyboardShortcut("f", modifiers: [.command])
                .accessibilityLabel("検索画面を開く")
                .accessibilityHint("字幕を検索して発話の先頭から再生します")
                Button("配信中") {
                    showsLiveCapture = true
                }
                .frame(minHeight: Chrome.hit)
                .accessibilityLabel("配信中のYouTubeを取得")
                .accessibilityHint("配信中のチャンク取得と処理を始め、切り抜きを作ります")
            }
            .navigationSplitViewColumnWidth(
                min: Chrome.sidebarWidths.min, ideal: Chrome.sidebarWidths.ideal,
                max: Chrome.sidebarWidths.max)
        } detail: {
            if let video = session.selectedVideo {
                // The window's height decides how tall the player may be, so the tab picker and
                // its panel are never pushed out of a short window (the export menu used to
                // vanish that way, 2026-11-19).
                GeometryReader { proxy in
                    // The export bar gets its height first and the rows take the rest, clipped: a
                    // window too short for the whole panel pushed the 書き出し button out of sight
                    // before (user, 2026-11-21).
                    VStack(spacing: 0) {
                        VStack(alignment: .leading, spacing: 12) {
                            // Pinned above everything that scrolls, so the video stays in sight while a
                            // clip, the summary or the transcript is browsed.
                            PlayerSurface(
                                player: session.player, selectedMovie: video.movieURL,
                                captions: session.captions.overlaySettings,
                                reportCaptionIssue: session.captions.report,
                                crop: session.export.showsCropEditor ? nil : session.export.crop,
                                cropFrame: session.export.frameSize,
                                editingCrop: session.export.showsCropEditor,
                                moveCrop: { session.export.setCrop($0) },
                                fade: session.joinFade,
                                fadePlayer: session.fadePlayer
                            )
                            .accessibilityLabel("動画プレーヤー \(video.title)")
                            .frame(maxWidth: .infinity)
                            // The dragged height, so the divider resizes it; a short window clips it
                            // rather than taking the divider's drag away (user, 2026-11-17).
                            .frame(
                                height: playerHeight(
                                    fitting: proxy.size.height - pinnedFooterHeight)
                            )
                            .layoutPriority(1)
                            .clipped()
                            .overlay(alignment: .topTrailing) {
                                if showsSubtitlePresets {
                                    SubtitlePresetPanel(captions: session.captions) {
                                        showsSubtitlePresets = false
                                    }
                                    .padding(12)
                                }
                            }
                            PlayerHeightHandle(height: $playerHeight)
                            if session.export.showsCropEditor {
                                CropEditorBar(model: session.export)
                            }
                            if session.isUnavailable(video) {
                                Text("SSD 未接続のため再生できません。接続し直すと続きから開きます。")
                                    .font(.callout)
                                    .foregroundStyle(.orange)
                            }
                            // One row when the detail is wide enough, else the buttons go below the
                            // speed, so nothing is pushed past the window's edge (user, 2026-11-12).
                            ViewThatFits(in: .horizontal) {
                                HStack {
                                    playbackSpeed(video)
                                    playbackButtons(video)
                                    Spacer(minLength: 0)
                                }
                                VStack(alignment: .leading) {
                                    HStack {
                                        playbackSpeed(video)
                                        Spacer(minLength: 0)
                                    }
                                    HStack {
                                        playbackButtons(video)
                                        Spacer(minLength: 0)
                                    }
                                }
                            }
                            // The copied confirmation hangs below the readout; keep it above the
                            // timeline drawn after this row.
                            .zIndex(1)
                            SpeakerChips(model: session.captions)
                            if video.isOriginalOnly {
                                // Playback only: no transcript, summary, excitement, clips or BGM, so
                                // selecting an unedited original never starts a model.
                                Text("未編集の原本です。字幕・要約・切り抜き・BGMはありません。")
                                    .font(.callout)
                                    .foregroundStyle(.secondary)
                                    .accessibilityIdentifier("original-only-note")
                                Spacer()
                            } else if !video.hasTranscript {
                                // A delivery whose captions were removed has nothing to list, but it
                                // still plays, so it stays selectable (user, 2026-12-06).
                                Text("字幕のない納品物です。再生のみできます。")
                                    .font(.callout)
                                    .foregroundStyle(.secondary)
                                    .accessibilityIdentifier("no-transcript-note")
                                Spacer()
                            } else {
                                // The lists below take the room the timeline does not need (10-30, 11-09).
                                TimelineArea(
                                    clipsOpen: [.clips, .export].contains(session.detailTab)
                                ) {
                                    timeline
                                }
                                // Outside the scroll area, so the BGM stays visible however short it gets.
                                VideoBGMControls(model: session.videoBGM)
                                Picker("表示内容", selection: $session.detailTab) {
                                    // 切り抜き first, and the tab a video opens on: it is what the
                                    // window is used for (user, 2026-12-02).
                                    Text("切り抜き").tag(DetailTab.export)
                                    Text("要約").tag(DetailTab.summary)
                                    Text("認識結果").tag(DetailTab.utterances)
                                    Text("おすすめ").tag(DetailTab.clips)
                                }
                                .pickerStyle(.segmented)
                                .controlSize(.large)
                                switch session.detailTab {
                                case .summary:
                                    windowHeader("要約", opening: "要約を別ウィンドウで開く") {
                                        session.showSummaryWindow()
                                    }
                                    if session.summaryWindowIsOpen {
                                        ContentUnavailableView {
                                            Label("要約は別ウィンドウで表示しています", systemImage: "macwindow")
                                        } description: {
                                            Text("ウィンドウを閉じると、ここに戻ります")
                                        } actions: {
                                            Button("要約のウィンドウを前面に表示") {
                                                session.showSummaryWindow()
                                            }
                                        }
                                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                                    } else {
                                        NarrativeSummaryView(
                                            video: video, model: session.narrativeSummary
                                        ) { seconds in
                                            session.seek(to: seconds)
                                        }
                                        .id(video.id)
                                    }
                                case .clips:
                                    ScrollView {
                                        ClipsPanel(
                                            model: session.clips,
                                            play: { clip, index, repeatMode in
                                                session.play(
                                                    clip, range: index, repeatMode: repeatMode)
                                            },
                                            seek: { seconds in
                                                session.seek(to: seconds)
                                            })
                                    }
                                    .frame(minHeight: Chrome.clipsMinHeight, maxHeight: .infinity)
                                    .layoutPriority(1)
                                case .export:
                                    exportWaveform
                                    ExportPanel(session: session)
                                        .frame(
                                            minHeight: Chrome.clipsMinHeight, maxHeight: .infinity
                                        )
                                        .layoutPriority(1)
                                case .utterances:
                                    windowHeader("認識結果", opening: "認識結果を別ウィンドウで開く") {
                                        session.showUtteranceWindow()
                                    }
                                    UtteranceListView(session: session)
                                }
                            }
                        }
                        .padding(12)
                        // A window shorter than every row keeps the player at the top and cuts the
                        // rows at the bottom; centring the overflow hid the movie's top under the
                        // toolbar.
                        .frame(
                            width: proxy.size.width,
                            height: max(0, proxy.size.height - pinnedFooterHeight), alignment: .top
                        )
                        .clipped()
                        if session.detailTab == .export {
                            ExportFooter(session: session)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 6)
                                .frame(
                                    width: proxy.size.width, height: Chrome.exportFooterHeight,
                                    alignment: .leading
                                )
                                .background(.bar)
                                .onGeometryChange(for: CGRect.self) {
                                    $0.frame(in: .global)
                                } action: {
                                    LayoutProbe.footer = $0
                                }
                        }
                    }
                    .frame(width: proxy.size.width, height: proxy.size.height, alignment: .top)
                    .onGeometryChange(for: CGRect.self) {
                        $0.frame(in: .global)
                    } action: {
                        LayoutProbe.detail = $0
                    }
                    .navigationTitle(
                        video.broadcastStartJST.map { "\($0) \(video.title)" } ?? video.title)
                }
            } else {
                ContentUnavailableView(
                    "動画を選択",
                    systemImage: "film",
                    description: Text("左の一覧から動画を選ぶか、フォルダを開いてください")
                )
            }
        }
        .navigationSplitViewStyle(.balanced)
        .frame(minWidth: Chrome.windowMinWidth, minHeight: 520)
        .onChange(of: session.selectedVideoID) { _, _ in
            session.handleVideoChange()
        }
        .task {
            session.loadDefaultLibrary()
        }
        // What the pipeline actually finished, read from the queues themselves.
        .task {
            guard let intake else { return }
            while !Task.isCancelled {
                await intake.refresh()
                try? await Task.sleep(for: .seconds(30))
            }
        }
        .task(id: session.usesDefaultLibraries) {
            await session.observeDefaultLibraryUpdates()
        }
        .task(id: session.summaryBatchRun) {
            guard session.summaryBatchRun != nil else { return }
            await session.narrativeSummary.generateLibrary(videos: session.videos)
        }
        .onReceive(
            NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification),
            perform: refreshOnActivation
        )
        .sheet(isPresented: $session.showsSearch) {
            SearchScreen(session: session)
        }
        .sheet(isPresented: $showsLiveCapture) {
            LiveCaptureView()
        }
        .alert("読み込みエラー", isPresented: $session.showsError) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(session.errorText)
        }
    }

    /// The player's height, never so tall that the tab picker and its panel are pushed out of a
    /// short window: the export menu used to vanish that way (user, 2026-11-19).
    /// The height the pinned export bar takes from the player's room, while that bar is shown.
    private var pinnedFooterHeight: CGFloat {
        session.detailTab == .export ? Chrome.exportFooterHeight : 0
    }

    func playerHeight(fitting available: CGFloat) -> CGFloat {
        let wanted = Chrome.clampedPlayerHeight(playerHeight)
        guard available.isFinite, available > 0 else { return wanted }
        let most = max(Chrome.playerHeightRange.lowerBound, available - Chrome.detailReservedHeight)
        return min(wanted, most)
    }

    private var timeline: some View {
        VStack(alignment: .leading, spacing: 10) {
            // The volume data and speech density that drive the excitement estimate, at the
            // place the removed "タイムライン" heading occupied (user, 2026-11-11).
            VolumeDensityTimeline(
                levels: session.videoBGM.videoLevels,
                cues: session.utterances,
                duration: session.duration,
                currentSeconds: session.currentSeconds
            ) { seconds in
                session.seek(to: seconds)
            }
            if let video = session.selectedVideo {
                ExcitementSection(
                    transcriptURL: video.transcriptURL, currentSeconds: session.currentSeconds
                ) { seconds in
                    session.seek(to: seconds)
                }
            }
        }
    }

    /// Detailed audio waveform of the movie's own audio, with zoom and start/end drag handles.
    private var exportWaveform: some View {
        CropWaveformView(
            levels: session.videoBGM.waveformLevels,
            windowWaveform: session.videoBGM.windowWaveform,
            duration: session.sliderUpperBound,
            currentSeconds: session.currentSeconds,
            model: session.export,
            onRequestWindow: { start, end, columns in
                session.videoBGM.requestWaveformWindow(start: start, end: end, columns: columns)
            },
            // ⌥-drag on the strip scrubs the playhead, so the current position is placed by the
            // mouse at whatever the zoom shows (user, 2026-11-29).
            onScrub: { seconds in session.seek(to: seconds) }
        )
    }

    /// Dragging over the transcript's span adds an export range; it shows on the export tab only
    /// (user, 2026-11-09).
    private var exportSelector: some View {
        TimelineBar(
            utterances: session.utterances,
            duration: session.sliderUpperBound,
            currentSeconds: session.currentSeconds,
            selectedID: session.selectedUtteranceID
        ) { start, end in
            session.export.ranges.append(ExportRange(start: start, end: end))
        }
        .frame(height: 28)
        .help("ドラッグで範囲を選ぶと書き出しの範囲に追加します")
        .accessibilityHidden(true)
    }

    /// A tab's heading with the button that opens its content in a window of its own.
    func windowHeader(_ title: String, opening help: String, open: @escaping () -> Void)
        -> some View
    {
        HStack(spacing: 8) {
            Text(title)
                .font(.title2)
                .accessibilityAddTraits(.isHeader)
            Button(action: open) {
                Image(systemName: "macwindow")
                    .frame(width: Chrome.hit, height: Chrome.hit)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.borderless)
            .help(help)
            .accessibilityLabel(help)
            Spacer()
        }
    }

    /// An icon button's whole 44pt square is clickable; VoiceOver reads the title.
    @ViewBuilder func playbackSpeed(_ video: VideoTranscript) -> some View {
        // The position sits beside the speed, where it is read together with it
        // (user, 2026-11-11); a click copies it.
        PlaybackTimeReadout(session: session)
        Picker("再生速度", selection: $session.playbackSpeed) {
            ForEach(PlaybackSpeed.allCases, id: \.self) { speed in
                Text(speed.label).tag(speed)
            }
        }
        .pickerStyle(.segmented)
        .controlSize(.large)
        .frame(minWidth: 240, maxWidth: 360)
        .accessibilityLabel("再生速度")
    }

    @ViewBuilder func playbackButtons(_ video: VideoTranscript) -> some View {
        if session.selectedEntry?.originalMovieURL != nil {
            movieChoice
        }
        Button {
            session.togglePlayback()
        } label: {
            iconLabel(session.transportTitle, systemImage: session.isPlaying ? "pause.fill" : "play.fill")
        }
        .buttonStyle(.borderless)
        .help(session.isPlaying ? "Space: 一時停止" : "Space: 再生")
        .accessibilityLabel(session.transportTitle)
        .accessibilityIdentifier("play-pause")
        // Reverse playback, beside play/pause: the movie runs backwards at the chosen speed
        // (user, 2026-12-05).
        Button {
            session.toggleReversePlayback()
        } label: {
            iconLabel(
                "逆再生", systemImage: session.playsBackwards ? "backward.fill" : "forward.fill")
        }
        .buttonStyle(.borderless)
        .help(session.playsBackwards ? "逆再生をやめる" : "逆再生する")
        .accessibilityLabel("逆再生")
        .accessibilityIdentifier("reverse-playback")
        Button {
            session.skip(by: -10)
        } label: {
            iconLabel("10秒戻す", systemImage: "gobackward.10")
        }
        .buttonStyle(.borderless)
        .keyboardShortcut(.leftArrow, modifiers: [])
        .help("←: 10秒戻す")
        Button {
            session.skip(by: 10)
        } label: {
            iconLabel("10秒送る", systemImage: "goforward.10")
        }
        .buttonStyle(.borderless)
        .keyboardShortcut(.rightArrow, modifiers: [])
        .help("→: 10秒送る")
        Button {
            session.skip(by: -1)
        } label: {
            iconLabel("1秒戻す", systemImage: "gobackward")
        }
        .buttonStyle(.borderless)
        .keyboardShortcut(",", modifiers: [])
        .help(",: 1秒戻す")
        Button {
            session.skip(by: 1)
        } label: {
            iconLabel("1秒送る", systemImage: "goforward")
        }
        .buttonStyle(.borderless)
        .keyboardShortcut(".", modifiers: [])
        .help(".: 1秒送る")
        Toggle(isOn: $session.loopsVideo) {
            iconLabel("ループ再生", systemImage: "repeat")
        }
        .toggleStyle(.button)
        .buttonStyle(.borderless)
        .keyboardShortcut("l", modifiers: [])
        .help("L: この動画を最後まで再生したら頭から繰り返す（シークするので一瞬途切れます）")
        .accessibilityIdentifier("loop-video")
        // The presets are reachable from the video itself, so choosing one never needs the
        // sidebar (user, 2026-11-24).
        Toggle(isOn: $showsSubtitlePresets) {
            iconLabel("字幕プリセット", systemImage: "textformat")
        }
        .toggleStyle(.button)
        .buttonStyle(.borderless)
        .help("動画の上で字幕プリセットを選び、この動画に適用します")
        .accessibilityIdentifier("subtitle-presets")
        if LoopClipFiles.holdsBGM(video.movieURL) {
            Button {
                session.player.pause()
                seamlessLoopMovie = SeamlessLoopMovie(url: video.movieURL)
            } label: {
                iconLabel("途切れなくループ再生", systemImage: "infinity")
            }
            .buttonStyle(.borderless)
            .help("書き出した切り抜きを実際のループと同じく継ぎ目なしで繰り返す")
            .accessibilityIdentifier("seamless-loop")
            .sheet(item: $seamlessLoopMovie) { movie in
                SeamlessLoopSheet(movie: movie.url)
            }
        }
        CaptionControls(model: session.captions)
        CaptionEditButton(
            captions: session.captions, seconds: session.currentSeconds)
    }

    /// Segments, not a menu: Japanese menu item titles crash on highlight (2026-11-03).
    var movieChoice: some View {
        HStack {
            Picker("表示する動画", selection: $session.showsOriginal) {
                Text("編集済み").tag(false)
                Text("元動画").tag(true)
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .fixedSize()
            .help("O: 編集済みの動画と元動画を切り替えます。字幕と認識結果は編集済みの動画のものです")
            .accessibilityLabel("表示する動画")
            Button {
                session.showsOriginal.toggle()
            } label: {
                iconLabel("編集済みと元動画を切り替え", systemImage: "arrow.left.arrow.right")
            }
            .buttonStyle(.borderless)
            .keyboardShortcut("o", modifiers: [])
            .help("O: 編集済みと元動画を切り替え（対応表があれば同じ場面へ移動）")
            if session.showsOriginal, let original = session.selectedVideo {
                Button("Copy Path", systemImage: "doc.on.doc") { copyPath(original.movieURL.path) }
                    .help("元動画のパスをコピーします")
            }
        }
    }

    func iconLabel(_ title: String, systemImage: String) -> some View {
        Label(title, systemImage: systemImage)
            .labelStyle(.iconOnly)
            .font(.title2)
            .frame(width: Chrome.hit, height: Chrome.hit)
            .contentShape(Rectangle())
    }

    func fileMenu(for video: VideoTranscript) -> some View {
        Group {
            Button("Reveal Finder", systemImage: "folder") { revealInFinder(video.movieURL) }
                .help("動画ファイルをFinderで表示します")
            Button("Copy Path", systemImage: "doc.on.doc") { copyPath(video.movieURL.path) }
                .help("動画ファイルのパスをコピーします")
            if hasLayers(video.movieURL) {
                Button("レイヤーを重ねて書き出す", systemImage: "square.3.layers.3d") {
                    exportLayers(video)
                }
                .help("背景とキャラクターを重ねた動画を、元の動画の隣に書き出します")
            }
            Button("Delete", systemImage: "trash", role: .destructive) { deleteMovie(video) }
                .help("動画ファイルをゴミ箱に移動します（あとで戻せます）")
        }
    }

    /// Whether the movie carries separated layers (`layers.json`) to stack.
    func hasLayers(_ movie: URL) -> Bool {
        FileManager.default.fileExists(
            atPath: movie.deletingLastPathComponent().appending(path: LayerManifest.fileName)
                .path(percentEncoded: false))
    }

    /// Write the stack beside the movie, once: the copy itself is never replaced.
    func exportLayers(_ video: VideoTranscript) {
        Task {
            do {
                guard let written = try await LayeredMovie.export(movie: video.movieURL) else {
                    return
                }
                revealInFinder(written)
            } catch {
                session.errorText = "レイヤーを書き出せません: \(error.localizedDescription)"
                session.showsError = true
            }
        }
    }

    /// Delete in the video list: the movie goes to the Trash, so a wrong click stays recoverable
    /// (user, 2026-11-21). Sidecars stay beside it in the Trash with the movie's own name.
    func deleteMovie(_ video: VideoTranscript) {
        if session.playingVideoID == video.movieURL {
            session.player.pause()
            session.player.replaceCurrentItem(with: nil)
        }
        NSWorkspace.shared.recycle([video.movieURL]) { _, error in
            Task { @MainActor in
                if let error { session.errorText = "動画を削除できません: \(error.localizedDescription)" }
                session.refreshLibrary()
            }
        }
    }

    /// Cmd+C in the video list: the selected video's path, as its Copy Path (user, 2026-11-14).
    func copiedSelection() -> [NSItemProvider] {
        guard let path = session.selectedEntry?.movieURL.path else { return [] }
        return [NSItemProvider(object: path as NSString)]
    }

    func refreshOnActivation(_: Notification) {
        session.refreshLibrary()
    }
}

/// The short "copied" confirmation under the playhead readout, hidden again after a moment.
@MainActor @Observable
final class PlaybackTimeConfirmation {
    private(set) var copied = false
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var hiding: Task<Void, Never>?

    func show(hideAfter: Duration = .seconds(1.2)) {
        hiding?.cancel()
        generation += 1
        let current = generation
        copied = true
        hiding = Task { @MainActor in
            do { try await Task.sleep(for: hideAfter) } catch { return }
            guard current == generation else { return }
            copied = false
        }
    }

    func cancel() { hiding?.cancel() }
}

/// Position and length: the playhead to the millisecond, the length in whole seconds. Its own
/// view, so the 30 Hz playhead redraws only it. A click copies the playhead and shows a short
/// confirmation below it (user, 2026-11-11).
struct PlaybackTimeReadout: View {
    let session: PlaybackSession
    /// Writes the copied playhead; injectable so tests never touch the pasteboard.
    var copy: (String) -> Void
    var hideAfter: Duration
    @State private var confirmation: PlaybackTimeConfirmation

    init(
        session: PlaybackSession,
        copy: @escaping (String) -> Void = { text in
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
        },
        hideAfter: Duration = .seconds(1.2),
        confirmation: PlaybackTimeConfirmation = PlaybackTimeConfirmation()
    ) {
        self.session = session
        self.copy = copy
        self.hideAfter = hideAfter
        _confirmation = State(initialValue: confirmation)
    }

    private var position: String { PlaybackClock.label(session.displaySeconds) }
    private var text: String { "\(position) / \(PlaybackClock.shortLabel(session.duration))" }

    var body: some View {
        Button {
            copy(position)
            confirmation.show(hideAfter: hideAfter)
        } label: {
            Text(text)
                .font(.title3.monospacedDigit())
                .lineLimit(1)
                .fixedSize()
        }
        .buttonStyle(.plain)
        .contentShape(Rectangle())
        .help("クリックすると再生位置をコピーします")
        .accessibilityLabel("再生位置 \(text)")
        .accessibilityIdentifier("playback-time")
        .accessibilityHint("クリックすると再生位置をコピーします")
        .overlay(alignment: .bottom) {
            if confirmation.copied {
                Text("コピーしました")
                    .font(.caption)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(.regularMaterial, in: Capsule())
                    .offset(y: 26)
                    .accessibilityIdentifier("playback-time-copied")
                    .transition(.opacity)
            }
        }
        .animation(.easeOut(duration: 0.15), value: confirmation.copied)
        .onDisappear { confirmation.cancel() }
    }
}

struct TimelineBar: View {
    let utterances: [TranscriptCue]
    let duration: Double
    let currentSeconds: Double
    let selectedID: Int?
    /// Receives a range dragged across the bar, in seconds.
    var select: (Double, Double) -> Void = { _, _ in }
    /// The range being dragged, in fractions of the bar.
    @State var dragged: ClosedRange<Double>?

    func drag(_ value: DragGesture.Value, width: CGFloat, ended: Bool) {
        drag(from: value.startLocation.x, to: value.location.x, width: width, ended: ended)
    }

    /// Shows the range dragged so far; once released, a non-empty one is selected.
    func drag(from: CGFloat, to: CGFloat, width: CGFloat, ended: Bool) {
        let span = Self.span(from, to, width: width)
        guard ended else {
            dragged = span
            return
        }
        dragged = nil
        guard let span, span.upperBound > span.lowerBound else { return }
        select(span.lowerBound * duration, span.upperBound * duration)
    }

    /// The fractions of a `width`-wide bar between two x positions; nil for no width.
    static func span(_ from: CGFloat, _ to: CGFloat, width: CGFloat) -> ClosedRange<Double>? {
        guard width > 0 else { return nil }
        let start = min(max(Double(from / width), 0), 1)
        let end = min(max(Double(to / width), 0), 1)
        return min(start, end)...max(start, end)
    }

    var body: some View {
        Canvas { context, size in
            let span = max(duration, 0.001)
            let track = Path(roundedRect: CGRect(origin: .zero, size: size), cornerRadius: 6)
            context.fill(track, with: .color(.secondary.opacity(0.25)))
            for cue in utterances {
                let x = cue.startSeconds / span * size.width
                let width = max((cue.endSeconds - cue.startSeconds) / span * size.width, 2)
                let rect = CGRect(x: x, y: 4, width: width, height: max(size.height - 8, 4))
                let selected = cue.id == selectedID
                context.fill(
                    Path(roundedRect: rect, cornerRadius: 3),
                    with: .color(selected ? Color.primary : Color.primary.opacity(0.4))
                )
            }
        }
        .drawingGroup()
        .overlay {
            GeometryReader { geometry in
                let width = geometry.size.width
                ZStack(alignment: .leading) {
                    if let dragged {
                        Rectangle()
                            .fill(.tint.opacity(0.35))
                            .frame(width: (dragged.upperBound - dragged.lowerBound) * width)
                            .offset(x: dragged.lowerBound * width)
                    }
                    Rectangle()
                        .fill(.primary)
                        .frame(width: 2, height: geometry.size.height)
                        .offset(x: currentSeconds / max(duration, 0.001) * width)
                }
                .frame(width: width, height: geometry.size.height, alignment: .leading)
                .contentShape(Rectangle())
                .gesture(
                    DragGesture(minimumDistance: 3)
                        .onChanged { drag($0, width: width, ended: false) }
                        .onEnded { drag($0, width: width, ended: true) })
            }
        }
    }
}
