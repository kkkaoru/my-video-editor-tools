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

  @Test func theFitFindsTheMusicsRepeatWithinTheStretchItAllows() throws {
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
    #expect(abs(fit.length - 1) <= MusicLoopFit.maximumStretch)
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
    let plain = try CaptionBurnCommand(
      arguments: ["m.mp4", "p.json", "o.mp4"], directory: directory)
    #expect(plain.music == nil)
  }
}
