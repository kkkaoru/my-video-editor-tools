import AVFoundation
import Foundation
import Testing

@testable import CaptionRender

@Suite struct LoopAudioCheckTests {
  static let rate = LoopAudioCheck.rate

  /// Six seconds of a quiet tone closing on itself, with `loud` seconds of a loud one mid-way.
  static func loop(quiet: Float = 0.01, loud: Float = 0.5) -> [Float] {
    let count = 6 * rate
    return (0..<count).map { index in
      let inMiddle = index > 2 * rate && index < 4 * rate
      let phase = 2 * Double.pi * 220 * Double(index) / Double(rate)
      return (inMiddle ? loud : quiet) * Float(sin(phase))
    }
  }

  static func title(_ start: Int, _ end: Int, onsets: [Int]) -> MotionCaptionTitle {
    MotionCaptionTitle(
      text: String(repeating: "口", count: onsets.count), startFrame: start, endFrame: end, x: 0,
      y: 0, graphemeFrames: onsets)
  }

  @Test func aLoopThatClosesInAPauseIsClean() {
    let report = LoopAudioCheck.report(Self.loop(), videoSeconds: 6)
    #expect(report.problems == [])
    #expect(report.isClean)
  }

  @Test func audioOfAnotherLengthIsReported() {
    let report = LoopAudioCheck.report(Self.loop(), videoSeconds: 6.1)
    #expect(report.problems == ["audio is -100.0 ms off the video's length"])
  }

  @Test func aStepAtTheWrapIsAClick() {
    var samples = Self.loop(quiet: 0)
    samples[samples.count - 1] = -0.4
    samples[0] = 0.4
    let report = LoopAudioCheck.report(samples, videoSeconds: 6)
    #expect(report.problems.contains { $0.hasPrefix("a click at the wrap") })
  }

  @Test func silenceAddedAtTheWrapIsAHole() {
    var samples = Self.loop(quiet: 0.1, loud: 0.1)
    samples.replaceSubrange((samples.count - 480)..., with: repeatElement(0, count: 480))
    samples.replaceSubrange(0..<480, with: repeatElement(0, count: 480))
    let report = LoopAudioCheck.report(samples, videoSeconds: 6)
    #expect(report.problems.contains { $0.hasPrefix("a hole at the wrap") })
  }

  @Test func aLevelThatChangesAtTheWrapIsAJump() {
    var samples = Self.loop(quiet: 0.01, loud: 0.5)
    for index in (samples.count - Self.rate)..<samples.count { samples[index] *= 8 }
    let report = LoopAudioCheck.report(samples, videoSeconds: 6)
    #expect(report.problems.contains { $0.hasPrefix("the level jumps") })
  }

  @Test func aWrapInsideLoudSpeechIsReported() {
    let report = LoopAudioCheck.report(Self.loop(quiet: 0.5, loud: 0.5), videoSeconds: 6)
    #expect(report.problems.contains { $0.hasPrefix("the wrap cuts through speech") })
  }

  @Test func soundThatChangesOnlyAtTheWrapIsReported() {
    // A second tone fades in slowly and stops only where the end meets the start.
    let count = 6 * Self.rate
    let samples = (0..<count).map { index in
      let time = Double(index) / Double(Self.rate)
      let rise = max(0, Double(index - count / 2) / Double(count / 2))
      return Float(0.02 * sin(2 * .pi * 220 * time) + 0.3 * rise * sin(2 * .pi * 3_000 * time))
    }
    #expect(LoopAudioCheck.spectrumPercentile(samples) < LoopAudioCheck.lowestSpectrumPercentile)
  }

  @Test func tooLittleAudioCannotBeMeasured() {
    let report = LoopAudioCheck.report([0, 0], videoSeconds: nil)
    #expect(report.problems == ["too short to measure"])
  }

