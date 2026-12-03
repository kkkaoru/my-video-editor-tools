import AVFoundation
import CaptionRender
import Foundation
import Observation
import TranscriptCore

/// A BGM played under the selected video: chosen and leveled per video, started and paused
/// with the video, and looped so a short track covers a long stream.
@MainActor @Observable
final class VideoBGMModel {
    /// Reads a movie's precomputed per-second levels; nil when none are stored.
    typealias LoadLevels = @Sendable (URL) async -> [Double]?
    /// Reads high-resolution min/max/rms waveform bins for `[start, end]` of `movie`.
    typealias LoadWaveformWindow =
        @Sendable (URL, Double, Double, Int) async -> [BGMLevel.WaveformBin]?
    /// Where a track's volume-free opening ends, in seconds.
    typealias LoadLeadIn = @Sendable (URL) async -> Double?
    /// Where `python -m replay.excitement` caches them, in this dist app's checkout.
    nonisolated static let levelCache = BGMLibraryModel.checkout?.appending(
        path: "edits/excitement-cache", directoryHint: .isDirectory)
    nonisolated static let settingsKey = "TranscriptViewer.videoBGM"
    /// Seconds a timed BGM may drift from the video before it is moved back.
    static let timedTolerance = 0.08

    let library: BGMLibraryModel
    let player = AVPlayer()
    var query = ""
    /// The open video's setting; every change is saved for that video.
    var setting = VideoBGMSetting() {
        didSet {
            guard let key, setting != oldValue else { return }
            settings[key] = setting
            store(settings)
            refresh()
        }
    }
    /// Silences the BGM for every video without changing any video's setting, until resumed.
    var stopped = false {
        didSet { refresh() }
    }
    private(set) var key: String?
    private(set) var playingID: BGMTrack.ID?
    private(set) var videoPlaying = false
    private(set) var loopRestarts = 0
    private var settings: [String: VideoBGMSetting]
    private var movie: URL?
    /// Smoothed levels per second of each video read so far; empty when none are stored.
    private var videoMeasured: [URL: [Double]] = [:]
    /// High-resolution waveform levels (dBFS) of each video's own audio track.
    private var waveformMeasured: [URL: [Double]] = [:]
    /// Audio duration (seconds) of measured waveforms, for exact time-to-bin indexing.
    private var measuredDuration: [URL: Double] = [:]
    /// Videos whose `videoMeasured` came from `measureWaveform` rather than 1 Hz cached levels.
    private var videoMeasuredFromWaveform: Set<URL> = []
    /// Latest window-specific min/max/rms waveform bins for the open movie.
    private(set) var windowWaveform:
        (movie: URL, start: Double, end: Double, bins: [BGMLevel.WaveformBin])?
    private var loading: Set<URL> = []
    private var loadingWaveform: Set<URL> = []
    /// Measured quiet opening per track id, and the tracks being measured.
    private var leadInMeasured: [String: Double] = [:]
    private var loadingLeadIn: Set<String> = []
    /// The open video's full-length audio decode; at most one runs, so browsing many videos
    /// cannot stack readers and stall the player (2026-11-17 hang report).
    @ObservationIgnored private var waveformTask: Task<Void, Never>?
    @ObservationIgnored private var windowWaveformTask: Task<Void, Never>?
    private var seconds = 0.0
    @ObservationIgnored private var loopObserver: NSObjectProtocol?
    @ObservationIgnored private var statusObservation: NSKeyValueObservation?
    @ObservationIgnored var store: ([String: VideoBGMSetting]) -> Void = {
        UserDefaults.standard.set(try? JSONEncoder().encode($0), forKey: VideoBGMModel.settingsKey)
    }
    @ObservationIgnored var loadLevels: LoadLevels = {
        VideoBGMModel.storedLevels($0, cache: VideoBGMModel.levelCache)
    }
    @ObservationIgnored var loadWaveformLevels: LoadLevels = {
        await BGMLevel.measureLevels(of: $0)
    }
    @ObservationIgnored var loadWaveformWindow: LoadWaveformWindow = { movie, start, end, columns in
        await BGMLevel.measureWaveform(of: movie, start: start, end: end, columns: columns)
    }
    @ObservationIgnored var loadLeadIn: LoadLeadIn = { await BGMLeadIn.detect(in: $0) }
    @ObservationIgnored private weak var video: AVPlayer?

