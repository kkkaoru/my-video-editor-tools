import AVFoundation
import CryptoKit
import Foundation

extension Double {
    /// A bed gain measured against its setting. `VideoBGMSetting.volume` is a `Float`, so a 0.3
    /// setting arrives here as 0.30000001192092896 and an exact comparison with the literal never
    /// holds: compare within Float precision instead (Viewer bed checks, 2026-12-04).
    public func matchesBedGain(_ setting: Float) -> Bool {
        abs(self - Double(setting)) < 1e-6
    }
}

/// The BGM saved for one video and how loud it plays under that video.
public struct VideoBGMSetting: Codable, Equatable, Sendable {
    public enum Selection: Codable, Hashable, Sendable {
        /// The BGM tab's default track, whichever it is when the video plays.
        case libraryDefault
        case off
        case track(String)
    }

    public enum Mode: String, Codable, CaseIterable, Sendable {
        case automatic
        case manual
    }

    public var selection = Selection.libraryDefault
    public var mode = Mode.automatic
    /// Manual mode: the BGM player's volume, 0...1.
    public var volume: Float = 0.3
    /// Automatic mode: the BGM's base level relative to the video's audio around the playhead.
    /// -18 dB keeps the BGM audible in pauses while the compressor ducks it under active speech.
    public var offsetDB = -18.0
    /// Sidechain compressor ducking BGM under active speech (default on).
    public var compressorEnabled = true
    /// Play the recording's own separated music bed (the movie's `.bgm.m4a`) instead of a library
    /// track: the delivered audio is the voice alone, so this is the source's music (default on).
    public var separatedBed = true
    /// Start the track where it is first heard instead of on its volume-free opening (default
    /// off, so a saved delivery keeps the timing it was made with).
    public var skipLeadIn = false
    /// Where the track starts, in seconds; 0 takes where its opening stops being silent.
    public var startSeconds = 0.0

    public init() {}

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        selection =
            try container.decodeIfPresent(Selection.self, forKey: .selection) ?? .libraryDefault
        mode = try container.decodeIfPresent(Mode.self, forKey: .mode) ?? .automatic
        volume = try container.decodeIfPresent(Float.self, forKey: .volume) ?? 0.3
        offsetDB = try container.decodeIfPresent(Double.self, forKey: .offsetDB) ?? -18.0
        compressorEnabled =
            try container.decodeIfPresent(Bool.self, forKey: .compressorEnabled) ?? true
        separatedBed = try container.decodeIfPresent(Bool.self, forKey: .separatedBed) ?? true
        skipLeadIn = try container.decodeIfPresent(Bool.self, forKey: .skipLeadIn) ?? false
        startSeconds = try container.decodeIfPresent(Double.self, forKey: .startSeconds) ?? 0
    }

    /// Where this setting starts the track: nothing unless `skipLeadIn`, the user's seconds when
    /// given, otherwise where `detected` says the opening stops being silent.
    public func startOffset(detected: Double?) -> Double {
        guard skipLeadIn else { return 0 }
        if startSeconds > 0 { return startSeconds }
        return max(0, detected ?? 0)
    }

    public func trackID(default defaultID: String?) -> String? {
        switch selection {
        case .libraryDefault: defaultID
        case .off: nil
        case .track(let id): id
        }
    }

    /// One saved setting per recording, so an offloaded or revised movie keeps it.
    public static func key(for video: VideoTranscript) -> String {
        video.recordingID ?? video.movieURL.lastPathComponent
    }

    /// The same key for a movie no catalog entry was opened for (a joined group's other movie).
    public static func key(forMovie movie: URL) -> String {
        RecordingIdentity(movie: movie)?.recordingID ?? movie.lastPathComponent
    }
}

/// Levels (dBFS) for following a video's loudness with the BGM. The viewer never decodes audio:
/// a video's per-second levels come from `python -m replay.excitement` (`levels` or `catalog`)
/// and a BGM's mean level from its `track.json`.
public enum BGMLevel {
    /// Quieter seconds are pauses; they never pull the BGM down (`excitement.AUDIBLE_DB`).
    static let silenceDB = -50.0
    static let keySampleBytes: UInt64 = 1 << 20
    static let levelsLimit = 16 << 20
    /// Assumed while a level is missing: talk with peaks near full scale, and a loud mastered
    /// BGM, so an unmeasured video errs on the quiet side.
    public static let typicalVideoDB = -20.0
    public static let typicalBGMDB = -10.0

