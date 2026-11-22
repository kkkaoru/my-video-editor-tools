import CoreML
import Foundation
import Testing

@testable import SeparationCore

/// First track is the window, second its negative; `swapsSecondCall` swaps them on the second window.
private final class FakeModel: WindowModel {
  let windowSizes: [Int]
  var seenWindows: [[Float]] = []
  var swapsSecondCall = false
  var result: [[Float]]?

  init(windowSamples: Int) { windowSizes = [windowSamples] }
  init(windowSizes: [Int]) { self.windowSizes = windowSizes }

  func tracks(of window: [Float]) throws -> [[Float]] {
    seenWindows.append(window)
    if let result { return result }
    let first = window
    let second = window.map { -$0 }
    return swapsSecondCall && seenWindows.count == 2 ? [second, first] : [first, second]
  }
}

private func withTemporaryFolder(_ body: (URL) throws -> Void) throws {
  let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
  try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
  try body(folder)
  try FileManager.default.removeItem(at: folder)
}

@Suite struct WaveFileTests {
  @Test func floatFileRoundTrips() throws {
    #expect(try WaveFile.samples(in: WaveFile.floatFile([0.25, -1.5])) == [0.25, -1.5])
  }

  @Test func floatFileHasTheExpectedHeader() {
    let file = WaveFile.floatFile([0])
    #expect(file.count == 48)
    #expect(Array(file[0..<4]) == Array("RIFF".utf8))
    #expect(Array(file[20..<22]) == [3, 0])
    #expect(Array(file[24..<28]) == [0x80, 0x3E, 0, 0])
  }

  @Test func readsPCMAndSkipsPaddedChunks() throws {
    var file = Data("RIFF\0\0\0\0WAVE".utf8)
    file.append(contentsOf: Array("LIST".utf8) + [1, 0, 0, 0, 9, 0])
    file.append(contentsOf: Array("fmt ".utf8) + [16, 0, 0, 0, 1, 0, 1, 0, 0x80, 0x3E, 0, 0])
    file.append(contentsOf: [0, 0, 0, 0, 2, 0, 16, 0])
    file.append(contentsOf: Array("data".utf8) + [4, 0, 0, 0, 0, 0x40, 0, 0x80])
    #expect(try WaveFile.samples(in: file) == [0.5, -1])
  }

  @Test func refusesWhatIsNotAWave() {
    #expect(throws: SeparationError.invalidWave("not a WAV file")) {
      try WaveFile.samples(in: Data("nope".utf8))
    }
  }

  @Test func refusesAnotherRate() {
    var file = WaveFile.floatFile([0])
    file[24] = 0x81
    #expect(throws: SeparationError.invalidWave("not 16 kHz mono audio")) {
      try WaveFile.samples(in: file)
    }
  }

  @Test func refusesAudioBeforeAFormat() {
    var file = Data("RIFF\0\0\0\0WAVE".utf8)
    file.append(contentsOf: Array("data".utf8) + [2, 0, 0, 0, 0, 0])
    #expect(throws: SeparationError.invalidWave("no audio in the WAV file")) {
      try WaveFile.samples(in: file)
    }
  }
}

@Suite struct ClipSeparatorTests {
  @Test func shortClipIsPaddedAndCutBack() throws {
    let model = FakeModel(windowSamples: 20_000)
    let tracks = try ClipSeparator(model: model).separate([0.5, -0.5])
    #expect(model.seenWindows[0].count == 20_000)
    #expect(Array(model.seenWindows[0][0..<3]) == [0.5, -0.5, 0])
    #expect(tracks[0].count == 2)
    #expect(tracks[1].count == 2)
  }

  @Test func padsToTheShortestLengthThatHoldsTheClip() throws {
    let model = FakeModel(windowSizes: [20_000, 24_000])
    _ = try ClipSeparator(model: model).separate(Array(repeating: 0.5, count: 2))
    _ = try ClipSeparator(model: model).separate(Array(repeating: 0.5, count: 21_000))
    #expect(model.seenWindows.map(\.count) == [20_000, 24_000])
  }