    init(library: BGMLibraryModel, settings: [String: VideoBGMSetting] = VideoBGMModel.saved()) {
        self.library = library
        self.settings = settings
        library.willPlay = { [weak self] in self?.player.pause() }
        library.defaultChanged = { [weak self] in self?.refresh() }
    }

    nonisolated static func storedLevels(_ movie: URL, cache: URL?) -> [Double]? {
        guard let cache else { return nil }
        return BGMLevel.cachedLevels(for: movie, in: cache)
    }

    nonisolated static func saved(_ defaults: UserDefaults = .standard) -> [String: VideoBGMSetting]
    {
        defaults.data(forKey: settingsKey).flatMap {
            try? JSONDecoder().decode([String: VideoBGMSetting].self, from: $0)
        } ?? [:]
    }

    var trackID: BGMTrack.ID? { setting.trackID(default: library.defaultID) }
    /// The recording's own separated music bed, when the movie has one and the setting keeps it.
    /// The recording's own bed stands in for the default track only: a chosen library track wins
    /// (user, 2026-11-21: another BGM could not be selected on a delivery with a bed beside it).
    var separatedBed: BGMTrack? {
        guard setting.separatedBed, setting.selection == .libraryDefault else { return nil }
        return movie.flatMap { BGMLibrary.separatedBed(beside: $0) }
    }
    var hasSeparatedBed: Bool { movie.flatMap { BGMLibrary.separatedBed(beside: $0) } != nil }
    /// Whether the row's controls do anything: an empty library still leaves the recording's own
    /// bed to choose, so only a movie without one has nothing to control.
    var controlsAvailable: Bool { !library.tracks.isEmpty || hasSeparatedBed }
    var track: BGMTrack? { separatedBed ?? library.tracks.first { $0.id == trackID } }
    /// The open track's measured quiet opening, in seconds, for the controls to show.
    var detectedLeadIn: Double? { track.flatMap { leadInMeasured[$0.id] } }
    var defaultTrack: BGMTrack? { library.tracks.first { $0.id == library.defaultID } }
    var results: [BGMTrack] { BGMLibrary.search(library.tracks, query: query) }
    var videoLevels: [Double]? { movie.flatMap { videoMeasured[$0] } }
    var waveformLevels: [Double]? {
        movie.flatMap {
            if let measured = waveformMeasured[$0], !measured.isEmpty { return measured }
            if let cached = videoMeasured[$0], !cached.isEmpty { return cached }
            return nil
        }
    }
    /// Reading the video's stored levels; typical levels apply meanwhile.
    var isLoading: Bool { movie.map(loading.contains) ?? false }
    /// No stored levels for this video: typical levels apply until they are computed.
    var lacksLevels: Bool { videoLevels?.isEmpty == true }

    /// Shows the video's saved BGM; it starts when the video plays.
    func open(_ video: VideoTranscript?) {
        if library.tracks.isEmpty { library.reload() }
        // An unedited original, or a clip whose audio holds its BGM, plays without one, and
        // nothing is saved for it.
        let plays = video.map { !$0.isOriginalOnly && !LoopClipFiles.holdsBGM($0.movieURL) }
        let key = video.flatMap { plays == true ? VideoBGMSetting.key(for: $0) : nil }
        self.key = nil
        var silent = VideoBGMSetting()
        silent.selection = .off
        setting =
            plays == false
            ? silent : key.flatMap { settings[$0] } ?? VideoBGMSetting()
        self.key = key
        if movie != video?.movieURL {
            windowWaveformTask?.cancel()
            windowWaveform = nil
            waveformTask?.cancel()
        }
        movie = video?.movieURL
        query = ""
        refresh()
    }

    func select(_ selection: VideoBGMSetting.Selection) { setting.selection = selection }

    /// Loads the open video's stored levels for the timeline, even when no BGM is chosen or
    /// automatic volume is off, and measures the detailed audio waveform from the movie itself.
    func loadVideoLevels() {
        guard let movie else { return }
        levels(movie)
        measureWaveform(movie)
    }

    /// Plays the chosen BGM while the chooser auditions it, even if the video is paused.
    func audition() {
        guard let track else {
            stop()
            return
        }
        if playingID != track.id { load(track) }
        library.pause()
        player.play()
    }

