import AVFoundation
import AppKit
import CaptionRender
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
    /// The listed movies' frames at a search hit's moment, for the search results.
    let thumbnails = VideoThumbnails()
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
    /// The open movie's cues as the Viewer lists them and the export merges from: its own
    /// transcript with the caption plan's titles and saved edits merged in. Listing the bare
    /// transcript is what showed Group 2's corrected captions nowhere (user, 2026-11-24).
    private(set) var listedCues: [TranscriptCue] = []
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
    /// The tab a movie opens on: 切り抜き, the one the window is used for (user, 2026-12-02).
    var detailTab = DetailTab.export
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
    /// The sidebar's own order, so a movie that ends starts the next one in it: a delivery split
    /// into chunks plays through as one stream (user, 2026-12-05).
    var listedOrder: [URL] = []
    /// The movie the previous one's end asked to start, played once its item is ready.
    private var pendingAutoPlay: URL?
    private var advanceObserver: NSObjectProtocol?
    /// The joined order the export panel's 順に再生 plays: this movie's ranges and the movies
    /// its saved groups link to, in the order the join export writes (user, 2026-11-19).
    private(set) var joinPlaying: (movie: URL, ranges: [ClipRange], piece: Int)?
    private var joinCursor: ClipCursor?
    /// Which range of the joined piece is playing; the app's own self-check reads it.
    var joinRangeIndex: Int? { joinCursor?.index }
    private var joinPieces: [ExportJoin.Piece] = []
    /// The placed sounds and a group's own bed, played with the picture (user, 2026-11-29).
    private let sePlayback = SEPlayback()
    private var joinIndex = 0
    /// Whether the joined order starts each piece's BGM over, as only 順に再生 asks for.
    private var joinRestartsBGM = false
    private var joinBGMStarted = false
    /// A piece that switched movies plays once its item has taken the piece's seek: replacing the
    /// item pauses, so a `play()` issued before that leaves the piece stopped at its start.
    private var pendingJoinPlay = false
    /// Set while the join itself switches movies, so that switch does not end the join.
    private var joinSwitching = false
    /// The boundary in front of a join piece, shown while its own transition plays: a link's
    /// transition is part of the order it plays in, not only of the movie written from it
    /// (user, 2026-11-23).
    struct JoinFade: Equatable {
        let movie: URL
        /// The incoming piece's first range start.
        let start: Double
        let seconds: Double
        let throughBlack: Bool
        /// 0 at the transition's first frame, 1 at its last.
        let progress: Double
    }
    private(set) var joinFade: JoinFade?
    /// The incoming piece's own picture, muted and running under the outgoing one during a fade.
    let fadePlayer = AVPlayer()
    private var fadeKey: String?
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
                player.rate = transportRate
            }
        }
    }

    private var libraryRoot: URL?
    private var scanningRoot: URL?
    private var scanGeneration = 0
    private var openedVideoID: URL?
    /// The stack being built for the opened movie; a newer open cancels it.
    private var layerSwap: Task<Void, Never>?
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
    /// The folder the list came from: a sidebar with nothing in it has to name what it scanned
    /// instead of looking like a list that never loaded (user, 2026-11-23).
    var libraryPath: String { libraryRoot?.path(percentEncoded: false) ?? "未選択" }
    var isScanning: Bool { scanningRoot != nil }
    /// Whether the movie is running: kept by the player's own status, so the transport's
    /// play/pause button shows what is happening rather than what was last asked for.
    private(set) var isPlaying = false
    /// Reverse playback: the movie runs backwards at the chosen speed (user, 2026-12-05).
    private(set) var playsBackwards = false
    /// The rate the transport plays at: negative while it runs backwards.
    /// shortcut: AVPlayer only runs backwards for an item that supports it, and a delivery's
    /// separated layers may not; upgrade by falling back to stepped seeks if that shows up.
    var transportRate: Float { playsBackwards ? -playbackSpeed.rawValue : playbackSpeed.rawValue }
    /// A seek asked for while another is in flight, applied when that one lands, so repeated
    /// seeks stay consecutive instead of queueing behind each other (user, 2026-12-05).
    @ObservationIgnored private var queuedSeek: Double?
    @ObservationIgnored private var seekInFlight = false

    /// What the transport's play/pause button says, so the button and the check that reads it
    /// name the same thing (user, 2026-12-02).
    var transportTitle: String { isPlaying ? "一時停止" : "再生" }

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
            let playing = observed.timeControlStatus == .playing
            let paused = observed.timeControlStatus == .paused
            Task { @MainActor in
                // The transport's play/pause button reads this, so it follows a pause the
                // player made on its own as well as one this app asked for (user, 2026-12-02).
                self?.isPlaying = !paused
                if paused { self?.recordPosition() }
                if playing { self?.scheduleMovieSounds() }
            }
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
        // would replace the list the check is measuring. `--self-check-launch` and
        // `--self-check-responsive` measure that very list, so they are the checks that load it
        // (user, 2026-11-23, 2026-11-28).
        guard
            !launchArguments.contains(where: {
                $0.hasPrefix("--self-check")
                    && $0 != "--self-check-launch" && $0 != "--self-check-responsive"
            })
        else { return }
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
            utterances = CueTimeline.utterances(from: Self.listedCues(of: selected))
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

    /// `video`'s cues as the Viewer lists them: its own transcript with the movie's caption plan
    /// and saved edits merged in, so a corrected caption is listed corrected. The plan's titles
    /// win only where they differ from the transcript's own words (user, 2026-11-24).
    nonisolated static func listedCues(of video: VideoTranscript?) -> [TranscriptCue] {
        guard let video else { return [] }
        return listedCues(beside: video.movieURL, source: video.cues)
    }

    /// `source` (a movie's own transcript) with the caption plan beside `movie` and its saved
    /// edits merged in; `source` unchanged when the movie has no plan.
    nonisolated static func listedCues(beside movie: URL, source: [TranscriptCue])
        -> [TranscriptCue]
    {
        let planURL = DeliveryCaptions.planURL(for: movie)
        guard let data = try? Data(contentsOf: planURL),
            let plan = try? CaptionEdits.applying(beside: planURL, to: CaptionPlan.decode(data))
        else { return source }
        return LoopClipFiles.cues(from: plan, merging: source)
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

    /// Rebuilds the listed captions and their rows for the open movie once its plan or its saved
    /// edits changed: a caption edited in 字幕を編集 must be listed as it is drawn (user,
    /// 2026-11-24: the list above the video kept the text from before the edit).
    func refreshListedCues() {
        listedCues = Self.listedCues(of: selectedVideo)
        utterances = CueTimeline.utterances(from: listedCues)
    }

    /// Opens the selected movie, or `playing` while a join shows another movie's piece: the
    /// sidebar selection and the clip group panel stay on the selected movie, and only the player
    /// shows the piece's own footage (user, 2026-11-21).
    func openSelection(startingAt seconds: Double? = nil, playing: VideoTranscript? = nil) {
        // Choosing another movie in the sidebar leaves a join that was playing; the selection is
        // reopening that movie itself, so the join must not reopen it a second time.
        if !joinSwitching { endJoin(restoreSelected: false) }
        recordPosition()
        stopObserving()
        loopsVideo = false
        let target = playing ?? selectedVideo
        openedVideoID = target?.id
        openedStamp = target.flatMap { Self.stamp(of: $0.movieURL) }
        listedCues = Self.listedCues(of: target)
        utterances = CueTimeline.utterances(from: listedCues)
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
        applyAdvance()
        // A separated delivery plays its layers stacked once they are composed; until then the
        // flat copy plays, and it is the same picture.
        stackLayers(of: video.movieURL, identity: video.id)
        let interval = CMTime(value: 1, timescale: 10)
        timeObserver = player.addPeriodicTimeObserver(forInterval: interval, queue: .main) {
            [weak self] time in
            // Already on the main queue: running the tick here keeps its state changes in the same
            // runloop turn as the render they cause, instead of a Task hop per tick that SwiftUI
            // cannot coalesce (user, 2026-12-02).
            MainActor.assumeIsolated {
                self?.updateCue(at: time.seconds)
                self?.recordPositionIfDue(time.seconds)
            }
        }
        clockObserver = player.addPeriodicTimeObserver(
            forInterval: Self.clockInterval, queue: .main
        ) {
            [weak self] time in
            MainActor.assumeIsolated { self?.displaySeconds = time.seconds }
        }
        if seconds == nil {
            player.pause()
            player.seek(to: .zero, toleranceBefore: .zero, toleranceAfter: .zero)
            updateCue(at: 0)
        }
    }

    /// Replace the playing copy with its separated layers, at the same position, once composed.
    private func stackLayers(of movie: URL, identity: URL) {
        layerSwap?.cancel()
        guard (try? LayerManifest.load(beside: movie)) != nil else { return }
        layerSwap = Task { @MainActor [weak self] in
            guard let stacked = try? await LayeredMovie.playerItem(for: movie) else { return }
            guard !Task.isCancelled, let self, self.openedVideoID == identity else { return }
            let now = self.player.currentTime()
            let playing = self.player.timeControlStatus == .playing
            await stacked.seek(to: now, toleranceBefore: .zero, toleranceAfter: .zero)
            self.player.replaceCurrentItem(with: stacked)
            if playing { self.player.play() }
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
            playPendingAutoPlay(movie)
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
        playPendingAutoPlay(movie)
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

    /// Plays from where it is, or pauses: what the transport's button and Space do
    /// (user, 2026-12-02). Resuming keeps the chosen speed.
    func togglePlayback() {
        if isPlaying {
            player.pause()
        } else {
            player.play()
            player.rate = transportRate
        }
    }

    /// Runs the movie backwards, or forwards again (user, 2026-12-05).
    func toggleReversePlayback() {
        playsBackwards.toggle()
        if isPlaying { player.rate = transportRate }
    }

    /// Whether `event` is a Space that should play or pause: a bare space with no text field
    /// holding the keyboard, so typing a space into one stays a space (user, 2026-12-02).
    @MainActor static func spacePlaysOrPauses(_ event: NSEvent) -> Bool {
        guard event.type == .keyDown,
            event.charactersIgnoringModifiers == " ",
            event.modifierFlags.intersection(.deviceIndependentFlagsMask).isEmpty,
            !(event.window?.firstResponder is NSTextView),
            !(event.window?.firstResponder is NSTextField)
        else { return false }
        return true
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
        guard !seekInFlight else {
            queuedSeek = seconds
            return
        }
        issueSeek(to: seconds)
    }

    /// Seeks, then applies the position asked for while it was in flight, so consecutive seeks
    /// (a dragged slider) issue one at a time and the last one wins (user, 2026-12-05).
    private func issueSeek(to seconds: Double) {
        seekInFlight = true
        player.seek(
            to: CMTime(seconds: seconds, preferredTimescale: 600), toleranceBefore: .zero,
            toleranceAfter: .zero
        ) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                self.seekInFlight = false
                if self.seekingTo == seconds { self.seekingTo = nil }
                if let next = self.queuedSeek {
                    self.queuedSeek = nil
                    self.seekingTo = next
                    self.issueSeek(to: next)
                }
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
        player.rate = transportRate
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
        scheduleSounds()
        guard !joinPieces.isEmpty else {
            endJoin()
            return
        }
        startJoinPiece()
    }

    /// The sounds the order carries, scheduled on the audio clock so a section's placement is
    /// heard where it was saved, and the first piece's own bed with it (user, 2026-11-29).
    private func scheduleSounds() {
        sePlayback.stop()
        guard !joinPieces.isEmpty else { return }
        let placements = SEExport.playbackPlacements(
            pieces: joinPieces, root: SELibrary.root(near: Bundle.main.bundleURL))
        sePlayback.start(placements, bed: groupBed(for: joinPieces[0]))
    }

    /// The selected group's waveform placements, heard while the movie itself plays, from the
    /// playhead forward. A join already scheduled its own clock (user, 2026-11-30).
    private func scheduleMovieSounds() {
        guard joinPieces.isEmpty else { return }
        let placements = SEExport.moviePlacements(
            export.groupSounds, from: currentSeconds,
            root: SELibrary.root(near: Bundle.main.bundleURL))
        guard !placements.isEmpty else { return }
        sePlayback.start(placements)
    }

    /// A piece's own bed: its group's track at its level, nil when the group keeps the video's
    /// bed or plays without one.
    private func groupBed(for piece: ExportJoin.Piece?) -> (URL, Double)? {
        GroupBed.track(piece, library: videoBGM.library.tracks)
    }

    private func endJoin(restoreSelected: Bool = true) {
        sePlayback.stop()
        joinCursor = nil
        joinPieces = []
        joinIndex = 0
        joinPlaying = nil
        joinRestartsBGM = false
        joinBGMStarted = false
        pendingJoinPlay = false
        clearFade()
        videoBGM.endSequence()
        // The panels stay on the selected movie, and so must the player: left on the last piece's
        // movie, the next playback clips that other movie to this delivery's ranges, so it never
        // plays in full (user, 2026-11-24).
        if restoreSelected, let selected = selectedVideo, openedVideoID != selected.id {
            openSelection(startingAt: nil)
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
        // The transition ended with the piece before this one: the piece now plays on its own.
        clearFade()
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
        // A group with its own bed plays that instead of the video's, and a group marked off
        // plays none at all (user, 2026-11-29).
        let piece = joinPieces.indices.contains(joinIndex) ? joinPieces[joinIndex] : nil
        if let piece, !piece.bgm.isDefault {
            videoBGM.endSequence()
            sePlayback.startBed(groupBed(for: piece))
            return
        }
        sePlayback.stopBed()
        // TV_JOIN_BGM=1 brings back the per-piece restart, which the self-check must report as a
        // jump back to 0 s (user, 2026-11-21).
        let control = ProcessInfo.processInfo.environment["TV_JOIN_BGM"] == "1"
        let restart = joinRestartsBGM && (!joinBGMStarted || control)
        joinBGMStarted = joinBGMStarted || restart
        videoBGM.beginSequence(restart: restart)
    }

    private func advanceJoin(at seconds: Double) {
        guard var cursor = joinCursor else { return }
        joinFade =
            ProcessInfo.processInfo.environment["TV_JOIN_FADE"] == "off"
            ? nil : Self.fade(seconds: seconds, pieces: joinPieces, index: joinIndex)
        previewFade()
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

    /// The boundary in front of piece `index + 1`, while `seconds` of piece `index` is inside the
    /// transition that piece asks for; `nil` for a cut, and outside the transition's frames.
    /// The written movie's crossfade is the same length, from the same two pieces
    /// (user, 2026-11-23).
    nonisolated static func fade(
        seconds: Double, pieces: [ExportJoin.Piece], index: Int
    ) -> JoinFade? {
        let next = index + 1
        guard pieces.indices.contains(index), pieces.indices.contains(next),
            let name = ExportJoin.crossfade(pieces[next].transition ?? .cut),
            let first = pieces[next].ranges.first
        else { return nil }
        let fade = ExportJoin.fade(next, pieces: pieces, durations: pieces.map(\.seconds))
        guard fade > 0, let last = pieces[index].ranges.last else { return nil }
        let progress = (fade - (last.end - seconds)) / fade
        guard progress > 0, progress < 1 else { return nil }
        return JoinFade(
            movie: pieces[next].movie, start: first.start, seconds: fade,
            throughBlack: name == "fadeblack", progress: progress)
    }

    /// Starts the incoming piece's picture when a fade appears, and leaves it where it is while
    /// that fade runs: seeking it every tick would restart its first frame each time.
    private func previewFade() {
        guard let fade = joinFade else {
            clearFade()
            return
        }
        let key = "\(fade.movie.path(percentEncoded: false))#\(fade.start)"
        guard fadeKey != key else { return }
        fadeKey = key
        fadePlayer.isMuted = true
        fadePlayer.replaceCurrentItem(with: AVPlayerItem(url: fade.movie))
        fadePlayer.seek(
            to: CMTime(seconds: fade.start, preferredTimescale: 600), toleranceBefore: .zero,
            toleranceAfter: .zero)
        fadePlayer.play()
    }

    private func clearFade() {
        guard joinFade != nil || fadeKey != nil else { return }
        joinFade = nil
        fadeKey = nil
        fadePlayer.pause()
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

    /// The open group's BGM rule under the playhead, so the viewer's playback pauses, resumes
    /// and fades where the export does (user, 2026-11-26).
    private func bgmFactor(at seconds: Double) -> Double {
        if joinPlaying != nil {
            // shortcut: a joined piece plays the default fade; its own group's fade is not carried
            return ExportGroup.bgmFactor(
                ranges: joinPieces.indices.contains(joinIndex) ? joinPieces[joinIndex].ranges : [],
                groupFade: ExportGroup.defaultBGMFade, at: seconds)
        }
        guard export.groups.indices.contains(export.selectedGroupIndex) else { return 1 }
        return export.groups[export.selectedGroupIndex].bgmFactor(at: seconds)
    }

    /// Whether the speaker's audio is off under the playhead: the section's own rule, read the
    /// same way the bed's is, so a muted section plays with its bed and effects alone
    /// (user, 2026-12-03).
    private func speakerMuted(at seconds: Double) -> Bool {
        if joinPlaying != nil {
            return ExportGroup.speakerMuted(
                ranges: joinPieces.indices.contains(joinIndex) ? joinPieces[joinIndex].ranges : [],
                at: seconds)
        }
        guard export.groups.indices.contains(export.selectedGroupIndex) else { return false }
        return export.groups[export.selectedGroupIndex].speakerMuted(at: seconds)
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
        videoBGM.segmentGain = bgmFactor(at: seconds)
        videoBGM.update(at: seconds)
        let speakerOff = speakerMuted(at: seconds)
        if player.isMuted != speakerOff { player.isMuted = speakerOff }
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
        // A cue that has not changed must not be reassigned: the whole transcript list re-reads
        // the selection, and doing that 10 times a second is what made playback crawl (user,
        // 2026-12-02).
        let cue = CueTimeline.index(at: seconds, in: utterances).map { utterances[$0].id }
        if cue != selectedUtteranceID { selectedUtteranceID = cue }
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

    /// The open video's BGM and sound effects, in front of the video window. The details panel has
    /// no room for that surface, so the sidebar's own button opens it (user, 2026-12-01).
    func showAudioWindow() {
        let sounds =
            SELibrary.root(near: Bundle.main.bundleURL).map { SELibrary.load(in: $0).sounds } ?? []
        SoundEffectWindow.open(
            model: export, sounds: sounds, duration: sliderUpperBound,
            movie: selectedVideo?.movieURL, parent: NSApp.keyWindow ?? NSApp.mainWindow)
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

    /// Watches the opened movie's end and starts the next listed one, in the sidebar's order
    /// (user, 2026-12-05). A loop keeps replaying the one movie instead.
    private func applyAdvance() {
        if let advanceObserver {
            NotificationCenter.default.removeObserver(advanceObserver)
        }
        advanceObserver = nil
        guard let item = player.currentItem else { return }
        advanceObserver = NotificationCenter.default.addObserver(
            forName: AVPlayerItem.didPlayToEndTimeNotification, object: item, queue: .main
        ) { [weak self] _ in
            Task { @MainActor in self?.playNextListed() }
        }
    }

    /// Opens the movie after the one that just ended: the next chunk of its own stream first,
    /// then the next one the sidebar lists.
    func playNextListed() {
        guard !loopsVideo, joinPlaying == nil, let current = openedVideoID else { return }
        let next =
            nextChunk(after: current)
            ?? listedOrder.firstIndex(of: current).flatMap {
                $0 + 1 < listedOrder.count ? listedOrder[$0 + 1] : nil
            }
        guard let next, videos.contains(where: { $0.id == next }) else { return }
        pendingAutoPlay = next
        selectedVideoID = next
        openSelection(startingAt: 0)
    }

    /// The chunk after this one in its own stream, in capture order: the sidebar lists the newest
    /// first, so a live capture played from its oldest chunk would otherwise stop there
    /// (user, 2026-12-05).
    private func nextChunk(after id: URL) -> URL? {
        guard let current = videos.first(where: { $0.id == id }) else { return nil }
        let chunks = videos.filter { $0.sourceKey == current.sourceKey }.sorted {
            ($0.recordingID ?? $0.title) < ($1.recordingID ?? $1.title)
        }
        guard let index = chunks.firstIndex(where: { $0.id == id }), index + 1 < chunks.count
        else { return nil }
        return chunks[index + 1].id
    }

    /// Starts the movie an ended one handed over to, once its item can play.
    private func playPendingAutoPlay(_ movie: URL) {
        guard pendingAutoPlay == movie else { return }
        pendingAutoPlay = nil
        player.play()
        player.rate = playbackSpeed.rawValue
    }

    func stopObserving() {
        legibleSelection?.cancel()
        for observer in [timeObserver, clockObserver].compactMap(\.self) {
            player.removeTimeObserver(observer)
        }
        timeObserver = nil
        clockObserver = nil
        if let advanceObserver {
            NotificationCenter.default.removeObserver(advanceObserver)
        }
        advanceObserver = nil
    }

}