    /// Each second's level averaged in power over ±`radius` seconds, held through pauses;
    /// empty when nothing is audible.
    public static func smoothed(_ levels: [Double], radius: Int = 5) -> [Double] {
        let power = levels.map { $0 > silenceDB ? pow(10, $0 / 10) : nil }
        let averaged = power.indices.map { index in
            mean(power[max(0, index - radius)...min(power.count - 1, index + radius)])
        }
        guard var held = averaged.compactMap({ $0 }).first else { return [] }
        return averaged.map { value in
            held = value ?? held
            return held
        }
    }

    private static func mean(_ power: ArraySlice<Double?>) -> Double? {
        let audible = power.compactMap { $0 }
        return audible.isEmpty ? nil : 10 * log10(audible.reduce(0, +) / Double(audible.count))
    }

    /// The player volume that puts a BGM of level `bgm` at `offsetDB` from `video`.
    public static func gain(video: Double, bgm: Double, offsetDB: Double) -> Float {
        Float(min(max(pow(10, (video + offsetDB - bgm) / 20), 0), 1))
    }

    /// `replay.excitement.movie_key`: the size, then the first and last MiB, so a moved or
    /// offloaded copy keeps its levels.
    public static func movieKey(_ movie: URL) throws -> String {
        let handle = try FileHandle(forReadingFrom: movie)
        defer { try? handle.close() }
        let size = try handle.seekToEnd()
        var hasher = SHA256()
        hasher.update(data: Data(String(size).utf8))
        for offset in [0, size > keySampleBytes ? size - keySampleBytes : 0] {
            try handle.seek(toOffset: offset)
            hasher.update(data: try handle.read(upToCount: Int(keySampleBytes)) ?? Data())
        }
        return String(hasher.finalize().map { String(format: "%02x", $0) }.joined().prefix(32))
    }

    /// The movie's precomputed per-second levels in `cache`; nil when none are stored.
    public static func cachedLevels(for movie: URL, in cache: URL) -> [Double]? {
        guard let key = try? movieKey(movie) else { return nil }
        let url = cache.appending(path: "levels-\(key).json")
        guard
            let values = try? url.resourceValues(forKeys: [
                .isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey,
            ]),
            values.isRegularFile == true, values.isSymbolicLink != true,
            let size = values.fileSize, size <= levelsLimit,
            let data = try? Data(contentsOf: url),
            let levels = try? JSONDecoder().decode([Double].self, from: data)
        else { return nil }
        return levels
    }

    /// Per-column peak and RMS envelope of an audio window, in normalized linear amplitude (0...1 for RMS, -1...1 for min/max).
    public struct WaveformBin: Equatable, Sendable {
        public let min: Float
        public let max: Float
        public let rms: Float

        public init(min: Float, max: Float, rms: Float) {
            self.min = min
            self.max = max
            self.rms = rms
        }
    }

    /// Measures per-bin RMS levels (dBFS) directly from `movie`'s audio track using `AVAssetReader`.
    /// Returns nil when the movie has no readable audio track or zero duration.
    /// The stored levels' resolution: 20 bins a second up to 40,000 bins, twice the old ceiling,
    /// so a two-hour delivery keeps 0.18 s steps (user, 2026-11-20).
    public static func measureLevels(
        of movie: URL, binsPerSecond: Int = 20, maxBins: Int = 40_000
    ) async -> [Double]? {
        let asset = AVURLAsset(url: movie)
        guard let duration = try? await asset.load(.duration).seconds,
            duration.isFinite, duration > 0
        else { return nil }
        let bins = min(maxBins, max(1, Int((duration * Double(binsPerSecond)).rounded(.up))))
        guard let samples = await measureWaveform(of: movie, start: 0, end: duration, columns: bins)
        else { return nil }
        return samples.map { bin in
            let rms = Double(bin.rms)
            guard rms > 0 else { return -120.0 }
            return 20 * log10(max(rms, 1e-6))
        }
    }

