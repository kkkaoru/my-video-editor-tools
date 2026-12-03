import AVFoundation
import Accelerate
import Foundation

/// A BGM to mix under an export at a constant gain, so that the export loops with it: the music
/// runs under the whole movie and its end wraps into its start.
public struct CaptionExportMusic: Equatable, Sendable {
  public let file: URL
  public let gain: Float
  /// Ducks the BGM whenever speech crosses the compressor threshold (default on).
  public let compressorEnabled: Bool
  /// The loop a join of exports shares, so its bed carries on across their pieces (nil: each
  /// export's own length chooses the loop).
  public let fit: CaptionExportMusicFit?
  /// Where in that loop this export starts, in seconds: a join's elapsed time, so the bed keeps
  /// its place across a piece switch instead of beginning the loop again.
  public let from: Double
  /// Where the track itself starts, in seconds: its volume-free opening is skipped, and the loop
  /// is chosen from there on (user, 2026-11-23).
  public let start: Double
  /// Repeats the loop under the movie (default on); off plays the track once and leaves the rest
  /// of the movie without it.
  public let loops: Bool
  /// Per output segment, in the export's own segment order: whether the bed sounds during that
  /// segment and how long it takes to come in and go out at that segment's edges. Empty leaves
  /// the bed at one gain throughout (user, 2026-11-26).
  public var segments: [CaptionExportMusicSegment]

  public init(
    file: URL, gain: Float, compressorEnabled: Bool = true, fit: CaptionExportMusicFit? = nil,
    from: Double = 0, start: Double = 0, loops: Bool = true,
    segments: [CaptionExportMusicSegment] = []
  ) {
    self.file = file
    self.gain = gain
    self.compressorEnabled = compressorEnabled
    self.fit = fit
    self.from = from
    self.start = start
    self.loops = loops
    self.segments = segments
  }

  /// The same music with the loop on or off (the export bar's switch).
  public func looping(_ loops: Bool) -> CaptionExportMusic {
    CaptionExportMusic(
      file: file, gain: gain, compressorEnabled: compressorEnabled, fit: fit, from: from,
      start: start, loops: loops, segments: segments)
  }

  /// The same music at another gain, so a cut group's own level is what it is written at
  /// (user, 2026-11-29).
  public func withGain(_ gain: Float) -> CaptionExportMusic {
    CaptionExportMusic(
      file: file, gain: gain, compressorEnabled: compressorEnabled, fit: fit, from: from,
      start: start, loops: loops, segments: segments)
  }

  /// The same music with its per-segment bed settings.
  public func segmenting(_ segments: [CaptionExportMusicSegment]) -> CaptionExportMusic {
    var music = self
    music.segments = segments
    return music
  }

  /// The same music with the loop `seconds` of it must wrap within: one fit for a whole join.
  public func fitted(seconds: Double) async throws -> CaptionExportMusic {
    guard fit == nil else { return self }
    return CaptionExportMusic(
      file: file, gain: gain, compressorEnabled: compressorEnabled,
      fit: try await MusicLoopFit.fit(self, seconds: seconds), from: from, start: start,
      loops: loops, segments: segments)
  }

  /// The same music starting `seconds` into its loop.
  public func starting(at seconds: Double) -> CaptionExportMusic {
    CaptionExportMusic(
      file: file, gain: gain, compressorEnabled: compressorEnabled, fit: fit, from: seconds,
      start: start, loops: loops, segments: segments)
  }
}

/// One output segment's bed: whether the BGM sounds during it, how loud it is, and the seconds it
/// takes to go out at the segment's end and come back in at the segment's start. Zero fade is a
/// hard edge (user, 2026-11-26).
public struct CaptionExportMusicSegment: Codable, Equatable, Sendable {
  public let muted: Bool
  /// The bed's level while it sounds, 0...1, so a segment can sit under the speech.
  public let level: Double
  public let fadeIn: Double
  public let fadeOut: Double

  public init(muted: Bool = false, level: Double = 1, fadeIn: Double = 0, fadeOut: Double = 0) {
    self.muted = muted
    self.level = min(max(level, 0), 1)
    self.fadeIn = max(0, fadeIn)
    self.fadeOut = max(0, fadeOut)
  }

  /// The bed's gain during this segment.
  public var gain: Float { muted ? 0 : Float(level) }
}

