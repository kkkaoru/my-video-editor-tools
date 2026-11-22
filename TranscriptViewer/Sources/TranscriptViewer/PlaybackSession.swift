import AVFoundation
import AppKit
import Foundation
import Observation
import SwiftUI
import TranscriptCore

/// What fills the detail's lower half under the always-visible player.
enum DetailTab: Hashable {
    case summary
    case utterances
    case clips
    case export
}

@MainActor
@Observable
final class PlaybackSession {
    typealias CatalogLoader =
        @MainActor (
            URL, @escaping @MainActor @Sendable (Result<CatalogScan, Error>) -> Void
        ) -> Void
    typealias ManifestLoader =
        @MainActor (
            URL, @escaping @MainActor @Sendable (Result<[URL], Error>) -> Void
        ) -> Void
    static let catalogRefreshInterval: Duration = .seconds(30)
    static let positionsKey = "TranscriptViewer.playbackPositions"
    static let originalsKey = "TranscriptViewer.originalShown"
    /// The last watched movie's `PlaybackResume` key, reopened on the next launch.
    nonisolated static let lastVideoKey = "TranscriptViewer.lastVideo"
    /// Playback saves its position at most this often (and on pause, seek, switch and quit).
    static let positionSaveInterval = 5.0
    /// The readout's own observer: periodic observers fire only while time moves, so a paused
    /// player costs nothing, and only the readout reads `displaySeconds`.
    static let clockInterval = CMTime(value: 1, timescale: 30)

    var videos: [VideoTranscript] = [] {
        // Read once per listing, not each time the list is drawn.
        didSet {
            movieCreationDates = VideoOrder.creationDates(of: videos)
            let listed = videos
            Task { await durations.load(listed) }
        }
    }
    /// The listed movies' file creation dates, for the list's ファイル作成日 order.
    private(set) var movieCreationDates: [URL: Date] = [:]
    /// The listed movies' lengths, for the sidebar rows and the search results.
    let durations = VideoDurations()
    /// The listed entry chosen in the sidebar; every change is remembered as the last watched
    /// movie, which the next launch reopens.
    var selectedVideoID: URL? {
        didSet {
            guard selectedVideoID != oldValue, let selectedVideoID else { return }
            positionDefaults?.set(
                PlaybackResume.key(for: selectedVideoID), forKey: Self.lastVideoKey)
        }
    }
    private(set) var utterances: [TranscriptCue] = []
    var selectedUtteranceID: Int?
    var currentSeconds = 0.0
    /// The playhead for the millisecond readout, refreshed every `clockInterval` while playing.
    private(set) var displaySeconds = 0.0
    var searchQuery = ""
    var searchScope = SearchScope.allVideos
    var searchHits: [SearchHit] = []
    var isSearching = false
    private(set) var catalogRevision = 0
    private(set) var usesDefaultLibraries = false
    var showsSearch = false
    var columnVisibility: NavigationSplitViewVisibility = .all
    var detailTab = DetailTab.summary
    var summaryBatchRun: UUID?
    var errorText = ""
    var showsError = false
    var scanIssues: [String] = []
    let player = AVPlayer()
    /// Plays the opened movie again from its start each time it ends; off for a new movie.
    var loopsVideo = false {
        didSet {
            guard loopsVideo != oldValue else { return }
            applyLoop()
        }
    }
    /// The joined order the export panel's 順に再生 plays: this movie's ranges and the movies
    /// its saved groups link to, in the order the join export writes (user, 2026-11-19).
    private(set) var joinPlaying: (movie: URL, ranges: [ClipRange], piece: Int)?
    private var joinCursor: ClipCursor?
    /// Which range of the joined piece is playing; the app's own self-check reads it.
    var joinRangeIndex: Int? { joinCursor?.index }
    private var joinPieces: [ExportJoin.Piece] = []
    private var joinIndex = 0
    /// Whether the joined order starts each piece's BGM over, as only 順に再生 asks for.
    private var joinRestartsBGM = false
    private var joinBGMStarted = false
    /// A piece that switched movies plays once its item has taken the piece's seek: replacing the
    /// item pauses, so a `play()` issued before that leaves the piece stopped at its start.
    private var pendingJoinPlay = false
    /// Set while the join itself switches movies, so that switch does not end the join.
    private var joinSwitching = false
    let narrativeSummary: NarrativeSummaryModel
    let videoBGM: VideoBGMModel
    let clips: ClipsModel
    let channels: ChannelsModel
    let captions: CaptionsModel
    let export: ExportModel
    var playbackSpeed = PlaybackSpeed.normal {
        didSet {
            player.defaultRate = playbackSpeed.rawValue
            if player.rate != 0 {
                player.rate = playbackSpeed.rawValue
            }
        }
    }

    private var libraryRoot: URL?
    private var scanningRoot: URL?
    private var scanGeneration = 0
    private var openedVideoID: URL?
    /// The movie whose BGM is open, so a join piece of another movie does not reopen it.
    private var bgmMovie: URL?
    /// The movie the player has loaded; a join piece of another movie opens it here while the
    /// sidebar selection stays on the selected movie. The app's own self-check reads it.
    var playingVideoID: URL? { openedVideoID }
    /// The opened movie's own stamp: a re-rendered delivery replaces the file in place, so the
    /// same path can hold a different movie (a new first cut, another length).
    private var openedStamp: String?
    /// Last position per movie (`PlaybackResume.key`); persisted only with `positionDefaults`.
    private(set) var positions: [String: Double]
    /// Deliveries (`PlaybackResume.key`) shown as their original; saved with `positionDefaults`.
    private(set) var originalShown: Set<String>
    private let positionDefaults: UserDefaults?
    /// The opened movie whose saved position is still being applied: its player time is not
    /// its position yet, so nothing is recorded for it meanwhile.
    private var pendingResume: URL?
    /// Where the next opened movie starts once its length is known: the moment just shown in the
    /// other of a delivery and its original.
    private var mappedStart: Double?
    /// Where a skip or seek is taking the player: its own time moves only once the seek lands, so
    /// steps pressed in a row (1秒送る twice) count from here.
    @ObservationIgnored private var seekingTo: Double?
    /// Where a clip jump started, and how many reports from that old position to drop: the
    /// player keeps reporting it for a tick or two, which would read as a seek away.
    @ObservationIgnored private var jumpFrom: Double?
    @ObservationIgnored private var staleAfterJump = 0
    private var lastSavedSeconds = 0.0
    /// Set once the first catalog has chosen a movie: a refresh must not reopen the last one.
    private var didRestoreLastVideo = false
    /// Volumes (standardized paths) that went away while holding listed videos.
    private(set) var missingVolumes: Set<String> = []
    private let isMountPoint: (URL) -> Bool
    @ObservationIgnored private var observers: [NSObjectProtocol] = []
    @ObservationIgnored private var pauseObservation: NSKeyValueObservation?
    @ObservationIgnored private var loopObserver: NSObjectProtocol?

