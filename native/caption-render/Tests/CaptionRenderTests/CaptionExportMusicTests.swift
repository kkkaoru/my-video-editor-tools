import AVFoundation
import Foundation
import Testing

@testable import CaptionRender

@Suite struct CaptionExportMusicTests {
  /// Frames of `MusicLoopFit.bands` values repeating every `period` frames, unit length.
  static func repeating(period: Int, frames: Int) -> [Float] {
    var values = [Float](repeating: 0, count: frames * MusicLoopFit.bands)
    for frame in 0..<frames {
      values[frame * MusicLoopFit.bands + frame % period % MusicLoopFit.bands] = 1
    }
    return values
  }

  /// A WAV of a tone changing every 0.5 s, repeating every `period` tones.
  static func music(in directory: URL, seconds: Int, period: Int) throws -> URL {
    let rate = 48_000.0
    let format = try #require(AVAudioFormat(standardFormatWithSampleRate: rate, channels: 2))
    let url = directory.appendingPathComponent("music.wav")
    let file = try AVAudioFile(forWriting: url, settings: format.settings)
    let count = AVAudioFrameCount(rate) * AVAudioFrameCount(seconds)
    let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: count))
    buffer.frameLength = count
    let channels = try #require(buffer.floatChannelData)
    for index in 0..<Int(count) {
      let tone = (index / 24_000) % period
      let value = Float(0.3 * sin(2 * .pi * Double(220 + 110 * tone) * Double(index) / rate))
      channels[0][index] = value
      channels[1][index] = value
    }
    try file.write(from: buffer)
    return url
  }

  static func samples(_ url: URL) async throws -> [Float] {
    try await MusicLoopFit.samples(url)
  }

  @Test func theFitFindsTheMusicsRepeat() throws {
    let step = Double(MusicLoopFit.hop) / Double(MusicLoopFit.rate)
    let period = 500
    let features = Self.repeating(period: period, frames: 3_000)
    let seconds = Double(period) * step * 1.02
    let fit = try #require(MusicLoopFit.fit(features: features, seconds: seconds))
    #expect(abs(fit.length - Double(period) * step) < 1e-9)
    #expect(fit.similarity > 0.99)
  }

  @Test func withEqualMatchesTheUnstretchedLengthWins() throws {
    let step = Double(MusicLoopFit.hop) / Double(MusicLoopFit.rate)
    let features = [Float](
      repeating: 1 / sqrt(Float(MusicLoopFit.bands)), count: 2_000 * MusicLoopFit.bands)
    let fit = try #require(MusicLoopFit.fit(features: features, seconds: 400 * step))
    #expect(abs(fit.length - 400 * step) < 1e-9)
  }

  @Test func aTrackShorterThanTheMovieIsRepeatedUnderIt() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    // A 6 s track under a 4 s movie: the track covers the movie, so it plays through once.
    let music = try Self.music(in: directory, seconds: 6, period: 2)
    let source = CaptionExportMusic(file: music, gain: 0.5)
    let fit = try await MusicLoopFit.fit(source, seconds: 4)
    let file = directory.appendingPathComponent("repeated.caf")
    try await MusicLoopFit.render(source, fit, seconds: 4, to: file)
    let audio = try AVAudioFile(forReading: file)
    #expect(audio.length == AVAudioFramePosition(4 * CaptionExport.audioRate))
    let samples = try await MusicLoopFit.samples(file, rate: CaptionExport.audioRate)
    func level(_ range: Range<Int>) -> Float { range.map { abs(samples[$0]) }.max() ?? 0 }
    let rate = CaptionExport.audioRate
    #expect(level(0..<(rate / 2)) > 0.01)
    #expect(level((3 * rate)..<(4 * rate)) > 0.01)
  }

  /// A track that covers the movie plays through once: no part of it sounds twice, which is what
  /// a short fitted loop under a long movie is heard as (user, 2026-11-21).
  @Test func aTrackLongerThanTheMoviePlaysThroughItOnce() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let music = try Self.music(in: directory, seconds: 30, period: 4)
    let source = CaptionExportMusic(file: music, gain: 0.5)
    let fit = try await MusicLoopFit.fit(source, seconds: 20)
    #expect(fit.start == 0)
    #expect(abs(fit.length - 20) < 0.01)
  }

  /// A track starts where its setting says: the volume-free opening is skipped and the loop is
  /// taken from the offset on (user, 2026-11-23).
  @Test func aTrackStartsWhereItsSettingSays() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let music = try Self.music(in: directory, seconds: 30, period: 4)
    let source = CaptionExportMusic(file: music, gain: 0.5, start: 2)
    let fit = try await MusicLoopFit.fit(source, seconds: 20)
    #expect(abs(fit.start - 2) < 0.05)
    #expect(abs(fit.length - 20) < 0.01)
    let file = directory.appendingPathComponent("late.caf")
    try await MusicLoopFit.render(source, fit, seconds: 20, to: file)
    let audio = try AVAudioFile(forReading: file)
    #expect(audio.length == AVAudioFramePosition(20 * CaptionExport.audioRate))
  }

  /// A track the movie outlasts repeats whole, not as one fitted phrase of it.
  @Test func aTrackShorterThanTheMovieRepeatsWhole() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let music = try Self.music(in: directory, seconds: 6, period: 2)
    let source = CaptionExportMusic(file: music, gain: 0.5)
    let fit = try await MusicLoopFit.fit(source, seconds: 20)
    #expect(fit.start == 0)
    #expect(abs(fit.length - 6) < 0.05)
    let file = directory.appendingPathComponent("whole.caf")
    try await MusicLoopFit.render(source, fit, seconds: 20, to: file)
    let audio = try AVAudioFile(forReading: file)
    #expect(audio.length == AVAudioFramePosition(20 * CaptionExport.audioRate))
    let samples = try await MusicLoopFit.samples(file, rate: CaptionExport.audioRate)
    let rate = CaptionExport.audioRate
    #expect((samples[(18 * rate)..<(19 * rate)]).map { abs($0) }.max() ?? 0 > 0.01)
  }

  /// The seam is the only blend: past it the export is the part itself at the music's gain, so no
  /// second musical moment sounds under the first (a two-second fold is heard as a dissonance).
  @Test func theExportIsThePartItselfPastItsShortSeam() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let music = try Self.music(in: directory, seconds: 12, period: 2)
    let gain: Float = 0.5
    let source = CaptionExportMusic(file: music, gain: gain)
    let fit = try await MusicLoopFit.fit(source, seconds: 2)
    let file = directory.appendingPathComponent("seam.caf")
    try await MusicLoopFit.render(source, fit, seconds: 2, to: file)
    let samples = try await MusicLoopFit.samples(file, rate: CaptionExport.audioRate)
    let own = try await MusicLoopFit.samples(music, rate: CaptionExport.audioRate)
    let start = Int((fit.start * Double(CaptionExport.audioRate)).rounded())
    var worst: Float = 0
    for offset in (CaptionExport.audioRate / 2)..<(CaptionExport.audioRate / 2 + 2_000) {
      worst = max(worst, abs(samples[offset] - gain * own[start + offset]))
    }
    #expect(worst < 1e-4)
  }

  /// A piece of a join begins where the join has got to in the loop, so the bed carries on
  /// across a piece switch instead of sounding the loop's start again (user, 2026-11-21).
  @Test func aPieceBeginsWhereTheJoinHasGotToInTheLoop() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let music = try Self.music(in: directory, seconds: 12, period: 2)
    let source = CaptionExportMusic(file: music, gain: 0.5)
    let fit = try await MusicLoopFit.fit(source, seconds: 2)
    let whole = directory.appendingPathComponent("whole.caf")
    let later = directory.appendingPathComponent("later.caf")
    try await MusicLoopFit.render(source, fit, seconds: 2, to: whole)
    try await MusicLoopFit.render(source, fit, seconds: 2, from: 1, to: later)
    let first = try await MusicLoopFit.samples(whole, rate: CaptionExport.audioRate)
    let second = try await MusicLoopFit.samples(later, rate: CaptionExport.audioRate)
    let rate = CaptionExport.audioRate
    var worst: Float = 0
    for index in 0..<rate {
      worst = max(worst, abs(second[index] - first[(rate + index) % first.count]))
    }
    #expect(worst < 1e-4)
  }

  /// One loop for a whole join: the fit is taken once and every piece starts where the one
  /// before it ended, rather than each fitting and starting its own loop.
  @Test func aJoinSharesOneLoopAndStartsEachPieceLaterInIt() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let music = try Self.music(in: directory, seconds: 12, period: 2)
    let source = CaptionExportMusic(file: music, gain: 0.5)
    let fitted = try await source.fitted(seconds: 10)
    let fit = try #require(fitted.fit)
    #expect(try await fitted.fitted(seconds: 3).fit == fit)
    #expect(fitted.starting(at: 7).fit == fit)
    #expect(fitted.starting(at: 7).from == 7)
    #expect(fitted.starting(at: 7).gain == source.gain)
  }

  @Test func musicTooShortForTheLoopHasNoFit() {
    #expect(MusicLoopFit.fit(features: Self.repeating(period: 50, frames: 100), seconds: 60) == nil)
    #expect(MusicLoopFit.fit(features: [], seconds: 0) == nil)
    #expect(MusicLoopFit.features([0, 0]).isEmpty)
  }

  @Test func theFeaturesOfASignalAreUnitLengthAndRepeatWithIt() throws {
    let tone: [Float] = (0..<40_000).map { index in
      let hertz = Double((index / 4_000) % 3 + 2) * 110
      return Float(sin(2 * Double.pi * hertz * Double(index) / 8_000))
    }
    let features = MusicLoopFit.features(tone)
    let bands = MusicLoopFit.bands
    let frames = features.count / bands
    #expect(frames == (tone.count - MusicLoopFit.frame) / MusicLoopFit.hop + 1)
    let first = features[0..<bands].reduce(Float(0)) { $0 + $1 * $1 }
    #expect(abs(first - 1) < 1e-3)
  }

  @Test func anExportMixesTheMusicAndReportsItsFit() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory)
    let music = try Self.music(in: directory, seconds: 12, period: 2)
    let plain = directory.appendingPathComponent("plain.mp4")
    let mixed = directory.appendingPathComponent("mixed.mp4")
    _ = try await CaptionExport.export(movie: movie, plan: nil, ranges: nil, output: plain)
    let report = try await CaptionExport.export(
      movie: movie, plan: nil,
      ranges: [CaptionExportRange(start: 0.5, end: 1), CaptionExportRange(start: 0, end: 0.5)],
      output: mixed, music: CaptionExportMusic(file: music, gain: 0.5))
    #expect(report.frames == 30)
    let fit = try #require(report.music)
    #expect(fit.start >= 0)
    #expect(abs(fit.length - 1) <= 0.05)
    func level(_ samples: [Float]) -> Float { samples.reduce(0) { max($0, abs($1)) } }
    #expect(try await level(Self.samples(plain)) < 0.01)
    #expect(try await level(Self.samples(mixed)) > 0.05)
  }

  @Test func musicIsRefusedUnderAMovieWithoutAudioAndWhenItCannotLoop() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let silent = try await Synthetic.movie(in: directory, audio: false)
    let music = try Self.music(in: directory, seconds: 3, period: 2)
    let output = directory.appendingPathComponent("out.mp4")
    await #expect(throws: CaptionRenderError.self) {
      _ = try await CaptionExport.export(
        movie: silent, plan: nil, ranges: nil, output: output,
        music: CaptionExportMusic(file: music, gain: 1))
    }
    let other = try Synthetic.directory()
    defer { Synthetic.remove(other) }
    let sounded = try await Synthetic.movie(in: other)
    await #expect(throws: CaptionRenderError.self) {
      _ = try await CaptionExport.export(
        movie: sounded, plan: nil, ranges: [CaptionExportRange(start: 0, end: 0.5)], output: output,
        music: CaptionExportMusic(file: music, gain: 1))
    }
    await #expect(throws: CaptionRenderError.self) {
      _ = try await CaptionExport.export(
        movie: sounded, plan: nil, ranges: [CaptionExportRange(start: 0, end: 1)], output: output,
        music: CaptionExportMusic(file: output, gain: 1))
    }
    #expect(!FileManager.default.fileExists(atPath: output.path))
  }

  @Test func theCommandReadsTheMusicAndItsGain() throws {
    let directory = URL(fileURLWithPath: "/w")
    let command = try CaptionBurnCommand(
      arguments: ["m.mp4", "p.json", "o.mp4", "--music", "b.m4a", "--music-gain-db", "-20"],
      directory: directory)
    #expect(command.music?.file.path == "/w/b.m4a")
    #expect(abs((command.music?.gain ?? 0) - 0.1) < 1e-5)
    #expect(command.music?.compressorEnabled == true)
    let uncompressed = try CaptionBurnCommand(
      arguments: ["m.mp4", "p.json", "o.mp4", "--music", "b.m4a", "--no-bgm-compressor"],
      directory: directory)
    #expect(uncompressed.music?.compressorEnabled == false)
    let plain = try CaptionBurnCommand(
      arguments: ["m.mp4", "p.json", "o.mp4"], directory: directory)
    #expect(plain.music == nil)
  }

  @Test func sidechainCompressorDucksBGMDuringSpeechAndLeavesSilenceUntouched() {
    // No constant compression: silent pauses and wide voice-to-BGM margins keep 0 dB reduction.
    #expect(CaptionBGMCompressor.gainReductionDB(voiceDB: -50, bgmDB: -30) == 0)
    #expect(CaptionBGMCompressor.gainReductionDB(voiceDB: -16, bgmDB: -40) == 0)
    // Only when the voice-to-BGM difference is below the minimum margin does reduction engage.
    let tight = CaptionBGMCompressor.gainReductionDB(voiceDB: -22, bgmDB: -28)
    #expect(tight > 3 && tight <= CaptionBGMCompressor.maxReductionDB)

    let rate = 1_000.0
    // Wide margin: BGM at -34 dBFS (0.02) under -12 dBFS voice (0.25) is untouched.
    var quietBGM = [Float](repeating: 0.02, count: 1_000)
    let clearVoice = [Float](repeating: 0.25, count: 1_000)
    CaptionBGMCompressor.duck(bgm: &quietBGM, voice: clearVoice, sampleRate: rate, channels: 1)
    #expect(quietBGM[800] == 0.02)

    // Tight margin: 0.5 s silence, 0.8 s voice (with a 100 ms mid-phrase syllable gap), then silence.
    let frames = 2_000
    var tightBGM = [Float](repeating: 0.2, count: frames)
    let phraseVoice = (0..<frames).map { i -> Float in
      if i < 500 || i >= 1_300 { return 0 }
      if i >= 900 && i < 1_000 { return 0 }  // 100 ms syllable gap
      return 0.25
    }
    CaptionBGMCompressor.duck(bgm: &tightBGM, voice: phraseVoice, sampleRate: rate, channels: 1)
    #expect(tightBGM[250] == 0.2)
    #expect(tightBGM[850] < 0.14)
    // Hold prevents choppy pumping during the 100 ms syllable gap.
    #expect(abs(tightBGM[990] - tightBGM[850]) < 0.015)
  }

  /// A fit that runs past the track's own end still renders: the decoder returns a few frames
  /// fewer than the range asked for, which used to fail the export with "The BGM ended before the
  /// loop" (user, 2026-11-23).
  @Test func aFitPastTheTracksEndStillRenders() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let music = try Self.music(in: directory, seconds: 6, period: 2)
    let source = CaptionExportMusic(file: music, gain: 0.5)
    let fit = CaptionExportMusicFit(start: 0, length: 6.05, similarity: 1)
    let file = directory.appendingPathComponent("short.caf")
    try await MusicLoopFit.render(source, fit, seconds: 8, to: file)
    let audio = try AVAudioFile(forReading: file)
    #expect(audio.length == AVAudioFramePosition(8 * CaptionExport.audioRate))
  }

  /// Off, the loop plays once and the rest of the movie is left without it.
  @Test func aTrackPlaysOnceWhenTheLoopIsOff() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let music = try Self.music(in: directory, seconds: 6, period: 2)
    let source = CaptionExportMusic(file: music, gain: 0.5).looping(false)
    #expect(!source.looping(false).loops)
    #expect(source.looping(true).loops)
    let fit = try await MusicLoopFit.fit(source, seconds: 20)
    #expect(fit.length > 5.9)
    #expect(try await source.fitted(seconds: 20).looping(false).loops == false)
    let file = directory.appendingPathComponent("once.caf")
    try await MusicLoopFit.render(source, fit, seconds: 20, to: file)
    let audio = try AVAudioFile(forReading: file)
    #expect(audio.length < AVAudioFramePosition(7 * CaptionExport.audioRate))
    #expect(audio.length > AVAudioFramePosition(5 * CaptionExport.audioRate))
  }

  /// Six equal segments, so the joins are whole numbers.
  static func sixSegments(rate: Int = 30) -> [CaptionExportSegment] {
    (0..<6).map { index in
      CaptionExportSegment(
        start: Double(index) * 6, end: Double(index + 1) * 6,
        startFrame: index * 180, endFrame: (index + 1) * 180, outputFrame: index * 180)
    }
  }

  /// The bed goes silent where the segments are marked off and comes back at the next one, each
  /// join using its own fade: the fifth segment's out and the sixth's in (user, 2026-11-26).
  @Test func bedScheduleSilencesMarkedSegmentsAndFadesBackIn() {
    let muted = CaptionExportMusicSegment(muted: true, fadeIn: 0.35, fadeOut: 0.35)
    let on = CaptionExportMusicSegment(fadeIn: 0.35, fadeOut: 0.35)
    let schedule = MusicLoopFit.bedSchedule(
      [muted, muted, muted, muted, muted, on], segments: Self.sixSegments(), rate: 30)
    #expect(schedule.count == 3)
    #expect(schedule[0].time == 0)
    #expect(schedule[0].volume == 0)
    #expect(schedule[0].rampFrom == nil)
    #expect(schedule[1].volume == 1)
    #expect(abs(schedule[1].time - 29.65) < 0.001)
    #expect(schedule[1].rampFrom == 0)
    #expect(abs(schedule[1].rampLength - 0.7) < 0.001)
    // The group's own end is the last segment's end, so its fade out is heard there.
    #expect(abs(schedule[2].time - 35.65) < 0.001)
    #expect(schedule[2].volume == 0)
    #expect(schedule[2].rampFrom == 1)
    #expect(abs(schedule[2].rampLength - 0.35) < 0.001)
  }

  /// A fade of zero is a hard edge, not a hidden smoothing: the gain steps at the join itself,
  /// and the segments past the settings list come back on.
  @Test func bedScheduleKeepsZeroFadeAsAHardEdge() {
    let schedule = MusicLoopFit.bedSchedule(
      [CaptionExportMusicSegment(), CaptionExportMusicSegment(muted: true)],
      segments: Self.sixSegments(), rate: 30)
    #expect(schedule.count == 3)
    #expect(schedule[1].time == 6)
    #expect(schedule[1].volume == 0)
    #expect(schedule[1].rampFrom == nil)
    #expect(schedule[1].rampLength == 0)
    #expect(schedule[2].time == 12)
    #expect(schedule[2].volume == 1)
  }

  /// A setting list shorter than the export leaves the rest of the bed on, so a group written
  /// before these settings existed still exports with its music.
  @Test func bedScheduleLeavesUnsetSegmentsOn() {
    let schedule = MusicLoopFit.bedSchedule(
      [CaptionExportMusicSegment()], segments: Self.sixSegments(), rate: 30)
    #expect(schedule.count == 1)
    #expect(schedule[0].volume == 1)
  }

  /// The movie's own start is a segment's start: its fade in is heard there, not only at the
  /// joins between segments (user, 2026-11-26).
  @Test func bedScheduleFadesTheBedInAtTheMoviesStart() {
    let schedule = MusicLoopFit.bedSchedule(
      [CaptionExportMusicSegment(fadeIn: 0.35)], segments: Self.sixSegments(), rate: 30)
    #expect(schedule.count == 1)
    #expect(schedule[0].time == 0)
    #expect(schedule[0].volume == 1)
    #expect(schedule[0].rampFrom == 0)
    #expect(abs(schedule[0].rampLength - 0.35) < 0.001)
  }

  /// The movie's end is the last segment's end: its fade out is heard there too.
  @Test func bedScheduleFadesTheBedOutAtTheMoviesEnd() {
    var bed = [CaptionExportMusicSegment](repeating: CaptionExportMusicSegment(), count: 5)
    bed.append(CaptionExportMusicSegment(fadeOut: 0.35))
    let schedule = MusicLoopFit.bedSchedule(bed, segments: Self.sixSegments(), rate: 30)
    #expect(schedule.count == 2)
    #expect(abs(schedule[1].time - 35.65) < 0.001)
    #expect(schedule[1].volume == 0)
    #expect(schedule[1].rampFrom == 1)
    #expect(abs(schedule[1].rampLength - 0.35) < 0.001)
  }
}