    /// Measures high-resolution peak (`min`/`max`) and `rms` waveform bins for `[start, end]` of
    /// `movie`'s audio track using `AVAssetReader`. Cancels promptly when the task is cancelled.
    public static func measureWaveform(
        of movie: URL, start: Double, end: Double?, columns: Int
    ) async -> [WaveformBin]? {
        guard columns > 0 else { return nil }
        let asset = AVURLAsset(url: movie)
        guard let track = try? await asset.loadTracks(withMediaType: .audio).first,
            let duration = try? await asset.load(.duration).seconds,
            duration.isFinite, duration > 0
        else { return nil }
        let rangeStart = min(max(0, start), duration)
        let rangeEnd = min(max(rangeStart, end ?? duration), duration)
        let span = rangeEnd - rangeStart
        guard span > 0 else { return nil }
        let sampleRate = span <= 60 ? 16_000 : 8_000
        let outputSettings: [String: Any] = [
            AVFormatIDKey: kAudioFormatLinearPCM,
            AVSampleRateKey: sampleRate,
            AVNumberOfChannelsKey: 1,
            AVLinearPCMBitDepthKey: 32,
            AVLinearPCMIsFloatKey: true,
            AVLinearPCMIsBigEndianKey: false,
            AVLinearPCMIsNonInterleaved: false,
        ]

        var mins = [Float](repeating: 0, count: columns)
        var maxs = [Float](repeating: 0, count: columns)
        var hasSample = [Bool](repeating: false, count: columns)
        var sumSquares = [Double](repeating: 0, count: columns)
        var counts = [Int](repeating: 0, count: columns)
        var anyRead = false
        var lastCovered = rangeStart
        let invSampleRate = 1.0 / Double(sampleRate)

        // A read that stops early (a failed reader, or a chunk whose bytes could not be copied)
        // used to leave the rest of the span silent, and both callers kept that as the answer, so
        // the waveform of a long delivery vanished from the middle (2026-11-19). Report nothing
        // rather than a waveform that stops partway; the callers then fall back.
        guard let reader = try? AVAssetReader(asset: asset) else { return nil }
        reader.timeRange = CMTimeRange(
            start: CMTime(seconds: rangeStart, preferredTimescale: 600),
            duration: CMTime(seconds: span, preferredTimescale: 600))
        let output = AVAssetReaderTrackOutput(track: track, outputSettings: outputSettings)
        guard reader.canAdd(output) else { return nil }
        reader.add(output)
        guard reader.startReading() else { return nil }

        while let sample = output.copyNextSampleBuffer() {
            if Task.isCancelled {
                reader.cancelReading()
                return nil
            }
            let pts = CMSampleBufferGetPresentationTimeStamp(sample).seconds
            let baseTime = pts.isFinite ? pts : rangeStart
            guard let block = CMSampleBufferGetDataBuffer(sample) else { continue }
            let length = CMBlockBufferGetDataLength(block)
            let count = length / MemoryLayout<Float>.size
            guard count > 0 else { continue }
            var chunk = [Float](repeating: 0, count: count)
            let status = chunk.withUnsafeMutableBytes {
                CMBlockBufferCopyDataBytes(
                    block, atOffset: 0, dataLength: length, destination: $0.baseAddress!)
            }
            guard status == kCMBlockBufferNoErr else { continue }
            anyRead = true
            lastCovered = max(lastCovered, baseTime + Double(count) * invSampleRate)
            for idx in 0..<count {
                let sampleTime = baseTime + Double(idx) * invSampleRate
                let fraction = (sampleTime - rangeStart) / span
                guard fraction >= 0, fraction <= 1 else { continue }
                let bin = min(columns - 1, max(0, Int(fraction * Double(columns))))
                let v = chunk[idx]
                if !hasSample[bin] {
                    mins[bin] = v
                    maxs[bin] = v
                    hasSample[bin] = true
                } else {
                    if v < mins[bin] { mins[bin] = v }
                    if v > maxs[bin] { maxs[bin] = v }
                }
                let dv = Double(v)
                sumSquares[bin] += dv * dv
                counts[bin] += 1
            }
        }
        // A reader that stops at the end of a truncated file reports `.completed` with the rest
        // of the span unread, so completion also needs the span covered to its end.
        guard anyRead, reader.status == .completed, lastCovered >= rangeEnd - 1 else { return nil }
        return (0..<columns).map { bin in
            let cnt = counts[bin]
            guard cnt > 0 else { return WaveformBin(min: 0, max: 0, rms: 0) }
            let rms = Float(sqrt(sumSquares[bin] / Double(cnt)))
            return WaveformBin(min: mins[bin], max: maxs[bin], rms: rms)
        }
    }
}