  @Test func longClipTakesTheLongestLengthAndItsLastWindowTheShortestThatHoldsIt() throws {
    let model = FakeModel(windowSizes: [20_000, 24_000])
    let tracks = try ClipSeparator(model: model).separate((0..<26_000).map { Float($0 % 7) - 3 })
    #expect(model.seenWindows.map(\.count) == [24_000, 20_000])
    #expect(tracks[0].count == 26_000)
  }

  @Test func restoresTheLevelOfTheInput() throws {
    let model = FakeModel(windowSamples: 20_000)
    model.result = [Array(repeating: 2, count: 20_000), Array(repeating: 4, count: 20_000)]
    let tracks = try ClipSeparator(model: model).separate([0.5, 0.5])
    #expect(tracks[0] == [0.5, 0.5])
    #expect(tracks[1] == [0.5, 0.5])
  }

  @Test func longClipIsWindowedWithAnOverlap() throws {
    let model = FakeModel(windowSamples: 24_000)
    let wave = (0..<30_000).map { Float($0 % 7) - 3 }
    let tracks = try ClipSeparator(model: model).separate(wave)
    #expect(model.seenWindows.count == 2)
    #expect(model.seenWindows[1][0] == wave[8_000])
    #expect(tracks[0].count == 30_000)
    #expect(tracks[1].count == 30_000)
  }

  @Test func keepsTrackOrderWhenAWindowSwaps() throws {
    let model = FakeModel(windowSamples: 24_000)
    model.swapsSecondCall = true
    let wave = (0..<30_000).map { Float($0 % 7) - 3 }
    let tracks = try ClipSeparator(model: model).separate(wave)
    #expect(tracks[0][29_999] == wave[29_999])
    #expect(tracks[1][29_999] == -wave[29_999])
  }

  @Test func silenceSkipsTheModel() throws {
    let model = FakeModel(windowSamples: 20_000)
    let tracks = try ClipSeparator(model: model).separate([0, 0, 0])
    #expect(model.seenWindows.isEmpty)
    #expect(tracks == [[0, 0, 0], [0, 0, 0]])
  }

  @Test func refusesAnEmptyClip() {
    #expect(throws: SeparationError.invalidWave("the clip has no samples")) {
      try ClipSeparator(model: FakeModel(windowSamples: 20_000)).separate([])
    }
  }

  @Test func refusesAWindowShorterThanTheOverlap() {
    #expect(throws: SeparationError.invalidModel("a window of 100 samples is too short")) {
      try ClipSeparator(model: FakeModel(windowSamples: 100)).separate([1])
    }
  }

  @Test func refusesAModelWithoutALength() {
    #expect(throws: SeparationError.invalidModel("a window of 0 samples is too short")) {
      try ClipSeparator(model: FakeModel(windowSizes: [])).separate([1])
    }
  }

  @Test func refusesTheWrongTracks() {
    let model = FakeModel(windowSamples: 20_000)
    model.result = [[1]]
    #expect(throws: SeparationError.invalidModel("expected two tracks of 20000 samples")) {
      try ClipSeparator(model: model).separate([1])
    }
  }

  @Test func refusesNotANumber() {
    let model = FakeModel(windowSamples: 20_000)
    model.result = [Array(repeating: .nan, count: 20_000), Array(repeating: 0, count: 20_000)]
    #expect(throws: SeparationError.invalidModel("the tracks are not finite numbers")) {
      try ClipSeparator(model: model).separate([1])
    }
  }
}