    var libraryName: String { libraryRoot?.lastPathComponent ?? "未選択" }
    var isScanning: Bool { scanningRoot != nil }

    private var timeObserver: Any?
    private var clockObserver: Any?
    /// Captions are burned into the video; an embedded subtitle track would show twice.
    private(set) var legibleSelection: Task<Void, Never>?
    private var utterancePanel: NSWindow?
    private var summaryPanel: NSWindow?
    /// The summary shows in one place at a time, since showing it starts its model: in its own
    /// window while that is open, otherwise in the summary tab.
    private(set) var summaryWindowIsOpen = false
    @ObservationIgnored private var summaryClosing: NSObjectProtocol?
    private let readLibraryRoot: () -> URL?
    private let saveLibraryRoot: (URL) -> Void
    private let defaultLibrary: URL
    private let defaultAdditionalLibraries: [URL]
    private let defaultManifest: URL
    private let readManifest: ManifestLoader
    /// Explicit additions and configured ordinary-startup libraries are kept separate.
    private var additionalRoots: [URL] = []
    private let presentWindow: (NSWindow) -> Void
    private let scanCatalog: CatalogLoader
    private let launchArguments: [String]

    init(
        readLibraryRoot: @escaping () -> URL? = {
            UserDefaults.standard.url(forKey: "TranscriptViewer.libraryRoot")
        },
        saveLibraryRoot: @escaping (URL) -> Void = {
            UserDefaults.standard.set($0, forKey: "TranscriptViewer.libraryRoot")
        },
        defaultLibrary: URL? = nil,
        defaultAdditionalLibraries: [URL]? = nil,
        defaultManifest: URL? = nil,
        readManifest: @escaping ManifestLoader = DefaultLibraryManifest.load(at:completion:),
        presentWindow: @escaping (NSWindow) -> Void = { $0.makeKeyAndOrderFront(nil) },
        scanCatalog: @escaping CatalogLoader = TranscriptCatalog.scan(in:completion:),
        narrativeSummary: NarrativeSummaryModel = NarrativeSummaryModel(),
        videoBGM: VideoBGMModel? = nil,
        clips: ClipsModel = ClipsModel(api: nil),
        channels: ChannelsModel = ChannelsModel(api: nil, originals: nil),
        captions: CaptionsModel = CaptionsModel(),
        export: ExportModel = ExportModel(),
        launchArguments: [String] = [],
        positionDefaults: UserDefaults? = nil,
        workspace: NotificationCenter = NSWorkspace.shared.notificationCenter,
        application: NotificationCenter = .default,
        isMountPoint: @escaping (URL) -> Bool = PlaybackSession.isMountPoint
    ) {
        self.readLibraryRoot = readLibraryRoot
        self.saveLibraryRoot = saveLibraryRoot
        self.defaultLibrary = defaultLibrary ?? Self.defaultRoot
        self.defaultAdditionalLibraries = defaultAdditionalLibraries ?? []
        self.defaultManifest =
            defaultManifest
            ?? (defaultLibrary ?? Self.defaultRoot).appending(path: DefaultLibraryManifest.filename)
        self.readManifest = readManifest
        self.presentWindow = presentWindow
        self.scanCatalog = scanCatalog
        self.narrativeSummary = narrativeSummary
        // The app passes the saved library; a bare session reads no BGM settings.
        self.videoBGM =
            videoBGM
            ?? VideoBGMModel(
                library: BGMLibraryModel(root: nil, volume: 1, defaultID: nil), settings: [:])
        self.clips = clips
        self.channels = channels
        self.captions = captions
        self.export = export
        self.launchArguments = launchArguments
        self.positionDefaults = positionDefaults
        positions = positionDefaults.map(Self.savedPositions) ?? [:]
        originalShown = Set(positionDefaults?.stringArray(forKey: Self.originalsKey) ?? [])
        self.isMountPoint = isMountPoint
        self.videoBGM.follow(player)
        observe(workspace: workspace, application: application)
    }

    private func observe(workspace: NotificationCenter, application: NotificationCenter) {
        observers = [
            workspace.addObserver(
                forName: NSWorkspace.didUnmountNotification, object: nil, queue: .main
            ) { [weak self] note in
                let url = Self.volume(note)
                MainActor.assumeIsolated { self?.volumeUnmounted(url) }
            },
            workspace.addObserver(
                forName: NSWorkspace.didMountNotification, object: nil, queue: .main
            ) { [weak self] note in
                let url = Self.volume(note)
                MainActor.assumeIsolated { self?.volumeMounted(url) }
            },
            application.addObserver(
                forName: NSApplication.willTerminateNotification, object: nil, queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated { self?.recordPosition() }
            },
        ]
        pauseObservation = player.observe(\.timeControlStatus, options: [.new]) {
            [weak self] observed, _ in
            guard observed.timeControlStatus == .paused else { return }
            Task { @MainActor in self?.recordPosition() }
        }
    }

