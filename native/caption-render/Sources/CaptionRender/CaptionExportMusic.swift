import AVFoundation
import Accelerate
import Foundation

/// A BGM to mix under an export at a constant gain, so that the export loops with it: the music
/// runs under the whole movie and its end wraps into its start.
public struct CaptionExportMusic: Equatable, Sendable {
  public let file: URL
  public let gain: Float

  public init(file: URL, gain: Float) {
    self.file = file
    self.gain = gain
  }
}

/// The part of a BGM chosen to wrap: `length` seconds of it from `start`, played at the movie's
/// length. `similarity` compares what follows it with its start (1: the same sound).
public struct CaptionExportMusicFit: Codable, Equatable, Sendable {
  public let start: Double
  public let length: Double
  public let similarity: Double
}

/// Finds where a BGM sounds alike a loop's length apart, and renders it there as one stream folded
/// over: the movie's start blends what follows the chosen part into the part's own start, so its
/// last sample runs on into its first, sample for sample. Comparing log-band spectra rather than
/// waveforms matches chords and onsets, which is what a wrap is heard by; the phase of a mix never
/// repeats.
enum MusicLoopFit {
  static let rate = 8_000
  static let frame = 1_024
  static let hop = 160
  static let bands = 32
  /// Output seconds over which the wrap blends, and of the sound compared at it.
  static let crossfade = 2.0
  static let compared = 4.0
  /// A time stretch this small keeps the pitch and is not heard; it lets a loop of any length
  /// land on a length the music repeats at.
  static let maximumStretch = 0.025
  /// Similarity given up per unit of stretch: an equally good unstretched part wins.
  static let stretchPenalty = 5.0
  /// Output seconds the speech fades over on each side of a join of separate ranges.
  static let joinFade = 0.015
  /// Output seconds of stream rendered on each side and dropped: a stretch settles at its start.
  static let settling = 0.5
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
    let shortest = Int((seconds * (1 - maximumStretch) / step).rounded(.up))
    let longest = Int((seconds * (1 + maximumStretch) / step).rounded(.down))
    var best: (score: Double, start: Int, lag: Int, similarity: Double)?
    guard shortest >= 1, longest >= shortest else { return nil }
    var alike = [Float](repeating: 0, count: frames)
    features.withUnsafeBufferPointer { values in
      for lag in shortest...longest where frames - lag > window {
        let count = frames - lag
        for index in 0..<count {
          vDSP_dotpr(
            values.baseAddress! + index * bands, 1, values.baseAddress! + (index + lag) * bands, 1,
            &alike[index], vDSP_Length(bands))
        }
        var sum = 0.0
        for index in 0..<window { sum += Double(alike[index]) }
        let penalty = stretchPenalty * abs(Double(lag) * step / seconds - 1)
        for start in 0..<(count - window) {
          let similarity = sum / Double(window)
          if similarity - penalty > best?.score ?? -.infinity {
            best = (similarity - penalty, start, lag, similarity)
          }
          sum += Double(alike[start + window]) - Double(alike[start])
        }
      }
    }
    return best.map {
      CaptionExportMusicFit(
        start: Double($0.start) * step, length: Double($0.lag) * step, similarity: $0.similarity)
    }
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
    guard seconds >= shortestLoop,
      let found = fit(features: features(try await samples(music.file)), seconds: seconds)
    else {
      throw CaptionRenderError.invalid(
        "\(music.file.lastPathComponent) is too short to loop under \(seconds) seconds")
    }
    return found
  }

  /// Renders the loop to `file` at the music's gain: one stream of the part and what follows it,
  /// stretched to the movie's length, with its end folded over its start.
  // shortcut: the whole stream is held in memory (about 1.4 GB per hour), fine for clips; stream
  // the fold if whole-stream exports ever take a BGM.
  static func render(
    _ music: CaptionExportMusic, _ fit: CaptionExportMusicFit, seconds: Double, to file: URL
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
    let stretch = fit.length / seconds
    let blend = min(crossfade, seconds / 2)
    let lead = min(settling, fit.start / stretch)
    // A stretch also ends a little short; the fit compares `compared` seconds, so this much exists.
    let total = lead + seconds + blend + settling
    try track.insertTimeRange(
      CMTimeRange(start: time(fit.start - lead * stretch), duration: time(total * stretch)),
      of: source, at: .zero)
    track.scaleTimeRange(
      CMTimeRange(start: .zero, duration: time(total * stretch)), toDuration: time(total))
    let reader = try AVAssetReader(asset: composition)
    let output = AVAssetReaderAudioMixOutput(
      audioTracks: [track], audioSettings: CaptionExport.pcmSettings)
    output.audioTimePitchAlgorithm = .spectral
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
    let channels = CaptionExport.audioChannels
    let first = Int((lead * Double(scale)).rounded())
    let count = Int((seconds * Double(scale)).rounded())
    let folded = Int((blend * Double(scale)).rounded())
    guard stream.count >= (first + count + folded) * channels else {
      throw CaptionRenderError.unavailable(
        "The BGM ended before the loop: \(stream.count / channels) of \(first + count + folded)")
    }
    guard
      let format = AVAudioFormat(
        standardFormatWithSampleRate: Double(scale), channels: AVAudioChannelCount(channels)),
      let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(count)),
      let rows = buffer.floatChannelData
    else { throw CaptionRenderError.unavailable("Cannot hold the BGM") }
    buffer.frameLength = AVAudioFrameCount(count)
    for index in 0..<count {
      // Equal power, as the two parts are alike but not in phase; at its start the fold is wholly
      // the sample after the loop's last, so the wrap has no step.
      let angle = index < folded ? Float(index) / Float(folded) * .pi / 2 : .pi / 2
      for channel in 0..<channels {
        let own = stream[(first + index) * channels + channel]
        let after = index < folded ? stream[(first + count + index) * channels + channel] : 0
        rows[channel][index] = music.gain * (own * sin(angle) + after * cos(angle))
      }
    }
    let written = try AVAudioFile(
      forWriting: file,
      settings: [
        AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: scale,
        AVNumberOfChannelsKey: channels, AVLinearPCMBitDepthKey: 32, AVLinearPCMIsFloatKey: true,
      ])
    try written.write(from: buffer)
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
    segments: [CaptionExportSegment], rate: Int, into composition: AVMutableComposition
  ) async throws -> (tracks: [AVCompositionTrack], audioMix: AVAudioMix) {
    guard
      let source = try await loop.loadTracks(withMediaType: .audio).first,
      let track = composition.addMutableTrack(
        withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid)
    else { throw CaptionRenderError.unavailable("Cannot compose the BGM") }
    let duration = try await source.load(.timeRange).duration
    try track.insertTimeRange(
      CMTimeRange(start: .zero, duration: min(duration, total)), of: source, at: .zero)
    let speech = AVMutableAudioMixInputParameters(track: voice)
    let scale = Int32(CaptionExport.audioRate)
    func time(_ value: Double) -> CMTime { CMTime(seconds: value, preferredTimescale: scale) }
    for (before, after) in zip(segments, segments.dropFirst())
    where before.endFrame != after.startFrame {
      let join = Double(after.outputFrame) / Double(rate)
      // Under half a frame, so the fades of two one-frame ranges never overlap.
      let fade = min(joinFade, 0.45 / Double(rate))
      speech.setVolumeRamp(
        fromStartVolume: 1, toEndVolume: 0,
        timeRange: CMTimeRange(start: time(join - fade), duration: time(fade)))
      speech.setVolumeRamp(
        fromStartVolume: 0, toEndVolume: 1,
        timeRange: CMTimeRange(start: time(join), duration: time(fade)))
    }
    let audioMix = AVMutableAudioMix()
    audioMix.inputParameters = [speech]
    return ([track], audioMix)
  }
}