@Suite struct RunRequestTests {
  @Test func writesTracksAndReportsInOrder() throws {
    try withTemporaryFolder { folder in
      let clip = folder.appendingPathComponent("clip.wav")
      try WaveFile.floatFile([0.5, -0.5]).write(to: clip)
      let first = folder.appendingPathComponent("a.wav")
      let second = folder.appendingPathComponent("b.wav")
      let request = folder.appendingPathComponent("request.json")
      let json = #"{"library":"ignored","model":"m","runs_on":"cpu","clips":[{"input":"\#(clip.path)","outputs":["\#(first.path)","\#(second.path)"]}]}"#
      try Data(json.utf8).write(to: request)
      var lines: [String] = []
      try runRequest(
        at: request, loadModel: { _ in FakeModel(windowSamples: 20_000) }, report: { lines.append($0) })
      #expect(lines == ["separated 1/1"])
      #expect(try WaveFile.samples(in: Data(contentsOf: first)) == [0.5, -0.5])
      #expect(try WaveFile.samples(in: Data(contentsOf: second)) == [-0.5, 0.5])
    }
  }

  @Test func refusesMalformedJSON() throws {
    try withTemporaryFolder { folder in
      let request = folder.appendingPathComponent("request.json")
      try Data("{}".utf8).write(to: request)
      #expect(throws: SeparationError.self) {
        try runRequest(at: request, loadModel: { _ in FakeModel(windowSamples: 20_000) }, report: { _ in })
      }
    }
  }

  @Test func refusesAClipWithoutTwoOutputsBeforeLoading() throws {
    try withTemporaryFolder { folder in
      let request = folder.appendingPathComponent("request.json")
      try Data(#"{"model":"m","clips":[{"input":"x","outputs":["y"]}]}"#.utf8).write(to: request)
      var loads = 0
      #expect(throws: SeparationError.invalidRequest("x needs two outputs")) {
        try runRequest(
          at: request,
          loadModel: { _ in
            loads += 1
            return FakeModel(windowSamples: 20_000)
          },
          report: { _ in })
      }
      #expect(loads == 0)
    }
  }

  @Test func errorsDescribeThemselves() {
    #expect(SeparationError.invalidRequest("a").description == "separation request: a")
    #expect(SeparationError.invalidWave("b").description == "audio: b")
    #expect(SeparationError.invalidModel("c").description == "model: c")
  }
}