    nonisolated static func volume(_ note: Notification) -> URL? {
        note.userInfo?[NSWorkspace.volumeURLUserInfoKey] as? URL
    }

    static func savedPositions(_ defaults: UserDefaults) -> [String: Double] {
        defaults.dictionary(forKey: positionsKey) as? [String: Double] ?? [:]
    }

    /// A mount point reports itself as a volume; a plain folder at that path does not.
    nonisolated static func isMountPoint(_ url: URL) -> Bool {
        do {
            return try url.resourceValues(forKeys: [.isVolumeKey]).isVolume == true
        } catch {
            return false
        }
    }

    /// `/Volumes/<name>` when that external volume is not mounted. A missing folder on a
    /// mounted volume is not this case.
    nonisolated static func absentVolume(of url: URL, fileManager: FileManager = .default) -> URL? {
        let path = url.standardizedFileURL.path
        guard path.hasPrefix("/Volumes/") else { return nil }
        let name = path.dropFirst("/Volumes/".count).split(separator: "/").first
        guard let name, !name.isEmpty else { return nil }
        let volume = URL(fileURLWithPath: "/Volumes/\(name)", isDirectory: true)
        return fileManager.fileExists(atPath: volume.path) ? nil : volume
    }

    /// The opened movie's position, saved for the next time it opens. Skipped while its saved
    /// position is still being applied or once its item is gone, so 0 never overwrites it.
    func recordPosition(at seconds: Double? = nil) {
        guard let openedVideoID, pendingResume != openedVideoID,
            let asset = player.currentItem?.asset as? AVURLAsset, asset.url == openedVideoID
        else { return }
        let position = seconds ?? player.currentTime().seconds
        guard position.isFinite else { return }
        positions[PlaybackResume.key(for: openedVideoID)] = position
        lastSavedSeconds = position
        positionDefaults?.set(positions, forKey: Self.positionsKey)
    }

    /// Periodic saving: only once playback moved `positionSaveInterval` from the last save.
    func recordPositionIfDue(_ seconds: Double) {
        if abs(seconds - lastSavedSeconds) >= Self.positionSaveInterval {
            recordPosition(at: seconds)
        }
    }

    private static func prefix(_ volume: URL) -> String {
        let path = volume.standardizedFileURL.path
        return path.hasSuffix("/") ? path : "\(path)/"
    }

    func isUnavailable(_ video: VideoTranscript) -> Bool {
        missingVolumes.contains { video.movieURL.standardizedFileURL.path.hasPrefix($0) }
    }

    var volumeNotice: String? {
        missingVolumes.isEmpty
            ? nil
            : "SSD 未接続: \(missingVolumes.sorted().map { URL(fileURLWithPath: $0).lastPathComponent }.joined(separator: "、"))。接続し直すと自動で再読み込みします。"
    }

    /// A volume holding listed videos went away: keep the list and selection, save the open
    /// movie's position and release it; library refreshes wait until the volume returns.
    func volumeUnmounted(_ volume: URL?) {
        guard let volume else { return }
        let prefix = Self.prefix(volume)
        guard videos.contains(where: { $0.movieURL.standardizedFileURL.path.hasPrefix(prefix) })
        else { return }
        missingVolumes.insert(prefix)
        guard let openedVideoID, openedVideoID.standardizedFileURL.path.hasPrefix(prefix) else {
            return
        }
        recordPosition()
        stopObserving()
        loopsVideo = false
        player.pause()
        player.replaceCurrentItem(with: nil)
        captions.open(nil)
        self.openedVideoID = nil
    }

    /// The volume is back as a real mount: rescan, keep the selection and reopen it paused at
    /// its saved position.
    func volumeMounted(_ volume: URL?) {
        guard let volume, missingVolumes.contains(Self.prefix(volume)), isMountPoint(volume)
        else { return }
        missingVolumes.remove(Self.prefix(volume))
        refreshLibrary()
    }

    /// The listed entry; `selectedVideo` is what plays, its original while that is shown.
    var selectedEntry: VideoTranscript? {
        videos.first { $0.id == selectedVideoID }
    }

    var selectedVideo: VideoTranscript? {
        guard let entry = selectedEntry, showsOriginal, let original = entry.originalMovieURL
        else { return selectedEntry }
        // Playback only, like a listed original: the delivery's captions, clips and BGM follow
        // the edited clock, and no map to the source clock exists.
        return VideoTranscript(
            title: "\(entry.title) [元動画]", movieURL: original,
            transcriptURL: URL(fileURLWithPath: "/dev/null"), cues: [],
            broadcastStartJST: entry.broadcastStartJST, isOriginalOnly: true)
    }

    /// Plays the selected delivery's original instead of the delivery, remembered per delivery.
    /// With a `<stem>.source.json` map the other movie opens at the same moment; without one
    /// each movie resumes at its own saved position.
    var showsOriginal: Bool {
        get {
            selectedEntry.map { originalShown.contains(PlaybackResume.key(for: $0.movieURL)) }
                ?? false
        }
        set {
            guard let entry = selectedEntry, entry.originalMovieURL != nil,
                newValue != showsOriginal
            else { return }
            let key = PlaybackResume.key(for: entry.movieURL)
            if newValue { originalShown.insert(key) } else { originalShown.remove(key) }
            positionDefaults?.set(originalShown.sorted(), forKey: Self.originalsKey)
            let now = seekingTo ?? player.currentTime().seconds
            if openedVideoID != nil, now.isFinite, let map = SourceMap.load(beside: entry.movieURL),
                map.movie == entry.originalMovieURL
            {
                mappedStart =
                    newValue
                    ? map.sourceSeconds(atDelivery: now) : map.deliverySeconds(atSource: now)
            }
            openSelection()
        }
    }

    private var loadedDuration: Double?

    var duration: Double {
        if let item = player.currentItem {
            let seconds = item.duration.seconds
            if seconds.isFinite, seconds > 0 {
                return seconds
            }
        }
        // Read here so a view showing the length redraws once it is known: the item's own
        // duration is not observable, and nothing else redraws a paused movie.
        return loadedDuration ?? CueTimeline.duration(of: utterances)
    }