    /// Ends an audition and follows the video again: the BGM keeps playing only if the video
    /// does.
    func endAudition() { refresh() }

    /// The video started again from its first frame: the BGM starts over too, so a looped pass
    /// is heard like the first one (user, 2026-11-19).
    func restartForLoop() {
        guard let track, player.currentItem != nil else { return }
        seekToStart(track)
        seconds = 0
        player.volume = volume
        if videoPlaying, !stopped { player.play() }
    }

    /// A clip sequence plays its ranges back to back, out of the movie's own order, so the BGM
    /// stops following the movie's playhead: the whole order, another movie's clip group
    /// included, is heard over one continuous track (user, 2026-11-19, 2026-11-21).
    private(set) var sequence = false

    /// Starts following the order instead of the playhead. `restart` moves the track back to its
    /// beginning, as 順に再生 asks; a group played on its own carries the music on where it is.
    func beginSequence(restart: Bool = true) {
        sequence = true
        guard let track, player.currentItem != nil else { return }
        if restart {
            seekToStart(track)
            seconds = 0
        }
        player.volume = volume
        if videoPlaying, !stopped { player.play() }
    }

    func endSequence() {
        guard sequence else { return }
        sequence = false
        refresh()
    }

    /// Where the BGM itself is while it plays, for the app's own self-check: the order must
    /// carry one track on without a jump (user, 2026-11-21).
    var playingSeconds: Double? {
        guard player.currentItem != nil, player.timeControlStatus != .paused else { return nil }
        let seconds = player.currentTime().seconds
        return seconds.isFinite ? seconds : nil
    }

    /// The BGM plays exactly while the video plays (or buffers to play).
    func follow(_ video: AVPlayer) {
        self.video = video
        statusObservation = video.observe(\.timeControlStatus, options: [.initial, .new]) {
            [weak self] observed, _ in
            let playing = observed.timeControlStatus != .paused
            Task { @MainActor in self?.videoPlaybackChanged(playing) }
        }
    }

    func videoPlaybackChanged(_ playing: Bool) {
        videoPlaying = playing
        refresh()
    }

    /// Follows the video's level at its playhead in automatic mode, smoothing volume changes
    /// during continuous playback so the BGM never sounds choppy while still snapping on seeks.
    func update(at seconds: Double) {
        let continuous = videoPlaying && abs(seconds - self.seconds) <= 0.5
        self.seconds = seconds
        let target = volume
        if continuous {
            let delta = target - player.volume
            player.volume = abs(delta) < 0.002 ? target : player.volume + delta * 0.15
        } else {
            player.volume = target
        }
        if videoPlaying, !stopped, track?.timed == true, !sequence { keepTime(seconds) }
    }

    /// A timed BGM stays at the video's time: moved there after a seek or a drift, silent past
    /// its end.
    private func keepTime(_ seconds: Double) {
        let duration = player.currentItem?.duration.seconds ?? .nan
        guard !duration.isFinite || seconds < duration else {
            player.pause()
            return
        }
        if abs(player.currentTime().seconds - seconds) > Self.timedTolerance {
            player.seek(
                to: CMTime(seconds: seconds, preferredTimescale: 600), toleranceBefore: .zero,
                toleranceAfter: .zero)
        }
        if player.timeControlStatus == .paused { player.play() }
    }

    /// The bed's multiplier for the segment under the playhead, set from the open group's own
    /// settings: the viewer then pauses, resumes and fades where the export does (user, 2026-11-26).
    var segmentGain: Double = 1