/// Margin-aware sidechain compressor that keeps the BGM rock-steady during normal speech and
/// pauses, and gently attenuates only where the voice-to-BGM volume difference becomes minimal.
/// Uses an RMS envelope, hold time, and slow musical release so BGM never pumps or sounds choppy.
public enum CaptionBGMCompressor {
  /// Minimum desired separation (dB) between active voice and BGM. No compression occurs above this.
  public static let minimumMarginDB = 18.0
  /// Soft knee width (dB) around `minimumMarginDB` for transparent onset.
  public static let kneeDB = 4.0
  /// Below this voice level (dBFS), the speaker is pausing/silent; BGM is never ducked.
  public static let voiceFloorDB = -42.0
  public static let ratio = 2.5
  public static let maxReductionDB = 9.0
  public static let rmsWindowSeconds = 0.15
  public static let attackSeconds = 0.12
  public static let holdSeconds = 0.30
  public static let releaseSeconds = 0.90
  /// The longest bed the compressor ducks: it holds the bed and the voice in memory, so a
  /// four-hour export would need several gigabytes. A longer bed plays at its constant gain.
  // shortcut: the ducking is not streamed yet; stream it when a whole delivery must duck.
  public static let longestDuckedSeconds = 1_800.0

  /// Attenuation in dB (>= 0) for active `voiceDB` vs effective `bgmDB` (after `music.gain`).
  /// Constant compression is avoided: returns 0 when voice is silent or already well above BGM.
  public static func gainReductionDB(voiceDB: Double, bgmDB: Double) -> Double {
    guard voiceDB.isFinite, bgmDB.isFinite, voiceDB > voiceFloorDB else { return 0 }
    let margin = voiceDB - bgmDB
    let deficit = minimumMarginDB - margin
    let halfKnee = kneeDB / 2
    guard deficit > -halfKnee else { return 0 }
    let slope = 1.0 - 1.0 / ratio
    let raw: Double
    if deficit < halfKnee {
      let x = deficit + halfKnee
      raw = slope * (x * x) / (2.0 * kneeDB)
    } else {
      raw = slope * deficit
    }
    return min(maxReductionDB, max(0, raw))
  }

  /// Linear multiplier (<= 1) to apply to the BGM for `voiceDB` vs `bgmDB`.
  public static func gainMultiplier(voiceDB: Double, bgmDB: Double) -> Float {
    Float(pow(10, -gainReductionDB(voiceDB: voiceDB, bgmDB: bgmDB) / 20))
  }

  /// Applies smooth, margin-aware sidechain gain reduction to interleaved `bgm` samples driven by
  /// `voice` (`bgm` should already be scaled by `music.gain`). Uses 150 ms RMS windows, hold,
  /// attack, and slow musical release so BGM never sounds choppy across syllables or brief gaps.
  public static func duck(
    bgm: inout [Float], voice: [Float], sampleRate: Double, channels: Int
  ) {
    guard sampleRate > 0, channels > 0 else { return }
    let frames = min(bgm.count, voice.count) / channels
    guard frames > 0 else { return }

    // 10 ms control blocks over a 150 ms sliding RMS window avoid syllable-by-syllable pumping.
    let blockSize = max(1, Int((0.01 * sampleRate).rounded()))
    let rmsWindowBlocks = max(1, Int((rmsWindowSeconds / 0.01).rounded()))
    let blockCount = (frames + blockSize - 1) / blockSize
    var voiceBlockPower = [Double](repeating: 0, count: blockCount)
    var bgmBlockPower = [Double](repeating: 0, count: blockCount)
    for block in 0..<blockCount {
      let start = block * blockSize
      let end = min(frames, start + blockSize)
      var vSum = 0.0
      var bSum = 0.0
      for frame in start..<end {
        let base = frame * channels
        for channel in 0..<channels {
          let v = Double(voice[base + channel])
          let b = Double(bgm[base + channel])
          vSum += v * v
          bSum += b * b
        }
      }
      let denom = Double((end - start) * channels)
      voiceBlockPower[block] = vSum / denom
      bgmBlockPower[block] = bSum / denom
    }

    let blockDuration = Double(blockSize) / sampleRate
    let attackCoeff = exp(-blockDuration / attackSeconds)
    let releaseCoeff = exp(-blockDuration / releaseSeconds)
    let holdBlocks = max(0, Int((holdSeconds / blockDuration).rounded()))

    var blockScales = [Float](repeating: 1.0, count: blockCount)
    var currentReductionDB = 0.0
    var holdRemaining = 0
    var voiceWindowSum = 0.0
    var bgmWindowSum = 0.0

    for block in 0..<blockCount {
      voiceWindowSum += voiceBlockPower[block]
      bgmWindowSum += bgmBlockPower[block]
      if block >= rmsWindowBlocks {
        voiceWindowSum -= voiceBlockPower[block - rmsWindowBlocks]
        bgmWindowSum -= bgmBlockPower[block - rmsWindowBlocks]
      }
      let windowLen = Double(min(block + 1, rmsWindowBlocks))
      let voiceRMS = sqrt(max(0, voiceWindowSum / windowLen))
      let bgmRMS = sqrt(max(0, bgmWindowSum / windowLen))
      let voiceDB = voiceRMS > 1e-6 ? 20 * log10(voiceRMS) : -120.0
      let bgmDB = bgmRMS > 1e-6 ? 20 * log10(bgmRMS) : -120.0
      let targetReduction = gainReductionDB(voiceDB: voiceDB, bgmDB: bgmDB)

      if targetReduction > currentReductionDB {
        currentReductionDB =
          attackCoeff * currentReductionDB + (1 - attackCoeff) * targetReduction
        holdRemaining = holdBlocks
      } else if holdRemaining > 0 {
        holdRemaining -= 1
      } else {
        currentReductionDB =
          releaseCoeff * currentReductionDB + (1 - releaseCoeff) * targetReduction
      }
      blockScales[block] = Float(pow(10, -currentReductionDB / 20))
    }

    // Interpolate gain smoothly sample-by-sample between control blocks so there are zero steps.
    for block in 0..<blockCount {
      let start = block * blockSize
      let end = min(frames, start + blockSize)
      let s0 = blockScales[block]
      let s1 = block + 1 < blockCount ? blockScales[block + 1] : s0
      let span = max(1, end - start)
      for offset in 0..<(end - start) {
        let t = Float(offset) / Float(span)
        let scale = s0 + (s1 - s0) * t
        let base = (start + offset) * channels
        for channel in 0..<channels {
          bgm[base + channel] *= scale
        }
      }
    }
  }

