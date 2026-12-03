import AVFoundation
import Foundation

/// How a movie's audio runs from its last sample into its first when it loops, in decoded samples
/// as a player reads them. `problems` is empty when the loop is clean.
public struct LoopAudioReport: Codable, Equatable, Sendable {
  /// Audio minus video length, seconds: padding is a gap in every loop.
  public let lengthDifference: Double
  /// The jump across the wrap, and the jumps nearby (99th percentile): a click if far above them.
  public let wrapStep: Double
  public let typicalStep: Double
  /// How far the level falls at the wrap below the level around it, dB: a hole in the sound.
  public let dipDB: Double
  /// The level just after the wrap minus just before, dB.
  public let levelJumpDB: Double
  /// The level at the wrap below the movie's loud speech, dB: a small margin means the wrap cuts
  /// through a voice, where any player's hitch is heard.
  public let speechMarginDB: Double
  /// How alike the spectrum is across the wrap, as the share of the movie's own moments less alike:
  /// near 0 means nothing else in the movie changes so abruptly.
  public let spectrumPercentile: Double
  public let problems: [String]

  public var isClean: Bool { problems.isEmpty }
}

/// Measures a loop's seam from the finished file, so it needs nothing but the movie.
public enum LoopAudioCheck {
  static let rate = 48_000
  static let aroundSeconds = 0.05
  static let levelSeconds = 0.05
  static let dipSeconds = 0.005
  static let spectrumSeconds = 0.1
  static let loudPercentile = 0.9
  // Below this nothing is heard, so steps and jumps there say nothing (dBFS).
  static let inaudibleDB = -60.0
  static let longestLengthDifference = 0.002
  static let largestStepRatio = 3.0
  static let deepestDipDB = 12.0
  static let largestJumpDB = 6.0
  static let smallestSpeechMarginDB = 15.0
  static let lowestSpectrumPercentile = 0.02

  public static func measure(_ movie: URL) async throws -> LoopAudioReport {
    let asset = AVURLAsset(url: movie)
    let videos = try await asset.loadTracks(withMediaType: .video)
    let picture = try await videos.first?.load(.timeRange).duration.seconds
    let samples = try await MusicLoopFit.samples(movie, rate: rate)
    return report(samples, videoSeconds: picture)
  }

  static func level(_ samples: ArraySlice<Float>) -> Double {
    guard !samples.isEmpty else { return -200 }
    let power = samples.reduce(0.0) { $0 + Double($1) * Double($1) } / Double(samples.count)
    return 10 * log10(max(power, 1e-20))
  }

  /// `samples` measured as a loop: the end, then the start, read as one piece around the wrap.
  static func report(_ samples: [Float], videoSeconds: Double?) -> LoopAudioReport {
    let around = Int(aroundSeconds * Double(rate))
    guard samples.count > 4 * around else {
      return LoopAudioReport(
        lengthDifference: 0, wrapStep: 0, typicalStep: 0, dipDB: 0, levelJumpDB: 0,
        speechMarginDB: 0, spectrumPercentile: 1, problems: ["too short to measure"])
    }
    let seam = Array(samples.suffix(2 * around)) + samples.prefix(2 * around)
    let middle = 2 * around
    let difference = videoSeconds.map { Double(samples.count) / Double(rate) - $0 } ?? 0
    let steps = zip(seam, seam.dropFirst()).map { Double(abs($1 - $0)) }
    let wrapStep = steps[middle - 1]
    let typical = percentile(
      steps.enumerated().filter { $0.offset != middle - 1 }.map(\.element), 0.99)
    let dip = Int(dipSeconds * Double(rate))
    let shorts = stride(from: 0, to: seam.count - dip, by: dip).map {
      level(seam[$0..<($0 + dip)])
    }
    let surrounding = percentile(shorts, 0.5)
    let hole = level(seam[(middle - dip)..<(middle + dip)])
    let dipDB = surrounding - hole
    let width = Int(levelSeconds * Double(rate))
    let before = level(seam[(middle - width)..<middle])
    let after = level(seam[middle..<(middle + width)])
    let loud = percentile(
      stride(from: 0, to: samples.count - width, by: width).map {
        level(samples[$0..<($0 + width)])
      }, loudPercentile)
    let margin = loud - max(before, after)
    let spectrum = spectrumPercentile(samples)
    var problems: [String] = []
    if abs(difference) > longestLengthDifference {
      problems.append(String(format: "audio is %.1f ms off the video's length", difference * 1000))
    }
    let audible = pow(10, inaudibleDB / 20)
    if wrapStep > audible, wrapStep > largestStepRatio * typical {
      problems.append(
        String(format: "a click at the wrap: %.4f against %.4f nearby", wrapStep, typical))
    }
    if dipDB > deepestDipDB, surrounding > inaudibleDB {
      problems.append(String(format: "a hole at the wrap: %.1f dB below its surroundings", dipDB))
    }
    if abs(after - before) > largestJumpDB, max(before, after) > inaudibleDB {
      problems.append(String(format: "the level jumps %.1f dB at the wrap", after - before))
    }
    if margin < smallestSpeechMarginDB {
      problems.append(String(format: "the wrap cuts through speech: only %.1f dB under it", margin))
    }
    if spectrum < lowestSpectrumPercentile {
      problems.append(String(format: "the sound changes abruptly at the wrap (%.3f)", spectrum))
    }
    return LoopAudioReport(
      lengthDifference: difference, wrapStep: wrapStep, typicalStep: typical, dipDB: dipDB,
      levelJumpDB: after - before, speechMarginDB: margin, spectrumPercentile: spectrum,
      problems: problems)
  }