  @Test func theQuietestFrameWinsAndSilenceStaysPut() {
    let per = MusicLoopFit.rate
    var samples = [Float](repeating: 0.5, count: 2 * per)
    samples.replaceSubrange(per..<(per + per / 5), with: repeatElement(0, count: per / 5))
    #expect(
      LoopBoundary.quietest(samples, first: 0, around: 20, reach: 10...40, rate: 30) == 32)
    #expect(
      LoopBoundary.quietest(
        [Float](repeating: 0, count: 2 * per), first: 0, around: 20, reach: 10...40, rate: 30)
        == 20)
  }

  @Test func aMovieIsMeasuredFromItsFileAndSnappingKeepsSilence() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory)
    let ranges = [
      CaptionExportRange(start: 0.5, end: 1), CaptionExportRange(start: 0, end: 0.5),
    ]
    let snapped = try await LoopBoundary.snapped(movie: movie, ranges: ranges)
    #expect(snapped == ranges)
    let report = try await LoopAudioCheck.measure(movie)
    #expect(abs(report.lengthDifference) < 0.1)
  }

  @Test func aSnappedRangeKeepsItsSpeakerOff() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory)
    let ranges = [CaptionExportRange(start: 0, end: 0.5, speakerMuted: true)]
    let snapped = try await LoopBoundary.snapped(movie: movie, ranges: ranges)
    #expect(snapped.map(\.speakerMuted) == [true])
  }

  @Test func aMovieWithoutAudioKeepsItsRanges() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: false)
    let ranges = [CaptionExportRange(start: 0, end: 0.5)]
    #expect(try await LoopBoundary.snapped(movie: movie, ranges: ranges) == ranges)
  }

  @Test func aTitleWhoseSpeechLiesOutsideASegmentIsSpeechlessThere() {
    let segments = [
      CaptionExportSegment(start: 3.33, end: 6, startFrame: 100, endFrame: 180, outputFrame: 0),
      CaptionExportSegment(start: 0, end: 3.33, startFrame: 0, endFrame: 100, outputFrame: 80),
    ]
    let titles = [
      Self.title(60, 120, onsets: [60, 80]),  // ends in the first; spoken in the second
      Self.title(90, 130, onsets: [110]),  // shows in the second; spoken in the first
      Self.title(90, 130, onsets: [95, 110]),  // spoken in both
      Self.title(0, 2, onsets: [0]),
    ]
    #expect(CaptionExport.speechless(titles, in: segments) == [[0], [1]])
  }

  @Test func aSpeechlessTitleIsNotDrawnInAnExport() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: false)
    let plan = try CaptionPlan.decode(Synthetic.plan())
    let output = directory.appendingPathComponent("clip.mp4")
    // The plan's title is spoken on frame 5 and shows until frame 25.
    let report = try await CaptionExport.export(
      movie: movie, plan: plan, ranges: [CaptionExportRange(start: 0.5, end: 1)], output: output)
    #expect(report.speechlessTitles == ["口"])
    #expect(report.frames == 15)
    let frames = try await Synthetic.frames(output)
    #expect(frames.allSatisfy { Synthetic.marked($0) == 0 })
  }

  @Test func theLoopedMusicContinuesFromItsLastSampleToItsFirst() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let music = try CaptionExportMusicTests.music(in: directory, seconds: 12, period: 2)
    let source = CaptionExportMusic(file: music, gain: 1)
    let fit = try await MusicLoopFit.fit(source, seconds: 2)
    let file = directory.appendingPathComponent("loop.caf")
    try await MusicLoopFit.render(source, fit, seconds: 2, to: file)
    let audio = try AVAudioFile(forReading: file)
    #expect(audio.length == AVAudioFramePosition(2 * CaptionExport.audioRate))
    let samples = try await MusicLoopFit.samples(file, rate: CaptionExport.audioRate)
    let steps = zip(samples, samples.dropFirst()).map { abs($1 - $0) }
    let largest = try #require(steps.max())
    #expect(abs(samples[0] - samples[samples.count - 1]) <= largest * 2)
  }
}