  /// Reads the composed `voiceTrack` from `composition` and ducks `bgmFile` in place.
  static func duck(
    bgmFile: URL, byVoiceTrack voiceTrack: AVMutableCompositionTrack,
    in composition: AVMutableComposition
  ) async throws {
    let reader = try AVAssetReader(asset: composition)
    let output = AVAssetReaderTrackOutput(
      track: voiceTrack, outputSettings: CaptionExport.pcmSettings)
    reader.add(output)
    guard reader.startReading() else {
      throw CaptionExport.failure("Cannot read the voice track for BGM compression", reader.error)
    }
    var voiceSamples: [Float] = []
    while let sample = output.copyNextSampleBuffer() {
      try Task.checkCancellation()
      voiceSamples += try MusicLoopFit.floats(of: sample)
    }
    try CaptionExport.readerFinished(reader)

    let audioFile = try AVAudioFile(forReading: bgmFile)
    let format = audioFile.processingFormat
    let frameCount = AVAudioFrameCount(audioFile.length)
    guard frameCount > 0,
      let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frameCount),
      let rows = buffer.floatChannelData
    else { return }
    try audioFile.read(into: buffer)
    let count = Int(buffer.frameLength)
    let channels = Int(format.channelCount)
    var interleaved = [Float](repeating: 0, count: count * channels)
    for frame in 0..<count {
      for channel in 0..<channels {
        interleaved[frame * channels + channel] = rows[channel][frame]
      }
    }
    duck(
      bgm: &interleaved, voice: voiceSamples, sampleRate: format.sampleRate, channels: channels)
    for frame in 0..<count {
      for channel in 0..<channels {
        rows[channel][frame] = interleaved[frame * channels + channel]
      }
    }
    let outFile = try AVAudioFile(
      forWriting: bgmFile,
      settings: [
        AVFormatIDKey: kAudioFormatLinearPCM,
        AVSampleRateKey: format.sampleRate,
        AVNumberOfChannelsKey: channels,
        AVLinearPCMBitDepthKey: 32,
        AVLinearPCMIsFloatKey: true,
      ])
    try outFile.write(from: buffer)
  }
}

/// The part of a BGM chosen to loop: `length` seconds of it from `start`, repeated under the movie.
/// `similarity` compares what follows it with its start (1: the same sound).
public struct CaptionExportMusicFit: Codable, Equatable, Sendable {
  public let start: Double
  public let length: Double
  public let similarity: Double
}