    var sliderUpperBound: Double {
        max(duration, 0.001)
    }

    func loadDefaultLibrary() {
        // A `--self-check-…` run supplies its own movies and its own BGM; the saved library
        // would replace the list the check is measuring.
        guard !launchArguments.contains(where: { $0.hasPrefix("--self-check") }) else { return }
        do {
            let launchRoot = try LaunchLibrary.resolve(arguments: launchArguments)
            // A directory Open Document event can arrive before this view's task.
            guard libraryRoot == nil else { return }
            if let launchRoot {
                load(root: launchRoot)
            } else {
                load(
                    root: readLibraryRoot() ?? defaultLibrary,
                    additional: defaultAdditionalLibraries, includeConfiguredLibraries: true)
            }
        } catch {
            errorText = error.localizedDescription
            showsError = true
        }
    }

    /// Open an explicitly supplied library without changing the saved preference.
    func openLibrary(url: URL) {
        do {
            load(root: try LaunchLibrary.resolve(url: url))
        } catch {
            errorText = error.localizedDescription
            showsError = true
        }
    }

    static var defaultRoot: URL {
        if let edits = TranscriptCatalog.checkoutLibrary(near: Bundle.main.bundleURL) {
            return edits
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appending(path: "Movies", directoryHint: .isDirectory)
            .appending(path: "Apple-Pro-Apps-Verification", directoryHint: .isDirectory)
    }

    func chooseFolder(panel: NSOpenPanel = NSOpenPanel()) {
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        panel.message = "動画とCSV/SRT字幕があるフォルダを選んでください"
        guard panel.runModal() == .OK, let url = panel.url else {
            return
        }
        load(root: url)
        saveLibraryRoot(url)
    }

    func load(root: URL, additional: [URL] = []) {
        load(root: root, additional: additional, includeConfiguredLibraries: false)
    }

    private func load(root: URL, additional: [URL], includeConfiguredLibraries: Bool) {
        libraryRoot = root
        usesDefaultLibraries = includeConfiguredLibraries
        additionalRoots = additional.filter { $0.standardizedFileURL != root.standardizedFileURL }
        rescan(root: root, keepSelection: false)
    }

    /// Adds deliveries that appeared after the last scan. Keeps playing the
    /// current video when it is still present.
    func refreshLibrary() {
        // A missing volume's libraries would drop their videos and the selection.
        guard let libraryRoot, scanningRoot != libraryRoot, missingVolumes.isEmpty else {
            return
        }
        rescan(root: libraryRoot, keepSelection: true)
    }

    /// Each window's lifecycle cancels its observer. The shared session coalesces
    /// concurrent ticks while a scan is running, so closing one window cannot stop others.
    func observeDefaultLibraryUpdates(
        waitForUpdate: () async throws -> Void = {
            try await Task.sleep(for: catalogRefreshInterval)
        }
    ) async {
        guard usesDefaultLibraries else { return }
        do {
            while usesDefaultLibraries {
                try await waitForUpdate()
                try Task.checkCancellation()
                guard usesDefaultLibraries else { return }
                refreshLibrary()
            }
        } catch is CancellationError {
            return
        } catch {
            errorText = error.localizedDescription
            showsError = true
        }
    }

    private func rescan(root: URL, keepSelection: Bool) {
        scanGeneration += 1
        let generation = scanGeneration
        scanningRoot = root
        if usesDefaultLibraries {
            readManifest(defaultManifest) { [weak self] result in
                guard let self, self.scanGeneration == generation, self.libraryRoot == root else {
                    return
                }
                var initial = CatalogScan()
                let configured: [URL]
                switch result {
                case .success(let libraries): configured = libraries
                case .failure(let error):
                    configured = []
                    initial.unreadableTranscriptLabels.append(
                        "\(DefaultLibraryManifest.filename) (\(error.localizedDescription))")
                }
                self.scanLibraries(
                    root: root, additions: self.additionalRoots + configured, initial: initial,
                    generation: generation, keepSelection: keepSelection)
            }
        } else {
            scanLibraries(
                root: root, additions: additionalRoots, initial: CatalogScan(),
                generation: generation, keepSelection: keepSelection)
        }
    }

    private func scanLibraries(
        root: URL, additions: [URL], initial: CatalogScan, generation: Int, keepSelection: Bool
    ) {
        var roots = [root]
        for addition in additions
        where !roots.contains(where: {
            $0.standardizedFileURL.path == addition.standardizedFileURL.path
        }) {
            roots.append(addition)
        }
        // A cold start never listed these videos, so an unmount notice would not fire.
        // Remember the absent volume so plugging it back in rescans.
        for root in roots {
            guard let volume = Self.absentVolume(of: root), !isMountPoint(volume) else { continue }
            missingVolumes.insert(Self.prefix(volume))
        }
        scanAll(roots: roots, merged: initial) { [weak self] result in
            guard let self, self.scanGeneration == generation, self.libraryRoot == root else {
                return
            }
            self.scanningRoot = nil
            switch result {
            case .success(let scan):
                self.apply(scan: scan, keepSelection: keepSelection)
            case .failure(let error):
                self.errorText =
                    (error as? LocalizedError)?.errorDescription
                    ?? "読み込みに失敗しました"
                self.showsError = true
            }
        }
    }

    /// Scans the libraries one after another and folds them into one catalog.
    /// An explicit primary library must scan. Ordinary startup can retain valid
    /// additions when its saved primary is missing; failed roots are reported as issues.
    private func scanAll(
        roots: [URL], merged: CatalogScan,
        completion: @escaping @MainActor @Sendable (Result<CatalogScan, Error>) -> Void
    ) {
        guard let next = roots.first else {
            completion(.success(merged))
            return
        }
        let isPrimary = next == libraryRoot
        scanCatalog(next) { [weak self] result in
            guard let self else { return }
            var combined = merged
            switch result {
            case .success(let scan):
                combined.merge(scan)
            case .failure(let error):
                if isPrimary && (!usesDefaultLibraries || roots.count == 1) {
                    completion(.failure(error))
                    return
                }
                combined.unreadableTranscriptLabels.append(
                    "\(next.lastPathComponent) (\(error.localizedDescription))")
            }
            self.scanAll(roots: Array(roots.dropFirst()), merged: combined, completion: completion)
        }
    }

    /// The checkout's downloaded originals, beside the library's deliveries: a video the intake
    /// just fetched is in the list without waiting for its pipeline to publish anything.
    var downloadedOriginalsRoot: URL? {
        guard let libraryRoot, libraryRoot.lastPathComponent == "edits" else { return nil }
        let downloads = libraryRoot.deletingLastPathComponent().appending(path: "downloads")
        var isDirectory: ObjCBool = false
        guard
            FileManager.default.fileExists(
                atPath: downloads.path(percentEncoded: false), isDirectory: &isDirectory),
            isDirectory.boolValue
        else { return nil }
        return downloads
    }

    /// `videos` plus every downloaded original whose recording is not in the library yet.
    ///
    /// A delivery's name carries its recording too, so the two sides are matched on the file
    /// name rather than on `recordingID`, which only a `-review` delivery has.
    private func withDownloadedOriginals(_ videos: [VideoTranscript]) -> [VideoTranscript] {
        guard let downloads = downloadedOriginalsRoot else { return videos }
        let known = Set(
            videos.compactMap { TranscriptCatalog.originalReplayRecording($0.movieURL) })
        let added = TranscriptCatalog.downloadedOriginals(in: downloads).filter { entry in
            guard let recording = TranscriptCatalog.originalReplayRecording(entry.movieURL) else {
                return true
            }
            return !known.contains(recording)
        }
        return added.isEmpty ? videos : videos + added
    }

    private func apply(scan: CatalogScan, keepSelection: Bool) {
        scanIssues = scan.issues
        let previousID = selectedVideoID
        let previousVideo = selectedEntry
        let listed = withDownloadedOriginals(scan.videos)
        videos = listed
        catalogRevision += 1
        if keepSelection, let previousID, listed.contains(where: { $0.id == previousID }),
            let selected = selectedVideo
        {
            // A movie released while its volume was away opens again, and so does one a render
            // replaced under the same name.
            guard openedVideoID == selected.id,
                openedStamp == Self.stamp(of: selected.movieURL)
            else {
                openSelection()
                return
            }
            utterances = CueTimeline.utterances(from: selected.cues)
            updateCue(at: currentSeconds)
            return
        }
        if keepSelection, let previousVideo, let recordID = previousVideo.recordingID,
            let current = listed.first(where: {
                $0.recordingID == recordID
                    && $0.broadcastStartJST == previousVideo.broadcastStartJST
            })
        {
            // A new revision can have a different edit clock: select the same recording,
            // but open it paused at zero instead of inventing a cross-revision time mapping.
            selectedVideoID = current.id
            openSelection()
            return
        }
        // The last watched movie opens again on launch, once; a later refresh keeps whatever
        // is selected rather than pulling the user back to it.
        let restored =
            didRestoreLastVideo ? nil : Self.lastVideo(in: listed, defaults: positionDefaults)
        didRestoreLastVideo = true
        // Nothing watched before: open the newest broadcast, so a video that just landed (the
        // import, a new delivery) is what the list shows instead of an arbitrary first row.
        selectedVideoID = restored?.id ?? Self.newest(in: listed)?.id
        openSelection()
    }

    /// The entry with the latest validated broadcast date; its label sorts chronologically.
    nonisolated static func newest(in videos: [VideoTranscript]) -> VideoTranscript? {
        videos.max { ($0.broadcastStartJST ?? "") < ($1.broadcastStartJST ?? "") }
    }

    /// The entry the last session was watching, by its standardized movie path, else by its
    /// recording and broadcast date (a delivery replaced under a new revision keeps the day).
    nonisolated static func lastVideo(
        in videos: [VideoTranscript], defaults: UserDefaults?
    ) -> VideoTranscript? {
        guard let key = defaults?.string(forKey: lastVideoKey), !key.isEmpty else { return nil }
        if let exact = videos.first(where: { PlaybackResume.key(for: $0.movieURL) == key }) {
            return exact
        }
        guard
            let recording = key.split(separator: "/").last(where: {
                $0.hasPrefix("youtube-") || $0.hasPrefix("replay-")
            })
        else { return nil }
        let name = recording.split(separator: "_JST_").last.map(String.init) ?? ""
        let recordID = name.split(separator: "-").prefix(2).joined(separator: "-")
        let day = key.split(separator: "_JST_").first.map {
            $0.split(separator: "/").last.map(String.init) ?? ""
        }
        guard !recordID.isEmpty, let day, !day.isEmpty else { return nil }
        return videos.first {
            $0.recordingID == recordID && ($0.broadcastStartJST ?? "").hasPrefix(day)
        }
    }

    func handleVideoChange() {
        // All windows share this session. Repeated view notifications must not
        // replace an already opened item or reset a search/summary seek.
        if openedVideoID == selectedVideo?.id,
            openedStamp == selectedVideo.flatMap({ Self.stamp(of: $0.movieURL) })
        {
            return
        }
        openSelection()
    }

    /// What tells one rendering of a movie from another at the same path; nil when unreadable.
    /// The file's cached values are dropped first, or a replaced movie would read as unchanged.
    static func stamp(of movie: URL) -> String? {
        var url = movie
        url.removeAllCachedResourceValues()
        guard
            let values = try? url.resourceValues(forKeys: [
                .contentModificationDateKey, .fileSizeKey,
            ]),
            let modified = values.contentModificationDate, let size = values.fileSize
        else { return nil }
        return "\(modified.timeIntervalSince1970)-\(size)"
    }

    /// Opens `movie` in the viewer: the movie another group's link names, listed or not
    /// (user, 2026-11-19). Returns false only when the file cannot be played.
    @discardableResult
    func moveToMovie(_ movie: URL) -> Bool {
        if !FileManager.default.isReadableFile(atPath: movie.path(percentEncoded: false)) {
            return false
        }
        if let listed = videos.first(where: { $0.movieURL == movie }) {
            if selectedVideoID != listed.id { selectedVideoID = listed.id }
            openSelection()
            return true
        }
        // Not in the library (another delivery, offloaded or a movie opened from the list):
        // listed for this session so its group's ranges play, without inventing captions.
        videos.append(
            VideoTranscript(
                title: movie.deletingPathExtension().lastPathComponent, movieURL: movie,
                transcriptURL: movie, cues: []))
        selectedVideoID = movie
        openSelection()
        return true
    }

    /// Opens the selected movie, or `playing` while a join shows another movie's piece: the
    /// sidebar selection and the clip group panel stay on the selected movie, and only the player
    /// shows the piece's own footage (user, 2026-11-21).
    func openSelection(startingAt seconds: Double? = nil, playing: VideoTranscript? = nil) {
        // Choosing another movie in the sidebar leaves a join that was playing.
        if !joinSwitching { endJoin() }
        recordPosition()
        stopObserving()
        loopsVideo = false
        let target = playing ?? selectedVideo
        openedVideoID = target?.id
        openedStamp = target.flatMap { Self.stamp(of: $0.movieURL) }
        utterances = CueTimeline.utterances(from: target?.cues ?? [])
        selectedUtteranceID = nil
        currentSeconds = seconds ?? 0
        // The order keeps the selected movie's BGM for every piece, other movies' footage
        // included (user, 2026-11-21): only the picture changes with the piece.
        let bgm = playing == nil ? target : selectedVideo
        if bgm?.movieURL != bgmMovie { videoBGM.open(bgm) }
        bgmMovie = bgm?.movieURL
        // The timeline shows the video's volume levels without waiting for a BGM choice.
        videoBGM.loadVideoLevels()
        // A join piece leaves the clip group panel on the selected movie's groups.
        if playing == nil {
            // An unedited original has no clips, so no lookup or Mac recompute can start for it.
            clips.open(selectedVideo?.isOriginalOnly == true ? nil : selectedVideo?.movieURL)
        }
        guard let video = target, !isUnavailable(video) else {
            // Not opened: the returning volume reopens it.
            openedVideoID = nil
            openedStamp = nil
            player.replaceCurrentItem(with: nil)
            captions.open(nil)
            return
        }
        captions.open(video.isOriginalOnly ? nil : video.movieURL)
        // The export panel keeps the selected movie's groups while a join plays other footage.
        if playing == nil { export.open(video.movieURL) }
        // An explicit start (search hit, join piece) wins over the saved position. Both are
        // applied once the item is ready: a seek issued before that is dropped.
        loadedDuration = nil
        let mapped = seconds ?? mappedStart
        mappedStart = nil
        pendingResume =
            mapped != nil || positions[PlaybackResume.key(for: video.movieURL)] != nil
            ? video.id : nil
        let asset = AVURLAsset(url: video.movieURL)
        let item = AVPlayerItem(asset: asset)
        item.preferredForwardBufferDuration = 2
        item.audioTimePitchAlgorithm = .timeDomain
        player.appliesMediaSelectionCriteriaAutomatically = false
        legibleSelection?.cancel()
        legibleSelection = Task { [weak self] in
            // An unreadable movie (for example one still being written) must be
            // reported as a movie problem; its transcript stays listed regardless.
            let playable: Bool
            do {
                try Task.checkCancellation()
                playable = try await asset.load(.isPlayable)
                try Task.checkCancellation()
            } catch is CancellationError {
                return
            } catch {
                guard !Task.isCancelled else { return }
                self?.errorText = "動画を開けません（書き出し中または破損）: \(error.localizedDescription)"
                self?.showsError = true
                return
            }
            guard playable else {
                self?.errorText = "この動画は再生できない形式です: \(video.movieURL.lastPathComponent)"
                self?.showsError = true
                return
            }
            await self?.resume(asset, movie: video.id, mapped: mapped)
            // An item applies its default (forced) subtitle option when it becomes ready, so the
            // deselect has to follow that; done before it, the track comes back on (2026-11-19).
            while item.status == .unknown {
                guard (try? await Task.sleep(for: .milliseconds(10))) != nil else { return }
            }
            do {
                if let group = try await asset.loadMediaSelectionGroup(for: .legible) {
                    item.select(nil, in: group)
                }
            } catch is CancellationError {
                return
            } catch {
                guard !Task.isCancelled else { return }
                self?.errorText = "字幕トラックを無効化できません: \(error.localizedDescription)"
                self?.showsError = true
            }
        }
        player.automaticallyWaitsToMinimizeStalling = true
        player.replaceCurrentItem(with: item)
        let interval = CMTime(value: 1, timescale: 10)
        timeObserver = player.addPeriodicTimeObserver(forInterval: interval, queue: .main) {
            [weak self] time in
            Task { @MainActor in
                self?.updateCue(at: time.seconds)
                self?.recordPositionIfDue(time.seconds)
            }
        }
        clockObserver = player.addPeriodicTimeObserver(
            forInterval: Self.clockInterval, queue: .main
        ) {
            [weak self] time in
            Task { @MainActor in self?.displaySeconds = time.seconds }
        }
        if seconds == nil {
            player.pause()
            player.seek(to: .zero, toleranceBefore: .zero, toleranceAfter: .zero)
            updateCue(at: 0)
        }
    }

    /// Opens the movie paused at its mapped or saved position once its duration is known, unless
    /// the user sought or switched meanwhile.
    private func resume(_ asset: AVURLAsset, movie: URL, mapped: Double? = nil) async {
        let duration: Double
        do {
            duration = try await asset.load(.duration).seconds
        } catch {
            if pendingResume == movie { pendingResume = nil }
            return
        }
        guard !Task.isCancelled else { return }
        if openedVideoID == movie { loadedDuration = duration }
        guard pendingResume == movie else { return }
        pendingResume = nil
        let start =
            mapped.map { min($0, duration) }
            ?? PlaybackResume.start(
                saved: positions[PlaybackResume.key(for: movie)], duration: duration)
        guard start > 0 else {
            playPendingJoin()
            return
        }
        // A join piece settles its cursor on the seek's own report: announcing the target here
        // would let the item's reports from before the seek read as a seek away and end the order.
        if joinCursor == nil {
            updateCue(at: start)
        } else {
            currentSeconds = start
            displaySeconds = start
            videoBGM.update(at: start)
        }
        // A seek on an item that is still unknown is dropped, so wait for it to be ready.
        for _ in 0..<600 where player.currentItem?.status == .unknown {
            guard (try? await Task.sleep(for: .milliseconds(10))) != nil else { return }
        }
        _ = await player.seek(
            to: CMTime(seconds: start, preferredTimescale: 600), toleranceBefore: .zero,
            toleranceAfter: .zero)
        playPendingJoin()
    }

    /// Starts a join piece that switched movies once its seek has landed (see `pendingJoinPlay`).
    private func playPendingJoin() {
        guard pendingJoinPlay, joinPlaying != nil else { return }
        pendingJoinPlay = false
        player.play()
    }

    func seek(toUtterance identifier: Int) {
        guard let utterance = utterances.first(where: { $0.id == identifier }) else {
            return
        }
        seek(to: utterance.startSeconds)
    }

    /// Moves by `offset` seconds within the movie, keeping play or pause as it is.
    func skip(by offset: Double) {
        let now = seekingTo ?? player.currentTime().seconds
        let target = min(max(0, (now.isFinite ? now : currentSeconds) + offset), sliderUpperBound)
        pendingResume = nil
        exactSeek(to: target)
        updateCue(at: target)
        recordPosition(at: target)
    }

    /// Seeks to `seconds` exactly, remembering the target until the player gets there.
    private func exactSeek(to seconds: Double) {
        seekingTo = seconds
        player.seek(
            to: CMTime(seconds: seconds, preferredTimescale: 600), toleranceBefore: .zero,
            toleranceAfter: .zero
        ) { [weak self] _ in
            Task { @MainActor in
                if self?.seekingTo == seconds { self?.seekingTo = nil }
            }
        }
    }

    func seek(to seconds: Double) {
        // A plain seek leaves the joined order, as it leaves a clip.
        endJoin()
        seekCore(to: seconds)
    }

    private func seekCore(to seconds: Double) {
        let clamped = min(max(0, seconds), sliderUpperBound)
        // A seek the user asked for is not a stale report.
        staleAfterJump = 0
        jumpFrom = nil
        pendingResume = nil
        exactSeek(to: clamped)
        player.play()
        // A plain seek is not a clip sequence: the BGM follows the movie's time again.
        videoBGM.endSequence()
        updateCue(at: clamped)
        recordPosition(at: clamped)
    }

    func play(_ hit: SearchHit) {
        showsSearch = false
        if selectedVideoID != hit.videoID {
            selectedVideoID = hit.videoID
            openSelection(startingAt: hit.cue.startSeconds)
            return
        }
        seek(to: hit.cue.startSeconds)
    }

    /// Plays `clip` from range `index`; its later ranges follow on their own, over and over
    /// when `loop` is set.
    /// Clips loop by default: a clip is short, and watched again and again.
    func play(
        _ clip: ClipPoint, range index: Int = 0, repeatMode: ClipCursor.Repeat = .group
    ) {
        guard let start = clips.start(clip, range: index, repeatMode: repeatMode) else { return }
        seek(to: start)
        // One cut section keeps the BGM running where the movie's time put it; only 順に再生
        // starts the BGM over (user, 2026-11-20).
    }

    /// Plays `pieces` in order, switching the opened movie at each boundary: the export's own
    /// order. `restartBGM` starts the BGM from its beginning once, at the order's start; the
    /// whole order then plays over that one track, which only the panel's 順に再生 asks for.
    func playJoin(_ pieces: [ExportJoin.Piece], restartBGM: Bool = false) {
        joinRestartsBGM = restartBGM
        joinBGMStarted = false
        joinPieces = pieces.filter { !$0.ranges.isEmpty }
        joinIndex = 0
        joinCursor = nil
        guard !joinPieces.isEmpty else {
            endJoin()
            return
        }
        startJoinPiece()
    }

    private func endJoin() {
        joinCursor = nil
        joinPieces = []
        joinIndex = 0
        joinPlaying = nil
        joinRestartsBGM = false
        joinBGMStarted = false
        pendingJoinPlay = false
        videoBGM.endSequence()
        // The panels stay on the selected movie: a join that ended on another movie's footage
        // puts its captions back (the clip group panel never left them).
        if let selected = selectedVideo, openedVideoID != selected.id {
            captions.open(selected.isOriginalOnly ? nil : selected.movieURL)
        }
    }

    private func startJoinPiece() {
        guard joinPieces.indices.contains(joinIndex) else {
            player.pause()
            endJoin()
            return
        }
        let piece = joinPieces[joinIndex]
        let ranges = piece.ranges.map { ClipRange(start: $0.start, end: $0.end) }
        guard let first = ranges.first else {
            joinIndex += 1
            startJoinPiece()
            return
        }
        let clip = ClipPoint(
            id: "join", kind: "join", duration: piece.seconds, ranges: ranges, title: "連結",
            summary: "")
        joinPlaying = (piece.movie, ranges, joinIndex)
        if let video = videos.first(where: { $0.movieURL == piece.movie }),
            openedVideoID != video.id
        {
            joinSwitching = true
            // The sidebar selection and the clip group panel stay on the selected movie: only
            // the player shows this piece's own footage (user, 2026-11-21).
            if ProcessInfo.processInfo.environment["TV_JOIN_SELECT"] != nil {
                selectedVideoID = video.id
            }
            // Opens the other movie and seeks to the piece's first range.
            if ProcessInfo.processInfo.environment["TV_JOIN_BREAK"] == nil {
                openSelection(startingAt: first.start, playing: video)
            }
            joinSwitching = false
            joinCursor = ClipCursor(clip: clip)
            pendingJoinPlay = true
            player.play()
            startBGMFor()
            return
        }
        // Not listed (offloaded or gone): the rest of the order still plays.
        guard (openedVideoID ?? selectedVideo?.movieURL) == piece.movie else {
            joinIndex += 1
            startJoinPiece()
            return
        }
        clips.stop()
        seekCore(to: first.start)
        joinCursor = ClipCursor(clip: clip)
        player.play()
        startBGMFor()
    }

    /// Every piece of a join carries the delivery's BGM on, another movie's clip group
    /// included: only 順に再生 starts that track from its beginning (user, 2026-11-21).
    private func startBGMFor() {
        // TV_JOIN_BGM=1 brings back the per-piece restart, which the self-check must report as a
        // jump back to 0 s (user, 2026-11-21).
        let control = ProcessInfo.processInfo.environment["TV_JOIN_BGM"] == "1"
        let restart = joinRestartsBGM && (!joinBGMStarted || control)
        joinBGMStarted = joinBGMStarted || restart
        videoBGM.beginSequence(restart: restart)
    }

    private func advanceJoin(at seconds: Double) {
        guard var cursor = joinCursor else { return }
        switch cursor.step(at: seconds) {
        case .jump(let start):
            joinCursor = cursor
            jump(to: start)
        case .finish:
            joinCursor = nil
            joinIndex += 1
            startJoinPiece()
        case .keep:
            joinCursor = cursor
        case .leave:
            endJoin()
        }
    }

    private func jump(to start: Double) {
        // The player keeps reporting the time from before this seek for a tick or two; the
        // clip sequence would read that as a seek away and end (2026-11-20).
        jumpFrom = currentSeconds
        staleAfterJump = 2
        player.seek(
            to: CMTime(seconds: start, preferredTimescale: 600), toleranceBefore: .zero,
            toleranceAfter: .zero)
    }

    func updateCue(at seconds: Double) {
        if staleAfterJump > 0 {
            if let from = jumpFrom, abs(seconds - from) <= 1 {
                staleAfterJump -= 1
                return
            }
            staleAfterJump = 0
            jumpFrom = nil
        }
        currentSeconds = seconds
        displaySeconds = seconds
        videoBGM.update(at: seconds)
        if joinCursor != nil {
            advanceJoin(at: seconds)
        } else {
            switch clips.step(at: seconds) {
            case .jump(let start):
                jump(to: start)
            case .finish:
                player.pause()
                videoBGM.endSequence()
            case .keep, .leave: break
            }
        }
        if let index = CueTimeline.index(at: seconds, in: utterances) {
            selectedUtteranceID = utterances[index].id
        } else {
            selectedUtteranceID = nil
        }
    }

    func showUtteranceWindow() {
        if let utterancePanel, utterancePanel.isVisible {
            presentWindow(utterancePanel)
            return
        }
        let hosting = NSHostingController(rootView: UtteranceWindow(session: self))
        let window = NSWindow(contentViewController: hosting)
        window.title = "Transcripts"
        window.styleMask = [.titled, .closable, .miniaturizable, .resizable]
        window.setContentSize(NSSize(width: 560, height: 720))
        window.minSize = NSSize(width: 400, height: 300)
        window.isReleasedWhenClosed = false
        presentWindow(window)
        utterancePanel = window
    }

    func showSummaryWindow() {
        if let summaryPanel, summaryPanel.isVisible {
            presentWindow(summaryPanel)
            return
        }
        let hosting = NSHostingController(rootView: SummaryWindow(session: self))
        let window = NSWindow(contentViewController: hosting)
        window.title = "Summary"
        window.styleMask = [.titled, .closable, .miniaturizable, .resizable]
        window.setContentSize(NSSize(width: 640, height: 760))
        window.minSize = NSSize(width: 420, height: 320)
        window.isReleasedWhenClosed = false
        if let summaryClosing {
            NotificationCenter.default.removeObserver(summaryClosing)
        }
        summaryClosing = NotificationCenter.default.addObserver(
            forName: NSWindow.willCloseNotification, object: window, queue: .main
        ) { [weak self] _ in
            Task { @MainActor in self?.summaryWindowIsOpen = false }
        }
        summaryPanel = window
        summaryWindowIsOpen = true
        presentWindow(window)
    }

    /// Watches the opened movie's end while looping: it starts again from its first frame at
    /// the chosen speed. (`AVPlayerLooper` needs a queue player, which drops an unplayable
    /// movie's item and with it the media problem the session reports.)
    private func applyLoop() {
        if let loopObserver {
            NotificationCenter.default.removeObserver(loopObserver)
        }
        loopObserver = nil
        player.actionAtItemEnd = loopsVideo ? .none : .pause
        guard loopsVideo, let item = player.currentItem else { return }
        loopObserver = NotificationCenter.default.addObserver(
            forName: AVPlayerItem.didPlayToEndTimeNotification, object: item, queue: .main
        ) { [weak self] _ in
            Task { @MainActor in self?.restartLoop() }
        }
    }

    func restartLoop() {
        player.seek(to: .zero, toleranceBefore: .zero, toleranceAfter: .zero)
        player.rate = playbackSpeed.rawValue
        // Sequential playback starts the BGM over with the picture, so a loop is heard the way
        // the first pass was (user, 2026-11-19).
        videoBGM.restartForLoop()
        updateCue(at: 0)
    }

    func stopObserving() {
        legibleSelection?.cancel()
        for observer in [timeObserver, clockObserver].compactMap(\.self) {
            player.removeTimeObserver(observer)
        }
        timeObserver = nil
        clockObserver = nil
    }

}