/// Tiny real models from `make_fixtures.py`: both tracks are the input.
private enum TinyModel {
  static let twoTracks = "CAQSKwoSCgR3YXZlGgoqCAoCASAQoIAEUhUKBnRyYWNrcxoLKgkKAwIBIBCggASiH0wKHgoGZXhwYW5kEgR3YXZlGghleHBhbmRlZKpGAwoBAAomCgV0d2ljZRIIZXhwYW5kZWQSCGV4cGFuZGVkGgZ0cmFja3OiPQAoATAB"
  static let wrongInput = "CAQSKQoRCgR3YXZlGgkqBwoBIBCggARSFAoGdHJhY2tzGgoqCAoCAiAQoIAEoh9MCh4KBmV4cGFuZBIEd2F2ZRoIZXhwYW5kZWSqRgMKAQAKJgoFdHdpY2USCGV4cGFuZGVkEghleHBhbmRlZBoGdHJhY2tzoj0AKAEwAQ=="
  static let wrongOutput = "CAQSKgoSCgR3YXZlGgoqCAoCASAQoIAEUhQKBnRyYWNrcxoKKggKAgIgEKCABKIfJAoeCgV0d2ljZRIEd2F2ZRIEd2F2ZRoGdHJhY2tzoj0AKAEwAQ=="
  static let samples = 32
  /// `make_fixtures.py`"s ML program with functions of 24 and 32 samples: Manifest.json, model.mlmodel.
  static let lengths = ["ewogICAgImZpbGVGb3JtYXRWZXJzaW9uIjogIjEuMC4wIiwKICAgICJpdGVtSW5mb0VudHJpZXMiOiB7CiAgICAgICAgIjZBMEE2NTAyLTZENUMtNEE4My1BNjk5LTU3MkI2RkU3QUIzNCI6IHsKICAgICAgICAgICAgImF1dGhvciI6ICJjb20uYXBwbGUuQ29yZU1MIiwKICAgICAgICAgICAgImRlc2NyaXB0aW9uIjogIkNvcmVNTCBNb2RlbCBXZWlnaHRzIiwKICAgICAgICAgICAgIm5hbWUiOiAid2VpZ2h0cyIsCiAgICAgICAgICAgICJwYXRoIjogImNvbS5hcHBsZS5Db3JlTUwvd2VpZ2h0cyIKICAgICAgICB9LAogICAgICAgICJDOTJGOUExQy1FN0JCLTQ5NEYtQjM3RC1FMUFGOUJERDFGMjMiOiB7CiAgICAgICAgICAgICJhdXRob3IiOiAiY29tLmFwcGxlLkNvcmVNTCIsCiAgICAgICAgICAgICJkZXNjcmlwdGlvbiI6ICJDb3JlTUwgTW9kZWwgU3BlY2lmaWNhdGlvbiIsCiAgICAgICAgICAgICJuYW1lIjogIm1vZGVsLm1sbW9kZWwiLAogICAgICAgICAgICAicGF0aCI6ICJjb20uYXBwbGUuQ29yZU1ML21vZGVsLm1sbW9kZWwiCiAgICAgICAgfQogICAgfSwKICAgICJyb290TW9kZWxJZGVudGlmaWVyIjogIkM5MkY5QTFDLUU3QkItNDk0Ri1CMzdELUUxQUY5QkREMUYyMyIKfQo=", "CAkSaaIBLwoCczASEgoEd2F2ZRoKKggKAgEYEKCABBoVCgZ0cmFja3MaCyoJCgMCARgQoIAEogEvCgJzMRISCgR3YXZlGgoqCAoCASAQoIAEGhUKBnRyYWNrcxoLKgkKAwIBIBCggASqAQJzMLIfsg4IARKVBwoCczASjgcKGgoEd2F2ZRISChAICxACGgQKAggBGgQKAggYEgdDb3JlTUw4GuYGCgdDb3JlTUw4EtoGEgZ0cmFja3MaeQoFY29uc3QaJAoUZXhwYW5kX2RpbXNfMF9heGVzXzASDAoKCBcQARoECgIIASoeCgN2YWwSFxIMCgoIFxABGgQKAggBGgcKBRIDCgEAKioKBG5hbWUSIhIECgIIAhoaChgiFgoUZXhwYW5kX2RpbXNfMF9heGVzXzAajgEKC2V4cGFuZF9kaW1zEg0KAXgSCAoGCgR3YXZlEiAKBGF4ZXMSGAoWChRleHBhbmRfZGltc18wX2F4ZXNfMBopCg1leHBhbmRfZGltc18wEhgKFggLEAMaBAoCCAEaBAoCCAEaBAoCCBgqIwoEbmFtZRIbEgQKAggCGhMKESIPCg1leHBhbmRfZGltc18wGlYKBWNvbnN0GhEKCW11bF8wX3lfMBIECgIICyoZCgN2YWwSEhIECgIICxoKCggKBgoEAACAvyofCgRuYW1lEhcSBAoCCAIaDwoNIgsKCW11bF8wX3lfMBpxCgNtdWwSFgoBeBIRCg8KDWV4cGFuZF9kaW1zXzASEgoBeRINCgsKCW11bF8wX3lfMBohCgVtdWxfMBIYChYICxADGgQKAggBGgQKAggBGgQKAggYKhsKBG5hbWUSExIECgIIAhoLCgkiBwoFbXVsXzAaWwoFY29uc3QaFQoNdHJhY2tzX2F4aXNfMBIECgIIFyoWCgN2YWwSDxIECgIIFxoHCgUSAwoBACojCgRuYW1lEhsSBAoCCAIaEwoRIg8KDXRyYWNrc19heGlzXzAaZwoFY29uc3QaGwoTdHJhY2tzX2ludGVybGVhdmVfMBIECgIIASoWCgN2YWwSDxIECgIIARoHCgUaAwoBACopCgRuYW1lEiESBAoCCAIaGQoXIhUKE3RyYWNrc19pbnRlcmxlYXZlXzAasgEKBmNvbmNhdBIlCgppbnRlcmxlYXZlEhcKFQoTdHJhY2tzX2ludGVybGVhdmVfMBIZCgRheGlzEhEKDwoNdHJhY2tzX2F4aXNfMBIkCgZ2YWx1ZXMSGgoPCg1leHBhbmRfZGltc18wCgcKBW11bF8wGiIKBnRyYWNrcxIYChYICxADGgQKAggCGgQKAggBGgQKAggYKhwKBG5hbWUSFBIECgIIAhoMCgoiCAoGdHJhY2tzEpUHCgJzMRKOBwoaCgR3YXZlEhIKEAgLEAIaBAoCCAEaBAoCCCASB0NvcmVNTDga5gYKB0NvcmVNTDgS2gYSBnRyYWNrcxp5CgVjb25zdBokChRleHBhbmRfZGltc18wX2F4ZXNfMBIMCgoIFxABGgQKAggBKh4KA3ZhbBIXEgwKCggXEAEaBAoCCAEaBwoFEgMKAQAqKgoEbmFtZRIiEgQKAggCGhoKGCIWChRleHBhbmRfZGltc18wX2F4ZXNfMBqOAQoLZXhwYW5kX2RpbXMSDQoBeBIICgYKBHdhdmUSIAoEYXhlcxIYChYKFGV4cGFuZF9kaW1zXzBfYXhlc18wGikKDWV4cGFuZF9kaW1zXzASGAoWCAsQAxoECgIIARoECgIIARoECgIIICojCgRuYW1lEhsSBAoCCAIaEwoRIg8KDWV4cGFuZF9kaW1zXzAaVgoFY29uc3QaEQoJbXVsXzBfeV8wEgQKAggLKhkKA3ZhbBISEgQKAggLGgoKCAoGCgQAAIC/Kh8KBG5hbWUSFxIECgIIAhoPCg0iCwoJbXVsXzBfeV8wGnEKA211bBIWCgF4EhEKDwoNZXhwYW5kX2RpbXNfMBISCgF5Eg0KCwoJbXVsXzBfeV8wGiEKBW11bF8wEhgKFggLEAMaBAoCCAEaBAoCCAEaBAoCCCAqGwoEbmFtZRITEgQKAggCGgsKCSIHCgVtdWxfMBpbCgVjb25zdBoVCg10cmFja3NfYXhpc18wEgQKAggXKhYKA3ZhbBIPEgQKAggXGgcKBRIDCgEAKiMKBG5hbWUSGxIECgIIAhoTChEiDwoNdHJhY2tzX2F4aXNfMBpnCgVjb25zdBobChN0cmFja3NfaW50ZXJsZWF2ZV8wEgQKAggBKhYKA3ZhbBIPEgQKAggBGgcKBRoDCgEAKikKBG5hbWUSIRIECgIIAhoZChciFQoTdHJhY2tzX2ludGVybGVhdmVfMBqyAQoGY29uY2F0EiUKCmludGVybGVhdmUSFwoVChN0cmFja3NfaW50ZXJsZWF2ZV8wEhkKBGF4aXMSEQoPCg10cmFja3NfYXhpc18wEiQKBnZhbHVlcxIaCg8KDWV4cGFuZF9kaW1zXzAKBwoFbXVsXzAaIgoGdHJhY2tzEhgKFggLEAMaBAoCCAIaBAoCCAEaBAoCCCAqHAoEbmFtZRIUEgQKAggCGgwKCiIICgZ0cmFja3M="]
  /// Two functions of 32 samples each.
  static let sameLength = ["ewogICAgImZpbGVGb3JtYXRWZXJzaW9uIjogIjEuMC4wIiwKICAgICJpdGVtSW5mb0VudHJpZXMiOiB7CiAgICAgICAgIjhCNTc0QTY0LUEyQTYtNEZGRi1BQTUwLUQ4OTkyMkMyMEQ4QSI6IHsKICAgICAgICAgICAgImF1dGhvciI6ICJjb20uYXBwbGUuQ29yZU1MIiwKICAgICAgICAgICAgImRlc2NyaXB0aW9uIjogIkNvcmVNTCBNb2RlbCBTcGVjaWZpY2F0aW9uIiwKICAgICAgICAgICAgIm5hbWUiOiAibW9kZWwubWxtb2RlbCIsCiAgICAgICAgICAgICJwYXRoIjogImNvbS5hcHBsZS5Db3JlTUwvbW9kZWwubWxtb2RlbCIKICAgICAgICB9LAogICAgICAgICI5RDJFQTkxMC0zQjZGLTQwODQtQjJBQS04MDlFQjc3NzNEOTEiOiB7CiAgICAgICAgICAgICJhdXRob3IiOiAiY29tLmFwcGxlLkNvcmVNTCIsCiAgICAgICAgICAgICJkZXNjcmlwdGlvbiI6ICJDb3JlTUwgTW9kZWwgV2VpZ2h0cyIsCiAgICAgICAgICAgICJuYW1lIjogIndlaWdodHMiLAogICAgICAgICAgICAicGF0aCI6ICJjb20uYXBwbGUuQ29yZU1ML3dlaWdodHMiCiAgICAgICAgfQogICAgfSwKICAgICJyb290TW9kZWxJZGVudGlmaWVyIjogIjhCNTc0QTY0LUEyQTYtNEZGRi1BQTUwLUQ4OTkyMkMyMEQ4QSIKfQo=", "CAkSaaIBLwoCczASEgoEd2F2ZRoKKggKAgEgEKCABBoVCgZ0cmFja3MaCyoJCgMCASAQoIAEogEvCgJzMRISCgR3YXZlGgoqCAoCASAQoIAEGhUKBnRyYWNrcxoLKgkKAwIBIBCggASqAQJzMLIfsg4IARKVBwoCczASjgcKGgoEd2F2ZRISChAICxACGgQKAggBGgQKAgggEgdDb3JlTUw4GuYGCgdDb3JlTUw4EtoGEgZ0cmFja3MaeQoFY29uc3QaJAoUZXhwYW5kX2RpbXNfMF9heGVzXzASDAoKCBcQARoECgIIASoeCgN2YWwSFxIMCgoIFxABGgQKAggBGgcKBRIDCgEAKioKBG5hbWUSIhIECgIIAhoaChgiFgoUZXhwYW5kX2RpbXNfMF9heGVzXzAajgEKC2V4cGFuZF9kaW1zEg0KAXgSCAoGCgR3YXZlEiAKBGF4ZXMSGAoWChRleHBhbmRfZGltc18wX2F4ZXNfMBopCg1leHBhbmRfZGltc18wEhgKFggLEAMaBAoCCAEaBAoCCAEaBAoCCCAqIwoEbmFtZRIbEgQKAggCGhMKESIPCg1leHBhbmRfZGltc18wGlYKBWNvbnN0GhEKCW11bF8wX3lfMBIECgIICyoZCgN2YWwSEhIECgIICxoKCggKBgoEAACAvyofCgRuYW1lEhcSBAoCCAIaDwoNIgsKCW11bF8wX3lfMBpxCgNtdWwSFgoBeBIRCg8KDWV4cGFuZF9kaW1zXzASEgoBeRINCgsKCW11bF8wX3lfMBohCgVtdWxfMBIYChYICxADGgQKAggBGgQKAggBGgQKAgggKhsKBG5hbWUSExIECgIIAhoLCgkiBwoFbXVsXzAaWwoFY29uc3QaFQoNdHJhY2tzX2F4aXNfMBIECgIIFyoWCgN2YWwSDxIECgIIFxoHCgUSAwoBACojCgRuYW1lEhsSBAoCCAIaEwoRIg8KDXRyYWNrc19heGlzXzAaZwoFY29uc3QaGwoTdHJhY2tzX2ludGVybGVhdmVfMBIECgIIASoWCgN2YWwSDxIECgIIARoHCgUaAwoBACopCgRuYW1lEiESBAoCCAIaGQoXIhUKE3RyYWNrc19pbnRlcmxlYXZlXzAasgEKBmNvbmNhdBIlCgppbnRlcmxlYXZlEhcKFQoTdHJhY2tzX2ludGVybGVhdmVfMBIZCgRheGlzEhEKDwoNdHJhY2tzX2F4aXNfMBIkCgZ2YWx1ZXMSGgoPCg1leHBhbmRfZGltc18wCgcKBW11bF8wGiIKBnRyYWNrcxIYChYICxADGgQKAggCGgQKAggBGgQKAgggKhwKBG5hbWUSFBIECgIIAhoMCgoiCAoGdHJhY2tzEpUHCgJzMRKOBwoaCgR3YXZlEhIKEAgLEAIaBAoCCAEaBAoCCCASB0NvcmVNTDga5gYKB0NvcmVNTDgS2gYSBnRyYWNrcxp5CgVjb25zdBokChRleHBhbmRfZGltc18wX2F4ZXNfMBIMCgoIFxABGgQKAggBKh4KA3ZhbBIXEgwKCggXEAEaBAoCCAEaBwoFEgMKAQAqKgoEbmFtZRIiEgQKAggCGhoKGCIWChRleHBhbmRfZGltc18wX2F4ZXNfMBqOAQoLZXhwYW5kX2RpbXMSDQoBeBIICgYKBHdhdmUSIAoEYXhlcxIYChYKFGV4cGFuZF9kaW1zXzBfYXhlc18wGikKDWV4cGFuZF9kaW1zXzASGAoWCAsQAxoECgIIARoECgIIARoECgIIICojCgRuYW1lEhsSBAoCCAIaEwoRIg8KDWV4cGFuZF9kaW1zXzAaVgoFY29uc3QaEQoJbXVsXzBfeV8wEgQKAggLKhkKA3ZhbBISEgQKAggLGgoKCAoGCgQAAIC/Kh8KBG5hbWUSFxIECgIIAhoPCg0iCwoJbXVsXzBfeV8wGnEKA211bBIWCgF4EhEKDwoNZXhwYW5kX2RpbXNfMBISCgF5Eg0KCwoJbXVsXzBfeV8wGiEKBW11bF8wEhgKFggLEAMaBAoCCAEaBAoCCAEaBAoCCCAqGwoEbmFtZRITEgQKAggCGgsKCSIHCgVtdWxfMBpbCgVjb25zdBoVCg10cmFja3NfYXhpc18wEgQKAggXKhYKA3ZhbBIPEgQKAggXGgcKBRIDCgEAKiMKBG5hbWUSGxIECgIIAhoTChEiDwoNdHJhY2tzX2F4aXNfMBpnCgVjb25zdBobChN0cmFja3NfaW50ZXJsZWF2ZV8wEgQKAggBKhYKA3ZhbBIPEgQKAggBGgcKBRoDCgEAKikKBG5hbWUSIRIECgIIAhoZChciFQoTdHJhY2tzX2ludGVybGVhdmVfMBqyAQoGY29uY2F0EiUKCmludGVybGVhdmUSFwoVChN0cmFja3NfaW50ZXJsZWF2ZV8wEhkKBGF4aXMSEQoPCg10cmFja3NfYXhpc18wEiQKBnZhbHVlcxIaCg8KDWV4cGFuZF9kaW1zXzAKBwoFbXVsXzAaIgoGdHJhY2tzEhgKFggLEAMaBAoCCAIaBAoCCAEaBAoCCCAqHAoEbmFtZRIUEgQKAggCGgwKCiIICgZ0cmFja3M="]