/// Finds where a BGM sounds alike a loop's length apart, and renders it there as a loop folded at
/// its seam: its first moments blend what follows the chosen part into the part's own start, so its
/// last sample runs on into its first, sample for sample, and the loop is repeated to fill a movie
/// of any length. Comparing log-band spectra rather than waveforms matches chords and onsets, which
/// is what a wrap is heard by; the phase of a mix never repeats.
enum MusicLoopFit {
  static let rate = 8_000
  static let frame = 1_024
  static let hop = 160
  static let bands = 32
  /// Seconds of the sound compared at the seam.
  static let compared = 4.0
  /// Output seconds the loop's end blends into its start over: long enough for no step, short
  /// enough that two musical moments are never heard at once. Two seconds of them is a dissonance.
  static let seam = 0.05
  /// Similarity a loop may give up against the best match and still be taken: the fit takes the
  /// longest such stretch, so the music's phrase wins over the bar inside it.
  static let alikeMargin = 0.02
  /// Weight of the movie ending on a whole number of loops, against taking the longest loop: an
  /// equally well repeating stretch a few percent shorter wins when the movie ends on it, so the
  /// movie's own wrap lands on the loop's seam.
  static let wrapPenalty = 0.25
  /// The longest loop taken from a track. A track shorter than the movie is repeated, not
  /// stretched: stretching a bed by a whole movie's length is a different pitch and a hard limit.
  static let maximumLoop = 60.0
  /// A track at most this long is looped whole rather than as a fitted part of it: the music is
  /// heard as it was written, and the whole loop still fits in memory.
  static let wholeTrackLoop = 300.0
  /// Output seconds the speech fades over on each side of a join of separate ranges.
  static let joinFade = 0.015
  /// Shorter movies have no room for the fold.
  static let shortestLoop = 1.0

  /// Each spectral frame's bands, unit length after removing each band's mean; `bands` per frame.
  static func features(_ samples: [Float]) -> [Float] {
    guard samples.count >= frame else { return [] }
    let frames = (samples.count - frame) / hop + 1
    let log2n = vDSP_Length(10)
    guard let fft = vDSP.FFT(log2n: log2n, radix: .radix2, ofType: DSPSplitComplex.self) else {
      return []
    }
    let window = vDSP.window(
      ofType: Float.self, usingSequence: .hanningDenormalized, count: frame, isHalfWindow: false)
    let limits = (0...bands).map { 80 * pow(3_800.0 / 80, Double($0) / Double(bands)) }
    let band = (0..<frame / 2).map { bin -> Int? in
      let hertz = Double(bin) * Double(rate) / Double(frame)
      return limits.lastIndex { $0 <= hertz }.flatMap { $0 < bands ? $0 : nil }
    }
    var values = [Float](repeating: 0, count: frames * bands)
    var real = [Float](repeating: 0, count: frame / 2)
    var imaginary = real
    for index in 0..<frames {
      let windowed = vDSP.multiply(samples[(index * hop)..<(index * hop + frame)], window)
      real.withUnsafeMutableBufferPointer { realPart in
        imaginary.withUnsafeMutableBufferPointer { imaginaryPart in
          var split = DSPSplitComplex(
            realp: realPart.baseAddress!, imagp: imaginaryPart.baseAddress!)
          windowed.withUnsafeBytes {
            vDSP_ctoz(
              $0.bindMemory(to: DSPComplex.self).baseAddress!, 2, &split, 1, vDSP_Length(frame / 2))
          }
          fft.forward(input: split, output: &split)
          for bin in 1..<frame / 2 {
            guard let target = band[bin] else { continue }
            let power = realPart[bin] * realPart[bin] + imaginaryPart[bin] * imaginaryPart[bin]
            values[index * bands + target] += power
          }
        }
      }
    }
    values = values.map { log(1 + $0) }
    for target in 0..<bands {
      var mean: Float = 0
      values.withUnsafeBufferPointer {
        vDSP_meanv($0.baseAddress! + target, vDSP_Stride(bands), &mean, vDSP_Length(frames))
      }
      for index in 0..<frames { values[index * bands + target] -= mean }
    }
    for index in 0..<frames {
      let range = (index * bands)..<(index * bands + bands)
      let norm = max(sqrt(vDSP.sumOfSquares(values[range])), 1e-6)
      for position in range { values[position] /= norm }
    }
    return values
  }