  static func percentile(_ values: [Double], _ share: Double) -> Double {
    guard !values.isEmpty else { return 0 }
    let sorted = values.sorted()
    return sorted[min(Int(Double(sorted.count) * share), sorted.count - 1)]
  }

  /// The share of the movie's moments whose spectrum changes more than at the wrap, from
  /// `MusicLoopFit`'s features of the loop played twice.
  static func spectrumPercentile(_ samples: [Float]) -> Double {
    let factor = rate / MusicLoopFit.rate
    let low = stride(from: 0, to: samples.count, by: factor).map { samples[$0] }
    let features = MusicLoopFit.features(low + low)
    let bands = MusicLoopFit.bands
    let frames = features.count / bands
    let span = Int(spectrumSeconds * Double(MusicLoopFit.rate) / Double(MusicLoopFit.hop))
    let wrap = low.count / MusicLoopFit.hop
    guard frames > 2 * span + 1, wrap > span, wrap + span < frames else { return 1 }
    func mean(_ range: Range<Int>) -> [Float] {
      (0..<bands).map { band in
        range.reduce(Float(0)) { $0 + features[$1 * bands + band] } / Float(range.count)
      }
    }
    func change(_ frame: Int) -> Float {
      let (left, right) = (mean((frame - span)..<frame), mean(frame..<(frame + span)))
      return zip(left, right).reduce(Float(0)) { $0 + ($1.0 - $1.1) * ($1.0 - $1.1) }
    }
    let atWrap = change(wrap)
    let others = stride(from: span, to: frames - span, by: span).map(change)
    let more = others.filter { $0 > atWrap }.count
    return Double(more) / Double(max(others.count, 1))
  }
}

/// Moves the ends of a loop's ranges into the nearest pause, so neither a wrap nor a jump cuts
/// through a voice; a wrap (the last range ends where the first starts) moves as one point.
public enum LoopBoundary {
  static let wrapReach = 0.5
  static let joinReach = 0.25
  static let quietSeconds = 0.04
  // Prefers the nearer of two equally quiet frames, and leaves silence untouched (per frame away).
  static let distancePenalty: Float = 1e-9

  /// The frame in `reach` of `frame` with the least energy within `quietSeconds` around it;
  /// `samples` are at `MusicLoopFit.rate` and start at `first` seconds.
  static func quietest(
    _ samples: [Float], first: Double, around frame: Int, reach: ClosedRange<Int>, rate: Int
  ) -> Int {
    let per = Double(MusicLoopFit.rate)
    let half = Int(quietSeconds * per)
    var best = frame
    var bestScore = Float.infinity
    for candidate in reach {
      let middle = Int((Double(candidate) / Double(rate) - first) * per)
      let window = samples[max(0, middle - half)..<max(0, min(samples.count, middle + half))]
      let energy = window.reduce(Float(0)) { $0 + $1 * $1 } / Float(max(window.count, 1))
      let score = energy + distancePenalty * Float(abs(candidate - frame))
      if score < bestScore { (best, bestScore) = (candidate, score) }
    }
    return best
  }

  /// `ranges` of `movie`, their ends in pauses. A movie without audio keeps them.
  public static func snapped(movie: URL, ranges: [CaptionExportRange]) async throws
    -> [CaptionExportRange]
  {
    let asset = AVURLAsset(url: movie)
    let (source, canvas) = try await CaptionExport.tracks(asset, expected: nil)
    let segments = try CaptionExport.segments(ranges, canvas: canvas)
    guard source.audio != nil, let first = segments.first, let last = segments.last else {
      return ranges
    }
    var starts = segments.map(\.startFrame)
    var ends = segments.map(\.endFrame)
    func moved(_ frame: Int, _ seconds: Double, lower: Int, upper: Int) async throws -> Int {
      let reach = Int(seconds * Double(canvas.rate))
      let span =
        max(lower, frame - reach)...max(max(lower, frame - reach), min(upper, frame + reach))
      let opening = max(0, Double(span.lowerBound) / Double(canvas.rate) - quietSeconds)
      let closing = Double(span.upperBound) / Double(canvas.rate) + quietSeconds
      let scale = Int32(canvas.rate * 1000)
      let window = CMTimeRange(
        start: CMTime(seconds: opening, preferredTimescale: scale),
        end: CMTime(seconds: closing, preferredTimescale: scale))
      let samples = try await MusicLoopFit.samples(movie, range: window)
      return quietest(samples, first: opening, around: frame, reach: span, rate: canvas.rate)
    }
    let count = segments.count
    if first.startFrame == last.endFrame {
      let lower = max(starts[count - 1] + 1, 0)
      let upper = min(ends[0] - 1, canvas.frames)
      let frame = try await moved(first.startFrame, wrapReach, lower: lower, upper: upper)
      starts[0] = frame
      ends[count - 1] = frame
    } else {
      starts[0] = try await moved(starts[0], joinReach, lower: 0, upper: ends[0] - 1)
      ends[count - 1] = try await moved(
        ends[count - 1], joinReach, lower: starts[count - 1] + 1, upper: canvas.frames)
    }
    for index in 0..<(count - 1) where ends[index] != starts[index + 1] {
      ends[index] = try await moved(
        ends[index], joinReach, lower: starts[index] + 1, upper: canvas.frames)
      starts[index + 1] = try await moved(
        starts[index + 1], joinReach, lower: 0, upper: ends[index + 1] - 1)
    }
    // The moved boundary carries the range's own rule: a section written with its speaker off
    // stayed audible because the snap built a fresh range without it (user, 2026-12-03).
    return segments.enumerated().map { index, segment in
      CaptionExportRange(
        start: Double(starts[index]) / Double(canvas.rate),
        end: Double(ends[index]) / Double(canvas.rate),
        speakerMuted: segment.speakerMuted)
    }
  }
}