  static func package(_ files: [String], in folder: URL) throws -> URL {
    let package = folder.appendingPathComponent("tiny.mlpackage")
    let model = package.appendingPathComponent("Data/com.apple.CoreML")
    // the manifest lists the (empty) weights folder too
    try FileManager.default.createDirectory(at: model.appendingPathComponent("weights"), withIntermediateDirectories: true)
    try #require(Data(base64Encoded: files[0])).write(to: package.appendingPathComponent("Manifest.json"))
    try #require(Data(base64Encoded: files[1])).write(to: model.appendingPathComponent("model.mlmodel"))
    return package
  }

  static func file(_ base64: String, in folder: URL) throws -> URL {
    let file = folder.appendingPathComponent("tiny.mlmodel")
    try #require(Data(base64Encoded: base64)).write(to: file)
    return file
  }
}

@Suite struct CoreMLWindowModelTests {
  @Test func compilesRunsAndRemovesItsCopy() throws {
    try withTemporaryFolder { folder in
      let source = try TinyModel.file(TinyModel.twoTracks, in: folder)
      let model = try CoreMLWindowModel(source: source, compilingIn: folder)
      let compiled = folder.appendingPathComponent("separation.mlmodelc")
      #expect(FileManager.default.fileExists(atPath: compiled.path))
      #expect(model.windowSizes == [TinyModel.samples])
      let window = (0..<TinyModel.samples).map(Float.init)
      #expect(try model.tracks(of: window) == [window, window])
      try model.removeCompiled()
      #expect(!FileManager.default.fileExists(atPath: compiled.path))
    }
  }