  /// The best part of the music for a movie of `seconds`; nil when the music is too short.
  static func fit(features: [Float], seconds: Double) -> CaptionExportMusicFit? {
    let step = Double(hop) / Double(rate)
    let frames = features.count / bands
    let window = Int(compared / step)
    let shortest = max(1, Int((shortestLoop / step).rounded(.up)))
    let longest = min(
      frames - window - 1, Int((min(seconds, maximumLoop) / step).rounded(.down)))
    guard frames > window, longest >= shortest else { return nil }
    var starts = [Int](repeating: 0, count: longest + 1)
    var similarities = [Double](repeating: -.infinity, count: longest + 1)
    var alike = [Float](repeating: 0, count: frames)
    var best = 0.0
    features.withUnsafeBufferPointer { values in
      for lag in shortest...longest {
        let count = frames - lag
        for index in 0..<count {
          vDSP_dotpr(
            values.baseAddress! + index * bands, 1, values.baseAddress! + (index + lag) * bands, 1,
            &alike[index], vDSP_Length(bands))
        }
        var sum = 0.0
        for index in 0..<window { sum += Double(alike[index]) }
        for start in 0..<(count - window) {
          let similarity = sum / Double(window)
          if similarity > similarities[lag] {
            similarities[lag] = similarity
            starts[lag] = start
          }
          sum += Double(alike[start + window]) - Double(alike[start])
        }
        best = max(best, similarities[lag])
      }
    }
    var chosen = 0
    var score = -Double.infinity
    for lag in shortest...longest where similarities[lag] >= best - alikeMargin {
      let length = Double(lag) * step
      let remainder = seconds.truncatingRemainder(dividingBy: length)
      let offSeam = min(remainder, length - remainder) / length
      let value = Double(lag) / Double(longest) - wrapPenalty * offSeam
      if value > score {
        score = value
        chosen = lag
      }
    }
    guard chosen >= shortest else { return nil }
    return CaptionExportMusicFit(
      start: Double(starts[chosen]) * step, length: Double(chosen) * step,
      similarity: similarities[chosen])
  }

  /// A file's audio as mono samples at `rate` (the analysis rate unless given), of `range` only
  /// when given.
  static func samples(_ file: URL, rate: Int = rate, range: CMTimeRange? = nil) async throws
    -> [Float]
  {
    let asset = AVURLAsset(url: file)
    let reader: AVAssetReader
    let output: AVAssetReaderTrackOutput
    do {
      guard let track = try await asset.loadTracks(withMediaType: .audio).first else {
        throw CaptionRenderError.invalid("\(file.path) has no audio")
      }
      reader = try AVAssetReader(asset: asset)
      if let range { reader.timeRange = range }
      output = AVAssetReaderTrackOutput(
        track: track,
        outputSettings: [
          AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: rate, AVNumberOfChannelsKey: 1,
          AVLinearPCMBitDepthKey: 32, AVLinearPCMIsFloatKey: true,
          AVLinearPCMIsBigEndianKey: false, AVLinearPCMIsNonInterleaved: false,
        ])
    } catch let error where error is CaptionRenderError || error is CancellationError {
      throw error
    } catch {
      throw CaptionRenderError.invalid("Unreadable audio \(file.path): \(error)")
    }
    reader.add(output)
    guard reader.startReading() else {
      throw CaptionExport.failure("Cannot read the audio", reader.error)
    }
    var samples: [Float] = []
    while let sample = output.copyNextSampleBuffer() {
      try Task.checkCancellation()
      samples += try floats(of: sample)
    }
    try CaptionExport.readerFinished(reader)
    return samples
  }

  static func fit(_ music: CaptionExportMusic, seconds: Double) async throws
    -> CaptionExportMusicFit
  {
    guard seconds >= shortestLoop else {
      throw CaptionRenderError.invalid(
        "\(music.file.lastPathComponent) is too short to loop under \(seconds) seconds")
    }
    let samples = try await samples(music.file)
    let head = min(max(0, music.start), Double(samples.count) / Double(rate))
    let opening = samples.count - Int((head * Double(rate)).rounded())
    let body = head > 0 && opening > 0 ? Array(samples.suffix(opening)) : samples
    let track = Double(body.count) / Double(rate)
    // A track that covers the movie plays through once: no seam, and no part of it heard again
    // and again, which is what a loop shorter than the movie sounds like (user, 2026-11-21).
    if track >= seconds {
      return CaptionExportMusicFit(start: head, length: seconds, similarity: 1)
    }
    // A track the movie outlasts repeats whole, so one phrase of it is not what the movie hears.
    if track <= wholeTrackLoop {
      return CaptionExportMusicFit(start: head, length: track, similarity: 1)
    }
    guard let found = fit(features: features(body), seconds: seconds) else {
      throw CaptionRenderError.invalid(
        "\(music.file.lastPathComponent) is too short to loop under \(seconds) seconds")
    }
    return CaptionExportMusicFit(
      start: head + found.start, length: found.length, similarity: found.similarity)
  }