    /// The BGM player's volume now, scaled with the video's own volume. Automatic mode uses
    /// stored levels and assumes typical ones where none are stored, never the manual volume.
    /// When `setting.compressorEnabled` is on and instantaneous speech levels are available,
    /// the compressor applies gentle reduction only where the voice-to-BGM margin is tight.
    var volume: Float {
        let videoVolume = video.map { $0.isMuted ? 0 : $0.volume } ?? 1
        let bgmTrackDB = track?.loudness ?? BGMLevel.typicalBGMDB
        let baseGain: Float
        if setting.mode == .automatic {
            var videoDB = BGMLevel.typicalVideoDB
            if let movie, let videoLevels, !videoLevels.isEmpty {
                let idx = binIndex(
                    at: seconds, count: videoLevels.count, for: movie,
                    isMeasured: videoMeasuredFromWaveform.contains(movie))
                videoDB = videoLevels[idx]
            }
            baseGain = BGMLevel.gain(video: videoDB, bgm: bgmTrackDB, offsetDB: setting.offsetDB)
        } else {
            baseGain = setting.volume
        }
        let duck: Float
        if setting.compressorEnabled, let movie, let instant = waveformMeasured[movie],
            !instant.isEmpty
        {
            let idx = binIndex(at: seconds, count: instant.count, for: movie, isMeasured: true)
            let effectiveBGMDB = bgmTrackDB + 20 * log10(max(Double(baseGain), 1e-6))
            duck = CaptionBGMCompressor.gainMultiplier(
                voiceDB: instant[idx], bgmDB: effectiveBGMDB)
        } else {
            duck = 1
        }
        return baseGain * duck * videoVolume * Float(segmentGain)
    }

    /// Maps `seconds` into a level array: 1 Hz cached excitement levels index by whole seconds,
    /// while directly measured waveforms span `duration`.
    nonisolated static func bin(at seconds: Double, count: Int, duration: Double?) -> Int {
        guard count > 1 else { return 0 }
        if let duration, duration > 0 {
            let raw = Int((seconds / duration) * Double(count))
            return min(max(raw, 0), count - 1)
        }
        return min(max(Int(seconds), 0), count - 1)
    }

    private func binIndex(at seconds: Double, count: Int, for movie: URL, isMeasured: Bool) -> Int {
        Self.bin(at: seconds, count: count, duration: isMeasured ? measuredDuration[movie] : nil)
    }

    /// The BGM at the level it plays at under `ranges`, to mix into an export: a constant gain,
    /// so the export's end and start match, with sidechain compression controlled by `compressorEnabled`.
    func exportMusic(over ranges: [ExportRange]) -> CaptionExportMusic? {
        guard let track, !(movie.map(LoopClipFiles.holdsBGM) ?? false) else { return nil }
        return Self.music(
            track: track, setting: setting, ranges: ranges,
            videoLevels: movie.flatMap { _ in videoLevels },
            measuredDuration: movie.flatMap {
                videoMeasuredFromWaveform.contains($0) ? measuredDuration[$0] : nil
            },
            start: startOffset(track))
    }

    /// `exportMusic(over:)` for a movie the panel never opened: its saved setting, the library's    /// track and its cached levels, so a joined group's other movie exports with its own BGM.
    /// The library root and settings are injectable for a process whose `Bundle.main` is not the
    /// app (a driver test reading the app's own saved state).
    nonisolated static func music(
        for movie: URL, ranges: [ExportRange],
        library: URL? = BGMLibrary.root(near: Bundle.main.bundleURL),
        settings: [String: VideoBGMSetting] = saved(),
        defaultID: String? = UserDefaults.standard.string(forKey: BGMLibraryModel.defaultKey)
    ) async -> CaptionExportMusic? {
        // A movie whose own audio carries music is exported with it: a library BGM on top is two
        // beds at once, the doubling the viewer plays without.
        guard !LoopClipFiles.holdsBGM(movie) else { return nil }
        let setting = settings[VideoBGMSetting.key(forMovie: movie)] ?? VideoBGMSetting()
        // The recording's own separated bed plays and exports from the one setting.
        if setting.separatedBed, setting.selection == .libraryDefault,
            let bed = BGMLibrary.separatedBed(beside: movie)
        {
            return Self.music(
                track: bed, setting: setting, ranges: ranges,
                videoLevels: storedLevels(movie, cache: levelCache), measuredDuration: nil,
                start: await startOffset(of: bed, setting: setting))
        }
        let tracks = library.map { BGMLibrary.load(in: $0).tracks } ?? []
        guard let id = setting.trackID(default: defaultID),
            let track = tracks.first(where: { $0.id == id })
        else { return nil }
        return Self.music(
            track: track, setting: setting, ranges: ranges,
            videoLevels: storedLevels(movie, cache: levelCache), measuredDuration: nil,
            start: await startOffset(of: track, setting: setting))
    }