  @Test func replacesACopyAKilledRunLeft() throws {
    try withTemporaryFolder { folder in
      let source = try TinyModel.file(TinyModel.twoTracks, in: folder)
      let compiled = folder.appendingPathComponent("separation.mlmodelc")
      try FileManager.default.createDirectory(at: compiled, withIntermediateDirectories: true)
      let model = try CoreMLWindowModel(source: source, compilingIn: folder)
      #expect(model.windowSizes == [TinyModel.samples])
    }
  }

  @Test func loadsACompiledModelAsItIsAndLeavesItThere() throws {
    try withTemporaryFolder { folder in
      let compiled = try MLModel.compileModel(at: TinyModel.file(TinyModel.twoTracks, in: folder))
      let model = try CoreMLWindowModel(source: compiled, compilingIn: folder)
      try model.removeCompiled()
      #expect(FileManager.default.fileExists(atPath: compiled.path))
      try FileManager.default.removeItem(at: compiled)
    }
  }

  @Test func loadsEachFunctionOfAPackageAtItsLength() throws {
    try withTemporaryFolder { folder in
      let model = try CoreMLWindowModel(source: TinyModel.package(TinyModel.lengths, in: folder), compilingIn: folder)
      #expect(model.windowSizes == [24, TinyModel.samples])
      let short = (0..<24).map(Float.init)
      #expect(try model.tracks(of: short) == [short, short.map { -$0 }])
      let long = (0..<TinyModel.samples).map(Float.init)
      #expect(try model.tracks(of: long) == [long, long.map { -$0 }])
      #expect(throws: SeparationError.invalidModel("no function takes 10 samples")) {
        try model.tracks(of: Array(repeating: 0, count: 10))
      }
      try model.removeCompiled()
    }
  }

  @Test func refusesTwoFunctionsOfOneLength() throws {
    try withTemporaryFolder { folder in
      let source = try TinyModel.package(TinyModel.sameLength, in: folder)
      #expect(throws: SeparationError.invalidModel("two functions take 32 samples")) {
        try CoreMLWindowModel(source: source, compilingIn: folder)
      }
    }
  }

  @Test func refusesAnInputThatIsNotOneWindow() throws {
    try withTemporaryFolder { folder in
      let source = try TinyModel.file(TinyModel.wrongInput, in: folder)
      #expect(throws: SeparationError.self) {
        try CoreMLWindowModel(source: source, compilingIn: folder)
      }
    }
  }

  @Test func refusesAnOutputThatIsNotTwoTracks() throws {
    try withTemporaryFolder { folder in
      let source = try TinyModel.file(TinyModel.wrongOutput, in: folder)
      let model = try CoreMLWindowModel(source: source, compilingIn: folder)
      #expect(throws: SeparationError.self) {
        try model.tracks(of: Array(repeating: 0, count: TinyModel.samples))
      }
    }
  }
}