  /// Renders the BGM under `seconds` to `file` at the music's gain: the fitted part, whose first
  /// `seam` seconds blend the sound just past its end into its own start, repeated as one loop
  /// until the movie ends. A track shorter than the movie is repeated this way, never stretched:
  /// the pitch stays the track's own and any movie length is covered.
  // shortcut: one loop of at most `maximumLoop` seconds is held in memory; the loop is written
  // again per repetition, so a four-hour export costs no more than a clip.
  static func render(
    _ music: CaptionExportMusic, _ fit: CaptionExportMusicFit, seconds: Double, from: Double = 0,
    to file: URL
  ) async throws {
    let asset = AVURLAsset(url: music.file)
    let composition = AVMutableComposition()
    let scale = Int32(CaptionExport.audioRate)
    func time(_ value: Double) -> CMTime { CMTime(seconds: value, preferredTimescale: scale) }
    guard
      let source = try await asset.loadTracks(withMediaType: .audio).first,
      let track = composition.addMutableTrack(
        withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid)
    else { throw CaptionRenderError.unavailable("Cannot compose the BGM") }
    let channels = CaptionExport.audioChannels
    let requested = Int((fit.length * Double(scale)).rounded())
    var count = requested
    let folded = Int((seam * Double(scale)).rounded())
    guard requested > folded * 2 else {
      throw CaptionRenderError.invalid(
        "\(music.file.lastPathComponent) has no loop of \(fit.length) seconds")
    }
    // A loop that runs to the track's own end has nothing after it to fold into its start, so it
    // repeats as written: a whole-track loop and a track played through once both end there
    // (user, 2026-11-21).
    let available = (try? await asset.load(.duration).seconds).map { $0 - fit.start } ?? .infinity
    var foldable = available >= fit.length + seam + 0.05
    // The part and the sound just past it: the fold's second half, and what the loop runs on into.
    let total = foldable ? fit.length + seam + 0.05 : fit.length
    try track.insertTimeRange(
      CMTimeRange(start: time(fit.start), duration: time(total)), of: source, at: .zero)
    let reader = try AVAssetReader(asset: composition)
    let output = AVAssetReaderAudioMixOutput(
      audioTracks: [track], audioSettings: CaptionExport.pcmSettings)
    reader.add(output)
    guard reader.startReading() else {
      throw CaptionExport.failure("Cannot read the BGM", reader.error)
    }
    var stream: [Float] = []
    while let sample = output.copyNextSampleBuffer() {
      try Task.checkCancellation()
      stream += try floats(of: sample)
    }
    try CaptionExport.readerFinished(reader)
    // A decoder returns a few frames fewer than the range asked for, because the encoder's
    // priming and padding are trimmed: the loop is what the track actually holds, so the fold
    // goes first and then the loop's own tail, rather than the export failing on a few frames
    // (user, 2026-11-23).
    let frames = stream.count / channels
    if frames < count + folded { foldable = false }
    count = min(count, frames)
    guard count > folded * 2 else {
      throw CaptionRenderError.unavailable(
        "The BGM ended before the loop: \(frames) of \(requested)")
    }
    guard
      let format = AVAudioFormat(
        standardFormatWithSampleRate: Double(scale), channels: AVAudioChannelCount(channels)),
      let loop = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(count)),
      let rows = loop.floatChannelData
    else { throw CaptionRenderError.unavailable("Cannot hold the BGM") }
    loop.frameLength = AVAudioFrameCount(count)
    for index in 0..<count {
      // Equal power, as the two parts are alike but not in phase; at its start the fold is wholly
      // the sample after the loop's last, so the loop has no step.
      let blended = foldable && index < folded
      let angle = blended ? Float(index) / Float(folded) * .pi / 2 : .pi / 2
      for channel in 0..<channels {
        let own = stream[index * channels + channel]
        let after = blended ? stream[(count + index) * channels + channel] : 0
        rows[channel][index] = music.gain * (own * sin(angle) + after * cos(angle))
      }
    }
    let written = try AVAudioFile(
      forWriting: file,
      settings: [
        AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: scale,
        AVNumberOfChannelsKey: channels, AVLinearPCMBitDepthKey: 32, AVLinearPCMIsFloatKey: true,
      ])
    var remaining = Int((seconds * Double(scale)).rounded())
    // Off, the track sounds once and the movie's rest is heard without it.
    if !music.loops { remaining = min(remaining, count) }
    // A joined piece begins where the join has got to in the loop, so the bed carries on across
    // the switch instead of sounding the loop's start again (user, 2026-11-21).
    var cursor = Int((from * Double(scale)).rounded()) % count
    if cursor < 0 { cursor += count }
    while remaining > 0 {
      try Task.checkCancellation()
      let take = min(remaining, count - cursor)
      guard
        let chunk = AVAudioPCMBuffer(
          pcmFormat: format, frameCapacity: AVAudioFrameCount(take)),
        let chunkRows = chunk.floatChannelData
      else { throw CaptionRenderError.unavailable("Cannot hold the BGM") }
      chunk.frameLength = AVAudioFrameCount(take)
      for channel in 0..<channels {
        for index in 0..<take { chunkRows[channel][index] = rows[channel][cursor + index] }
      }
      try written.write(from: chunk)
      remaining -= take
      cursor = 0
    }
  }

  static func floats(of sample: CMSampleBuffer) throws -> [Float] {
    guard let block = CMSampleBufferGetDataBuffer(sample) else { return [] }
    let bytes = CMBlockBufferGetDataLength(block)
    var chunk = [Float](repeating: 0, count: bytes / MemoryLayout<Float>.size)
    guard
      chunk.withUnsafeMutableBytes({
        CMBlockBufferCopyDataBytes(
          block, atOffset: 0, dataLength: bytes, destination: $0.baseAddress!)
      }) == kCMBlockBufferNoErr
    else { throw CaptionRenderError.unavailable("Cannot read the audio's samples") }
    return chunk
  }

  /// The rendered loop as a track of `composition` under `total`, and the mix of it with `voice`,
  /// whose separate ranges fade at their joins so room noise cannot click. The asset must outlive
  /// the composition's reading: a track holds its asset weakly.
  static func mix(
    loop: AVURLAsset, total: CMTime, voice: AVMutableCompositionTrack,
    segments: [CaptionExportSegment], rate: Int, into composition: AVMutableComposition,
    bed: [CaptionExportMusicSegment] = []
  ) async throws -> (tracks: [AVCompositionTrack], audioMix: AVAudioMix) {
    guard
      let source = try await loop.loadTracks(withMediaType: .audio).first,
      let track = composition.addMutableTrack(
        withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid)
    else { throw CaptionRenderError.unavailable("Cannot compose the BGM") }
    let duration = try await source.load(.timeRange).duration
    try track.insertTimeRange(
      CMTimeRange(start: .zero, duration: min(duration, total)), of: source, at: .zero)
    let audioMix = AVMutableAudioMix()
    let music = AVMutableAudioMixInputParameters(track: track)
    bedGains(bed, segments: segments, rate: rate, into: music)
    // The speech params carry both the cut fades and the ranges written silent, so the bed keeps
    // playing where the movie's own sound does not (user, 2026-12-03).
    audioMix.inputParameters = [
      speechParameters(voice: voice, segments: segments, rate: rate), music,
    ]
    return ([track], audioMix)
  }

  /// The movie's own sound as the mix plays it: silent through the ranges marked off, back on at
  /// the next one, and dipped under each cut so room noise cannot click (user, 2026-12-03).
  static func speechParameters(
    voice: AVMutableCompositionTrack, segments: [CaptionExportSegment], rate: Int
  ) -> AVMutableAudioMixInputParameters {
    let scale = Int32(CaptionExport.audioRate)
    func time(_ value: Double) -> CMTime { CMTime(seconds: value, preferredTimescale: scale) }
    // Under half a frame, so the fades of two one-frame ranges never overlap.
    let fade = min(joinFade, 0.45 / Double(rate))
    func level(_ segment: CaptionExportSegment) -> Float { segment.speakerMuted ? 0 : 1 }
    let speech = AVMutableAudioMixInputParameters(track: voice)
    if let first = segments.first { speech.setVolume(level(first), at: .zero) }
    for index in segments.indices.dropFirst() {
      let before = segments[index - 1]
      let after = segments[index]
      let join = Double(after.outputFrame) / Double(rate)
      if level(before) == level(after) {
        // A cut between two ranges that both sound: dip under the join, nothing to hide between
        // two silent ones.
        guard level(after) > 0, before.endFrame != after.startFrame else { continue }
        speech.setVolumeRamp(
          fromStartVolume: 1, toEndVolume: 0,
          timeRange: CMTimeRange(start: time(join - fade), duration: time(fade)))
        speech.setVolumeRamp(
          fromStartVolume: 0, toEndVolume: 1,
          timeRange: CMTimeRange(start: time(join), duration: time(fade)))
      } else if level(after) > 0 {
        speech.setVolumeRamp(
          fromStartVolume: 0, toEndVolume: 1,
          timeRange: CMTimeRange(start: time(join), duration: time(fade)))
      } else {
        // Silent from the range's first frame: the fade ends where it begins.
        speech.setVolumeRamp(
          fromStartVolume: 1, toEndVolume: 0,
          timeRange: CMTimeRange(start: time(join - fade), duration: time(fade)))
      }
    }
    return speech
  }

  /// `speechParameters` as a mix of its own, for an export with no bed.
  static func speechMix(
    voice: AVMutableCompositionTrack, segments: [CaptionExportSegment], rate: Int
  ) -> AVAudioMix {
    let mix = AVMutableAudioMix()
    mix.inputParameters = [speechParameters(voice: voice, segments: segments, rate: rate)]
    return mix
  }

  /// Writes the bed's per-segment gains onto `params`: silent through the segments marked off,
  /// back on at the next one, each segment using its own fade lengths at its start and end. A
  /// fade of zero is a hard edge, so the export sounds what the settings say (user, 2026-11-26).
  static func bedGains(
    _ bed: [CaptionExportMusicSegment], segments: [CaptionExportSegment], rate: Int,
    into params: AVMutableAudioMixInputParameters
  ) {
    let scale = Int32(CaptionExport.audioRate)
    func time(_ value: Double) -> CMTime { CMTime(seconds: value, preferredTimescale: scale) }
    for step in bedSchedule(bed, segments: segments, rate: rate) {
      if let from = step.rampFrom {
        params.setVolumeRamp(
          fromStartVolume: from, toEndVolume: step.volume,
          timeRange: CMTimeRange(start: time(step.time), duration: time(step.rampLength)))
      } else {
        params.setVolume(step.volume, at: time(step.time))
      }
    }
  }

  /// One change in the bed's gain: where it happens, the gain it reaches, and, when it is a fade,
  /// the gain it starts from and how long it takes.
  struct BedGain: Equatable {
    public let time: Double
    public let volume: Float
    public let rampFrom: Float?
    public let rampLength: Double
  }

  /// The bed's gain changes for `segments`, in time order: the first segment's gain at zero, then
  /// a step or a fade at each join whose gain differs. A fade of zero stays a hard edge, so "no
  /// fade" means exactly that.
  static func bedSchedule(
    _ bed: [CaptionExportMusicSegment], segments: [CaptionExportSegment], rate: Int
  ) -> [BedGain] {
    guard !segments.isEmpty else { return [] }
    let starts = segments.map { Double($0.outputFrame) / Double(rate) }
    let lengths = segments.map { Double($0.endFrame - $0.startFrame) / Double(rate) }
    // A setting shorter than the export leaves the remaining segments as they were (on).
    let settings = (0..<segments.count).map { index in
      index < bed.count ? bed[index] : CaptionExportMusicSegment()
    }
    var schedule: [BedGain] = []
    // The movie's own start and end are a segment's start and end too: their fades are heard
    // there, not only at the joins between segments (user, 2026-11-26).
    let first = settings[0]
    let firstFade = min(first.fadeIn, lengths[0])
    if first.gain > 0, firstFade > 0 {
      schedule.append(BedGain(time: 0, volume: first.gain, rampFrom: 0, rampLength: firstFade))
    } else {
      schedule.append(BedGain(time: 0, volume: first.gain, rampFrom: nil, rampLength: 0))
    }
    for index in 1..<settings.count {
      let before = settings[index - 1].gain
      let after = settings[index].gain
      guard before != after else { continue }
      let join = starts[index]
      let out = min(settings[index - 1].fadeOut, lengths[index - 1])
      let into = min(settings[index].fadeIn, lengths[index])
      guard out + into > 0 else {
        schedule.append(BedGain(time: join, volume: after, rampFrom: nil, rampLength: 0))
        continue
      }
      schedule.append(
        BedGain(
          time: max(0, join - out), volume: after, rampFrom: before, rampLength: out + into))
    }
    let last = settings[settings.count - 1]
    let lastFade = min(last.fadeOut, lengths[lengths.count - 1])
    if last.gain > 0, lastFade > 0 {
      let end = starts[starts.count - 1] + lengths[lengths.count - 1]
      schedule.append(
        BedGain(time: max(0, end - lastFade), volume: 0, rampFrom: last.gain,
          rampLength: lastFade))
    }
    return schedule
  }
}