    /// The gain a group's own bed plays at, the same in playback and in the export: a level the
    /// group names, else the movie's own automatic offset or manual volume (user, 2026-12-03).
    nonisolated static func bedGain(
        for movie: URL, ranges: [ExportRange], track: BGMTrack, volume: Double?
    ) -> Float {
        if let volume { return Float(volume) }
        return music(
            track: track,
            setting: saved()[VideoBGMSetting.key(forMovie: movie)] ?? VideoBGMSetting(),
            ranges: ranges, videoLevels: storedLevels(movie, cache: levelCache),
            measuredDuration: nil
        ).gain
    }

    /// The group's own track at the level playback plays it: the movie's saved setting and stored
    /// levels, so a group's bed is the same mix the viewer plays instead of a fixed gain that
    /// matched neither the automatic offset nor the ducking (user, 2026-12-03).
    nonisolated static func music(
        for movie: URL, ranges: [ExportRange], track: BGMTrack, volume: Double? = nil
    ) async -> CaptionExportMusic {
        let setting = saved()[VideoBGMSetting.key(forMovie: movie)] ?? VideoBGMSetting()
        var music = Self.music(
            track: track, setting: setting, ranges: ranges,
            videoLevels: storedLevels(movie, cache: levelCache), measuredDuration: nil,
            start: await startOffset(of: track, setting: setting))
        if let volume { music = music.withGain(Float(volume)) }
        return music
    }

    /// The offset a setting gives a track the app never opened: its own seconds, or its measured
    /// quiet opening (user, 2026-11-23).
    nonisolated static func startOffset(of track: BGMTrack, setting: VideoBGMSetting) async
        -> Double
    {
        guard setting.skipLeadIn, setting.startSeconds == 0, !track.timed else {
            return track.timed ? 0 : setting.startOffset(detected: nil)
        }
        return setting.startOffset(detected: await BGMLeadIn.detect(in: track.audioURL))
    }

    /// The gain a piece of `ranges` mixes at, given the levels known for its video.
    nonisolated static func music(
        track: BGMTrack, setting: VideoBGMSetting, ranges: [ExportRange], videoLevels: [Double]?,
        measuredDuration: Double?, start: Double = 0
    ) -> CaptionExportMusic {
        guard setting.mode == .automatic else {
            return CaptionExportMusic(
                file: track.audioURL, gain: setting.volume,
                compressorEnabled: setting.compressorEnabled, start: start)
        }
        var videoDB = BGMLevel.typicalVideoDB
        if let videoLevels, !videoLevels.isEmpty {
            let powers = ranges.flatMap { range in
                let lo = bin(at: range.start, count: videoLevels.count, duration: measuredDuration)
                let hi = max(
                    lo, bin(at: range.end, count: videoLevels.count, duration: measuredDuration))
                return (lo...hi).map { pow(10, videoLevels[$0] / 10) }
            }
            if !powers.isEmpty {
                videoDB = 10 * log10(powers.reduce(0, +) / Double(powers.count))
            }
        }
        return CaptionExportMusic(
            file: track.audioURL,
            gain: BGMLevel.gain(
                video: videoDB, bgm: track.loudness ?? BGMLevel.typicalBGMDB,
                offsetDB: setting.offsetDB),
            compressorEnabled: setting.compressorEnabled, start: start)
    }

    private func refresh() {
        guard let track else {
            stop()
            return
        }
        measureLeadIn(track)
        if setting.mode == .automatic, let movie { levels(movie) }
        player.volume = volume
        // Paused, not unloaded: resuming continues the track where it stopped.
        guard videoPlaying, !stopped else {
            player.pause()
            return
        }
        if playingID != track.id { load(track) }
        library.pause()
        guard track.timed, !sequence else {
            player.play()
            return
        }
        keepTime(video?.currentTime().seconds ?? seconds)
    }

    private func stop() {
        player.pause()
        player.replaceCurrentItem(with: nil)
        playingID = nil
    }

    private func load(_ track: BGMTrack) {
        let item = AVPlayerItem(url: track.audioURL)
        player.replaceCurrentItem(with: item)
        if let loopObserver { NotificationCenter.default.removeObserver(loopObserver) }
        loopObserver = NotificationCenter.default.addObserver(
            forName: AVPlayerItem.didPlayToEndTimeNotification, object: item, queue: .main
        ) { [weak self] _ in
            // A timed BGM plays once, at the video's time.
            MainActor.assumeIsolated { if !track.timed { self?.restart() } }
        }
        playingID = track.id
        measureLeadIn(track)
        seekToStart(track)
    }

    private func restart() {
        loopRestarts += 1
        if let track { seekToStart(track) } else { player.seek(to: .zero) }
        player.play()
    }

    /// Where the chosen track starts: nothing for a timed track, which is authored to the video's
    /// own clock, otherwise the setting's offset (user, 2026-11-23).
    func startOffset(_ track: BGMTrack) -> Double {
        track.timed ? 0 : setting.startOffset(detected: leadInMeasured[track.id])
    }

    /// Moves the player to where the track starts, so its volume-free opening is skipped.
    private func seekToStart(_ track: BGMTrack) {
        player.seek(
            to: CMTime(seconds: startOffset(track), preferredTimescale: 600),
            toleranceBefore: .zero, toleranceAfter: .zero)
    }

    /// Measures a track's quiet opening once per launch, when the setting skips it.
    private func measureLeadIn(_ track: BGMTrack) {
        guard setting.skipLeadIn, setting.startSeconds == 0,
            leadInMeasured[track.id] == nil, loadingLeadIn.insert(track.id).inserted
        else { return }
        let loadLeadIn = loadLeadIn
        let audio = track.audioURL
        Task {
            let measured = await loadLeadIn(audio)
            loadingLeadIn.remove(track.id)
            guard let measured else { return }
            leadInMeasured[track.id] = measured
            // A track still waiting on its opening starts where the measurement now says.
            let now = player.currentTime().seconds
            if playingID == track.id, player.currentItem != nil, now.isFinite, now < 0.05 {
                seekToStart(track)
            }
        }
    }

    /// Cancels any pending window fetch and measures high-resolution waveform bins for `[start, end]`.
    func requestWaveformWindow(start: Double, end: Double, columns: Int = 2_400) {
        guard let movie, end > start else { return }
        if let existing = windowWaveform, existing.movie == movie,
            abs(existing.start - start) < 0.005, abs(existing.end - end) < 0.005,
            existing.bins.count == columns
        {
            return
        }
        windowWaveformTask?.cancel()
        let loader = loadWaveformWindow
        windowWaveformTask = Task {
            try? await Task.sleep(for: .milliseconds(60))
            guard !Task.isCancelled else { return }
            let bins = await loader(movie, start, end, columns)
            guard !Task.isCancelled, self.movie == movie, let bins, !bins.isEmpty else { return }
            self.windowWaveform = (movie: movie, start: start, end: end, bins: bins)
        }
    }

    /// Reads a movie's stored levels once per launch, off the main thread.
    private func levels(_ movie: URL) {
        guard videoMeasured[movie] == nil, loading.insert(movie).inserted else { return }
        let loadLevels = loadLevels
        Task {
            let levels = await loadLevels(movie)
            loading.remove(movie)
            videoMeasuredFromWaveform.remove(movie)
            videoMeasured[movie] = BGMLevel.smoothed(levels ?? [])
            player.volume = volume
        }
    }

    /// Measures a movie's audio track directly into `waveformMeasured` once per launch.
    private func measureWaveform(_ movie: URL) {
        guard waveformMeasured[movie] == nil, loadingWaveform.insert(movie).inserted else { return }
        waveformTask?.cancel()
        let loadWaveformLevels = loadWaveformLevels
        waveformTask = Task {
            let measured = await loadWaveformLevels(movie)
            let assetDuration = try? await AVURLAsset(url: movie).load(.duration).seconds
            loadingWaveform.remove(movie)
            guard !Task.isCancelled else {
                // Cancelled for another video, which is measured instead; coming back to this
                // one measures it again.
                if movie == self.movie { measureWaveform(movie) }
                return
            }
            if let measured, !measured.isEmpty {
                if let assetDuration, assetDuration.isFinite, assetDuration > 0 {
                    measuredDuration[movie] = assetDuration
                }
                waveformMeasured[movie] = measured
                if videoMeasured[movie]?.isEmpty ?? true {
                    let binsPerSec =
                        (measuredDuration[movie] ?? 0) > 0
                        ? Double(measured.count) / measuredDuration[movie]! : 20.0
                    let radius = max(1, Int((5.0 * binsPerSec).rounded()))
                    videoMeasured[movie] = BGMLevel.smoothed(measured, radius: radius)
                    videoMeasuredFromWaveform.insert(movie)
                }
                player.volume = volume
            }
        }
    }
}
