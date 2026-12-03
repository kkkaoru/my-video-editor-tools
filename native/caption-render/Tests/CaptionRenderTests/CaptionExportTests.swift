import AVFoundation
import CoreVideo
import Foundation
import Synchronization
import Testing

@testable import CaptionRender

/// Synthetic movies and plans under the checkout's ignored `edits/work` (never the OS temp).
enum Synthetic {
  static let root = URL(fileURLWithPath: #filePath)
    .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    .deletingLastPathComponent().deletingLastPathComponent()
    .appendingPathComponent("edits/work/caption-render/test-output")
  static let grey: UInt8 = 128

  static func directory() throws -> URL {
    let url = root.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
  }

  static func remove(_ url: URL) {
    do {
      try FileManager.default.removeItem(at: url)
    } catch {
      Issue.record(error)
    }
  }

  static func plan(
    width: Int = 320, burned: Bool = false, nameplate: String = "null"
  ) -> Data {
    Data(
      """
      {"version": 1, "clock": "delivery", "movie": "movie.mp4", "burned": \(burned),
       "width": \(width), "height": 240, "rate": 30, "frames": 30,
       "style": {"fontName": "HiraginoSans-W6", "fontSize": 60, "faceGrow": 0.3,
         "keyline": 1.4, "whiteBorder": 6, "rim": 8, "shadowOpacity": 0.7, "shadowOffsetY": 6,
         "shadowSigma": 2, "gradientTop": "#97D8F7", "gradientBottom": "#2FB0EE",
         "topLocation": 0.27, "bottomLocation": 0.39, "outputGamma": 1.961},
       "titles": [{"text": "口", "startFrame": 5, "endFrame": 25, "x": 0, "y": -20,
         "graphemeFrames": [5]}],
       "nameplate": \(nameplate)}
      """.utf8)
  }

  /// A one-second 320x240 30 fps mid-grey H.264 movie, with a silent AAC track when `audio`.
  static func movie(
    in directory: URL, audio: Bool = true, tone: Bool = false,
    frameDuration: CMTime = CMTime(value: 1, timescale: 30)
  ) async throws -> URL {
    let video = directory.appendingPathComponent(audio ? "video-only.mp4" : "movie.mp4")
    let writer = try AVAssetWriter(outputURL: video, fileType: .mp4)
    let input = AVAssetWriterInput(
      mediaType: .video,
      outputSettings: [
        AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: 320, AVVideoHeightKey: 240,
      ])
    let adaptor = AVAssetWriterInputPixelBufferAdaptor(
      assetWriterInput: input,
      sourcePixelBufferAttributes: [
        kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
        kCVPixelBufferWidthKey as String: 320, kCVPixelBufferHeightKey as String: 240,
      ])
    writer.add(input)
    #expect(writer.startWriting())
    writer.startSession(atSourceTime: .zero)
    for frame in 0..<30 {
      while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
      let pool = try #require(adaptor.pixelBufferPool)
      var allocated: CVPixelBuffer?
      CVPixelBufferPoolCreatePixelBuffer(nil, pool, &allocated)
      let buffer = try #require(allocated)
      try fill(buffer, grey)
      #expect(
        adaptor.append(
          buffer, withPresentationTime: CMTimeMultiply(frameDuration, multiplier: Int32(frame))))
    }
    input.markAsFinished()
    await writer.finishWriting()
    #expect(writer.status == .completed)
    guard audio else { return video }
    let sound = directory.appendingPathComponent("silence.m4a")
    if tone { try sine(sound) } else { try silence(sound) }
    // Remux both streams untouched (an export session refuses this pair with -12780).
    let movie = directory.appendingPathComponent("movie.mp4")
    let muxer = try AVAssetWriter(outputURL: movie, fileType: .mp4)
    var pairs: [(AVAssetReaderTrackOutput, AVAssetWriterInput, AVAssetReader)] = []
    for (url, type) in [(video, AVMediaType.video), (sound, AVMediaType.audio)] {
      let asset = AVURLAsset(url: url)
      let track = try #require(try await asset.loadTracks(withMediaType: type).first)
      let hint = try #require(try await track.load(.formatDescriptions).first)
      let reader = try AVAssetReader(asset: asset)
      // Keep the movie one second long, as its video is.
      reader.timeRange = CMTimeRange(start: .zero, duration: CMTime(value: 1, timescale: 1))
      let output = AVAssetReaderTrackOutput(track: track, outputSettings: nil)
      reader.add(output)
      let input = AVAssetWriterInput(mediaType: type, outputSettings: nil, sourceFormatHint: hint)
      muxer.add(input)
      #expect(reader.startReading())
      pairs.append((output, input, reader))
    }
    #expect(muxer.startWriting())
    muxer.startSession(atSourceTime: .zero)
    var open = Set(pairs.indices)
    while !open.isEmpty {
      var moved = false
      for index in open where pairs[index].1.isReadyForMoreMediaData {
        moved = true
        if let sample = pairs[index].0.copyNextSampleBuffer() {
          #expect(pairs[index].1.append(sample))
        } else {
          pairs[index].1.markAsFinished()
          open.remove(index)
        }
      }
      if !moved { try await Task.sleep(for: .milliseconds(2)) }
    }
    await muxer.finishWriting()
    #expect(muxer.status == .completed)
    return movie
  }

  /// One second of stereo AAC silence; the file is closed when this returns.
  static func silence(_ url: URL) throws {
    let format = try #require(AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 2))
    let file = try AVAudioFile(
      forWriting: url,
      settings: [
        AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 48_000, AVNumberOfChannelsKey: 2,
      ])
    let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 48_000))
    buffer.frameLength = 48_000
    try file.write(from: buffer)
  }

  /// A second of 440 Hz at half scale, so a mute in the written movie can be heard in the samples.
  static func sine(_ url: URL) throws {
    let format = try #require(AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 2))
    let file = try AVAudioFile(
      forWriting: url,
      settings: [
        AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 48_000, AVNumberOfChannelsKey: 2,
      ])
    let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 48_000))
    buffer.frameLength = 48_000
    let rows = try #require(buffer.floatChannelData)
    for index in 0..<48_000 {
      let value = Float(0.5 * sin(2 * Double.pi * 440 * Double(index) / 48_000))
      for channel in 0..<2 { rows[channel][index] = value }
    }
    try file.write(from: buffer)
  }

  /// The movie's sound in `seconds`, as an RMS in dBFS, so a mute is measured, not assumed.
  static func loudness(_ url: URL, _ start: Double, _ end: Double) async throws -> Double {
    let asset = AVURLAsset(url: url)
    let track = try #require(try await asset.loadTracks(withMediaType: .audio).first)
    let reader = try AVAssetReader(asset: asset)
    reader.timeRange = CMTimeRange(
      start: CMTime(seconds: start, preferredTimescale: 48_000),
      duration: CMTime(seconds: end - start, preferredTimescale: 48_000))
    let output = AVAssetReaderTrackOutput(
      track: track,
      outputSettings: [
        AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: 48_000,
        AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 32, AVLinearPCMIsFloatKey: true,
      ])
    reader.add(output)
    #expect(reader.startReading())
    var total = 0.0
    var count = 0
    while let sample = output.copyNextSampleBuffer() {
      guard let block = CMSampleBufferGetDataBuffer(sample) else { continue }
      let bytes = CMBlockBufferGetDataLength(block)
      var chunk = [Float](repeating: 0, count: bytes / MemoryLayout<Float>.size)
      #expect(
        chunk.withUnsafeMutableBytes {
          CMBlockBufferCopyDataBytes(
            block, atOffset: 0, dataLength: bytes, destination: $0.baseAddress!)
        } == kCMBlockBufferNoErr)
      for value in chunk { total += Double(value) * Double(value) }
      count += chunk.count
    }
    guard count > 0 else { return -.infinity }
    return 10 * log10(total / Double(count))
  }

  /// Sets every pixel of a 32BGRA buffer to an opaque grey.
  static func fill(_ buffer: CVPixelBuffer, _ value: UInt8) throws {
    CVPixelBufferLockBaseAddress(buffer, [])
    defer { CVPixelBufferUnlockBaseAddress(buffer, []) }
    let base = try #require(CVPixelBufferGetBaseAddress(buffer))
    let count = CVPixelBufferGetBytesPerRow(buffer) * CVPixelBufferGetHeight(buffer)
    let pixels = base.bindMemory(to: UInt8.self, capacity: count)
    for index in 0..<count { pixels[index] = index % 4 == 3 ? 255 : value }
  }

  /// BGRA bytes of every decoded frame of `movie`.
  static func frames(_ movie: URL) async throws -> [[UInt8]] {
    let asset = AVURLAsset(url: movie)
    let track = try #require(try await asset.loadTracks(withMediaType: .video).first)
    let reader = try AVAssetReader(asset: asset)
    let output = AVAssetReaderTrackOutput(
      track: track,
      outputSettings: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA])
    reader.add(output)
    #expect(reader.startReading())
    var result: [[UInt8]] = []
    while let sample = output.copyNextSampleBuffer() {
      let buffer = try #require(CMSampleBufferGetImageBuffer(sample))
      CVPixelBufferLockBaseAddress(buffer, .readOnly)
      defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
      let rowBytes = CVPixelBufferGetBytesPerRow(buffer)
      let height = CVPixelBufferGetHeight(buffer)
      let width = CVPixelBufferGetWidth(buffer)
      let base = try #require(CVPixelBufferGetBaseAddress(buffer))
      let pixels = base.bindMemory(to: UInt8.self, capacity: rowBytes * height)
      var frame: [UInt8] = []
      for y in 0..<height {
        for x in 0..<(width * 4) { frame.append(pixels[y * rowBytes + x]) }
      }
      result.append(frame)
    }
    return result
  }

  /// Pixels clearly off the grey background.
  static func marked(_ frame: [UInt8]) -> Int {
    stride(from: 0, to: frame.count, by: 4).count { abs(Int(frame[$0 + 1]) - Int(grey)) > 40 }
  }
}

struct CaptionExportTests {
  @Test func burnsTheWholeMovieWithItsAudio() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory)
    let plan = try CaptionPlan.decode(Synthetic.plan())
    let output = directory.appendingPathComponent("burned.mp4")
    let report = try await CaptionExport.export(
      movie: movie, plan: plan, ranges: nil, output: output)
    #expect(report.frames == 30 && report.duration == 1 && report.output == output.path)
    #expect(
      report.ranges == [
        CaptionExportSegment(start: 0, end: 1, startFrame: 0, endFrame: 30, outputFrame: 0)
      ])
    let asset = AVURLAsset(url: output)
    #expect(try await asset.loadTracks(withMediaType: .audio).count == 1)
    let frames = try await Synthetic.frames(output)
    #expect(frames.count == 30)
    #expect(Synthetic.marked(frames[2]) == 0)
    #expect(Synthetic.marked(frames[10]) > 500)
    #expect(Synthetic.marked(frames[27]) == 0)
    let left = try FileManager.default.contentsOfDirectory(atPath: directory.path)
    #expect(!left.contains { $0.contains(".partial-") })
    await #expect(throws: CaptionRenderError.invalid("Refusing to overwrite \(output.path)")) {
      try await CaptionExport.export(movie: movie, plan: plan, ranges: nil, output: output)
    }
  }

  @Test func joinsRangesInTheGivenOrderWithEachFramesOwnCaptions() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: false)
    let plan = try CaptionPlan.decode(Synthetic.plan())
    let output = directory.appendingPathComponent("ranges.mp4")
    let progress = Counter()
    let report = try await CaptionExport.export(
      movie: movie, plan: plan,
      // Later first, then earlier, then overlapping the first.
      ranges: [
        CaptionExportRange(start: 0.1, end: 0.3), CaptionExportRange(start: 0, end: 0.1),
        CaptionExportRange(start: 0.1, end: 0.2),
      ],
      fill: CaptionFill(top: "#FF0000", bottom: "#00FF00", gradient: false),
      shadow: CaptionShadow(colour: "#FFFF00", offsetY: 12, sigma: 0, opacity: 1),
      output: output, codec: .hevc, progress: { done, total in progress.add(done, total) })
    #expect(report.frames == 12 && report.ranges.map(\.outputFrame) == [0, 6, 9])
    let last = try #require(progress.last)
    #expect(last == (12, 12))
    #expect(try await AVURLAsset(url: output).loadTracks(withMediaType: .audio).isEmpty)
    let frames = try await Synthetic.frames(output)
    #expect(
      frames.map(Synthetic.marked).map { $0 > 0 } == [
        false, false, true, true, true, true, false, false, false, false, false, true,
      ])
  }

  @Test func drawsTheNameplateUnderTheCaptions() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: false)
    let plan = try CaptionPlan.decode(Synthetic.plan())
    let plate = MotionCaptionBitmap(
      originX: 0, originY: 0, width: 320, height: 240,
      rgba: (0..<(320 * 240)).flatMap {
        $0 < 320 * 20 ? [255, 255, 255, 255] : [0, 0, 0, 0] as [UInt8]
      })
    let output = directory.appendingPathComponent("plate.mp4")
    _ = try await CaptionExport.export(
      movie: movie, plan: plan, ranges: [CaptionExportRange(start: 0, end: 0.1)], nameplate: plate,
      output: output)
    let first = try #require(try await Synthetic.frames(output).first)
    #expect(first[(5 * 320 + 100) * 4 + 1] > 240)
    let small = MotionCaptionBitmap(
      originX: 0, originY: 0, width: 1, height: 1, rgba: [0, 0, 0, 0])
    await #expect(throws: CaptionRenderError.invalid("The nameplate is not on the plan's canvas")) {
      try await CaptionExport.export(
        movie: movie, plan: plan, ranges: nil, nameplate: small,
        output: directory.appendingPathComponent("never.mp4"))
    }
  }

  @Test func refusesMoviesAndPlansThatDoNotMatch() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: false)
    let output = directory.appendingPathComponent("never.mp4")
    await #expect(
      throws: CaptionRenderError.invalid("The plan's movie already has its captions burned in")
    ) {
      try await CaptionExport.export(
        movie: movie, plan: try CaptionPlan.decode(Synthetic.plan(burned: true)), ranges: nil,
        output: output)
    }
    await #expect(throws: CaptionRenderError.self) {
      try await CaptionExport.export(
        movie: movie, plan: try CaptionPlan.decode(Synthetic.plan(width: 640)), ranges: nil,
        output: output)
    }
    await #expect(throws: CaptionRenderError.self) {
      try await CaptionExport.export(
        movie: directory.appendingPathComponent("missing.mp4"),
        plan: try CaptionPlan.decode(Synthetic.plan()), ranges: nil, output: output)
    }
    await #expect(throws: CaptionRenderError.self) {
      let text = directory.appendingPathComponent("plan.json")
      try Synthetic.plan().write(to: text)
      return try await CaptionExport.export(
        movie: text, plan: try CaptionPlan.decode(Synthetic.plan()), ranges: nil, output: output)
    }
    #expect(!FileManager.default.fileExists(atPath: output.path))
  }

  @Test func neverOverwritesAnOutputThatAppearsMeanwhile() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: false)
    let output = directory.appendingPathComponent("raced.mp4")
    let path = output.path
    await #expect(throws: CaptionRenderError.invalid("Refusing to overwrite \(path)")) {
      try await CaptionExport.export(
        movie: movie, plan: try CaptionPlan.decode(Synthetic.plan()),
        ranges: [CaptionExportRange(start: 0, end: 0.1)], output: output,
        progress: { done, _ in
          if done == 1 { FileManager.default.createFile(atPath: path, contents: Data("x".utf8)) }
        })
    }
    #expect(try Data(contentsOf: output) == Data("x".utf8))
    let left = try FileManager.default.contentsOfDirectory(atPath: directory.path)
    #expect(Set(left) == ["movie.mp4", "raced.mp4"])
  }

  @Test func refusesAMovieWithoutVideo() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let sound = directory.appendingPathComponent("sound.m4a")
    try Synthetic.silence(sound)
    await #expect(throws: CaptionRenderError.invalid("\(sound.path) has no video")) {
      try await CaptionExport.export(
        movie: sound, plan: try CaptionPlan.decode(Synthetic.plan()), ranges: nil,
        output: directory.appendingPathComponent("never.mp4"))
    }
  }

  @Test func namesTheCauseOfAFailure() {
    #expect(CaptionExport.failure("Broke", nil) == .unavailable("Broke"))
    #expect(
      CaptionExport.failure("Broke", CaptionRenderError.invalid("x"))
        == .unavailable("Broke: Invalid request: x"))
  }

  /// A downscaled export draws its captions on a supersampled canvas and resamples them, so a
  /// keyline thinner than one output pixel stays an edge instead of becoming a grey halo.
  @Test func resamplesASupersampledCanvasWithoutADarkFringe() throws {
    let canvas = CaptionExport.Canvas(width: 20, height: 10, rate: 30, frames: 1)
    let doubled = CaptionExport.supersampled(canvas)
    #expect(doubled.width == canvas.width * CaptionExport.captionSupersample)
    #expect(doubled.height == canvas.height * CaptionExport.captionSupersample)
    #expect(try CaptionExport.resampleCanvas([], width: 20, height: 10, toWidth: 10, height: 5) == [])

    // A 2x2 white, half-transparent block on black: resampling must keep white, not darken it.
    let source = [UInt8](repeating: 0, count: 4 * 4 * 4)
    var painted = source
    for pixel in 0..<16 {
      painted[pixel * 4] = 255
      painted[pixel * 4 + 1] = 255
      painted[pixel * 4 + 2] = 255
      painted[pixel * 4 + 3] = 128
    }
    let half = try CaptionExport.resampleCanvas(
      painted, width: 4, height: 4, toWidth: 2, height: 2)
    #expect(half.count == 2 * 2 * 4)
    #expect((0..<4).allSatisfy { half[$0 * 4] > 200 && half[$0 * 4 + 3] > 100 })
  }

  @Test func exportsRangesWithoutCaptionsWhenThereIsNoPlan() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory)
    let whole = try await CaptionExport.export(
      movie: movie, plan: nil, ranges: nil, output: directory.appendingPathComponent("plain.mp4"))
    #expect(whole.frames == 30 && whole.duration == 1)
    let plain = try await Synthetic.frames(directory.appendingPathComponent("plain.mp4"))
    #expect(plain.count == 30 && Synthetic.marked(plain[10]) == 0)
    #expect(
      try await AVURLAsset(url: directory.appendingPathComponent("plain.mp4"))
        .loadTracks(withMediaType: .audio).count == 1)
    let ranges = try await CaptionExport.export(
      movie: movie, plan: nil,
      ranges: [CaptionExportRange(start: 0.5, end: 0.6), CaptionExportRange(start: 0, end: 0.6)],
      output: directory.appendingPathComponent("ranges.mp4"))
    #expect(ranges.frames == 21 && ranges.ranges.map(\.startFrame) == [15, 0])
  }

  @Test func refusesAFractionalFrameRateWithoutAPlan() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(
      in: directory, audio: false, frameDuration: CMTime(value: 1001, timescale: 30000))
    await #expect(throws: CaptionRenderError.self) {
      try await CaptionExport.export(
        movie: movie, plan: nil, ranges: nil, output: directory.appendingPathComponent("x.mp4"))
    }
  }

  @Test func burnedPlansExportWhenAllowed() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: false)
    let report = try await CaptionExport.export(
      movie: movie, plan: try CaptionPlan.decode(Synthetic.plan(burned: true)),
      ranges: [CaptionExportRange(start: 0, end: 0.1)],
      output: directory.appendingPathComponent("again.mp4"), allowBurned: true)
    #expect(report.frames == 3)
  }

  @Test func cancellationLeavesNoFile() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: false)
    let plan = try CaptionPlan.decode(Synthetic.plan())
    let output = directory.appendingPathComponent("cancelled.mp4")
    let task = Task {
      try await CaptionExport.export(movie: movie, plan: plan, ranges: nil, output: output)
    }
    task.cancel()
    await #expect(throws: CancellationError.self) { try await task.value }
    let left = try FileManager.default.contentsOfDirectory(atPath: directory.path)
    #expect(Set(left) == ["movie.mp4"])
  }

  @Test func snapsRangesToFramesInOrder() throws {
    let plan = try CaptionPlan.decode(Synthetic.plan())
    let segments = try CaptionExport.segments(
      [CaptionExportRange(start: 0.1, end: 0.2), CaptionExportRange(start: 0.2, end: 1)],
      canvas: CaptionExport.Canvas(plan))
    #expect(segments.map(\.startFrame) == [3, 6] && segments.map(\.endFrame) == [6, 30])
    #expect(segments.map(\.outputFrame) == [0, 3])
    #expect(CaptionExport.deliveryFrame(0, in: segments) == 3)
    #expect(CaptionExport.deliveryFrame(3, in: segments) == 6)
    #expect(CaptionExport.deliveryFrame(26, in: segments) == 29)
    #expect(CaptionExport.deliveryFrame(27, in: segments) == nil)
    #expect(CaptionExport.deliveryFrame(-1, in: segments) == nil)
  }

  @Test func joinsRangesInAnyOrderAndOverlapping() throws {
    let plan = try CaptionPlan.decode(Synthetic.plan())
    let segments = try CaptionExport.segments(
      [
        CaptionExportRange(start: 0.5, end: 0.6), CaptionExportRange(start: 0.1, end: 0.2),
        CaptionExportRange(start: 0.5, end: 0.7),
      ], canvas: CaptionExport.Canvas(plan))
    #expect(segments.map(\.startFrame) == [15, 3, 15] && segments.map(\.endFrame) == [18, 6, 21])
    #expect(segments.map(\.outputFrame) == [0, 3, 6])
    #expect(CaptionExport.deliveryFrame(3, in: segments) == 3)
    #expect(CaptionExport.deliveryFrame(6, in: segments) == 15)
    #expect(CaptionExport.deliveryFrame(11, in: segments) == 20)
  }

  @Test(arguments: [
    [CaptionExportRange(start: 0.5, end: 0.5)],
    [CaptionExportRange(start: 0.5, end: 2)],
    [CaptionExportRange(start: -1, end: 0.5)],
    [CaptionExportRange(start: .nan, end: 0.5)],
    [],
  ])
  func refusesBadRanges(_ ranges: [CaptionExportRange]) throws {
    let plan = try CaptionPlan.decode(Synthetic.plan())
    #expect(throws: CaptionRenderError.self) {
      try CaptionExport.segments(ranges, canvas: CaptionExport.Canvas(plan))
    }
  }

  @Test func refusesOutputsItCannotStage() throws {
    #expect(throws: CaptionRenderError.invalid("The output must be an absolute .mp4 path")) {
      try CaptionExport.staging(for: URL(fileURLWithPath: "/synthetic/out.mov"))
    }
    #expect(throws: CaptionRenderError.invalid("No directory for /synthetic-missing/out.mp4")) {
      try CaptionExport.staging(for: URL(fileURLWithPath: "/synthetic-missing/out.mp4"))
    }
  }

  @Test func refusesAStagedMovieWithTheWrongFrames() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: false)
    await #expect(
      throws: CaptionRenderError.unavailable("The exported movie holds 30 frames, not 31")
    ) {
      try await CaptionExport.verify(movie, frames: 31, audio: false)
    }
    await #expect(throws: CaptionRenderError.unavailable("The exported movie lacks its tracks")) {
      try await CaptionExport.verify(movie, frames: 30, audio: true)
    }
  }

  @Test func storesACanvasAsEveryPixelOfABGRAFrame() throws {
    var allocated: CVPixelBuffer?
    CVPixelBufferCreate(nil, 2, 1, kCVPixelFormatType_32BGRA, nil, &allocated)
    let buffer = try #require(allocated)
    try Synthetic.fill(buffer, 77)
    try CaptionFrame.store([1, 2, 3, 4, 0, 0, 0, 0], into: buffer)
    CVPixelBufferLockBaseAddress(buffer, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
    let base = try #require(CVPixelBufferGetBaseAddress(buffer))
    let pixels = base.bindMemory(to: UInt8.self, capacity: 8)
    #expect((0..<8).map { pixels[$0] } == [3, 2, 1, 4, 0, 0, 0, 0])
    #expect(throws: CaptionRenderError.self) { try CaptionFrame.store([0], into: buffer) }
  }

  @Test func exportsStandInCountdownAndScalesTo720p() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: false)
    let plan = try CaptionPlan.decode(Synthetic.plan())
    let ctx = try #require(
      CGContext(
        data: nil, width: 16, height: 16, bitsPerComponent: 8, bytesPerRow: 64,
        space: CGColorSpace(name: CGColorSpace.sRGB)!,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
    ctx.setFillColor(red: 0, green: 1, blue: 0, alpha: 1)
    ctx.fill(CGRect(x: 0, y: 0, width: 16, height: 16))
    let img = try #require(ctx.makeImage())
    let output = directory.appendingPathComponent("scaled.mp4")
    let report = try await CaptionExport.export(
      movie: movie, plan: plan, ranges: [CaptionExportRange(start: 0, end: 0.5)],
      standIn: CaptionExportStandIn(image: img, slot: CGRect(x: 10, y: 10, width: 40, height: 40)),
      countdown: CaptionExportCountdown(
        images: [img], startFrame: 0, endFrame: 15, box: [20, 20, 40, 40]),
      output: output, maxShortEdge: 120)
    #expect(report.frames == 15)
    let outAsset = AVURLAsset(url: output)
    let track = try #require(try await outAsset.loadTracks(withMediaType: .video).first)
    let size = try await track.load(.naturalSize)
    #expect(Int(size.width) == 160 && Int(size.height) == 120)
    let scaledPlan = try plan.scaled(toWidth: 160, height: 120)
    #expect(scaledPlan.width == 160 && scaledPlan.height == 120)
    #expect(abs(scaledPlan.style.fontSize - plan.style.fontSize * 0.5) < 1e-6)
    let outFrames = try await Synthetic.frames(output)
    #expect(Synthetic.marked(outFrames[10]) > 20)
    let settings = CaptionExport.videoSettings(
      plan: CaptionExport.Canvas(width: 1080, height: 1920, rate: 30, frames: 60), codec: .h264)
    let compression = try #require(settings[AVVideoCompressionPropertiesKey] as? [String: Any])
    #expect(
      compression[AVVideoProfileLevelKey] as? String == AVVideoProfileLevelH264HighAutoLevel)
    #expect(compression[AVVideoMaxKeyFrameIntervalKey] as? Int == 60)
  }

  /// The stand-in is a backdrop: it stays through the stretch where captions show, so the
  /// export never blinks it in and out (user, 2026-11-18).
  @Test func theStandInStaysWhileCaptionsShow() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory)
    let plan = try CaptionPlan.decode(Synthetic.plan())
    let context = try #require(
      CGContext(
        data: nil, width: 16, height: 16, bitsPerComponent: 8, bytesPerRow: 64,
        space: CGColorSpace(name: CGColorSpace.sRGB)!,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
    context.setFillColor(red: 0, green: 1, blue: 0, alpha: 1)
    context.fill(CGRect(x: 0, y: 0, width: 16, height: 16))
    let green = try #require(context.makeImage())
    let output = directory.appendingPathComponent("stand-in.mp4")
    _ = try await CaptionExport.export(
      movie: movie, plan: plan, ranges: [CaptionExportRange(start: 0, end: 1)],
      standIn: CaptionExportStandIn(
        image: green, slot: CGRect(x: 10, y: 10, width: 40, height: 40),
        fadeSeconds: 0),
      output: output)
    let frames = try await Synthetic.frames(output)
    // The plan's one title shows on frames 5..24; the slot lies clear of it at (20, 20).
    func pixel(_ frame: Int) -> [UInt8] {
      let index = (20 * 320 + 20) * 4
      return Array(frames[frame][index..<(index + 4)])
    }
    #expect(pixel(2)[1] > 200)  // before the caption: the backdrop
    #expect(pixel(15)[1] > 200)  // while it shows: still there, under the caption
    #expect(pixel(24)[1] > 200)  // and after the last frame of it
    #expect(pixel(15)[0] < 100 && pixel(15)[2] < 100)

    // With hiddenCaptionWindows covering 0..<30, caption titles are suppressed in that window.
    let hiddenOut = directory.appendingPathComponent("stand-in-hidden.mp4")
    _ = try await CaptionExport.export(
      movie: movie, plan: plan, ranges: [CaptionExportRange(start: 0, end: 1)],
      standIn: CaptionExportStandIn(
        image: green, slot: CGRect(x: 10, y: 10, width: 40, height: 40),
        windows: [(0, 30)], hiddenCaptionWindows: [(0, 30)], fadeSeconds: 0),
      output: hiddenOut)
    let hiddenFrames = try await Synthetic.frames(hiddenOut)
    // At the centre where the caption would draw (160, 140), the pixel stays the movie's grey.
    let centreIndex = (140 * 320 + 160) * 4
    let centre = Array(hiddenFrames[15][centreIndex..<(centreIndex + 4)])
    #expect(abs(Int(centre[1]) - Int(Synthetic.grey)) < 15)
  }

  /// Either end of a stand-in's window animates on its own (user, 2026-11-23): a slide-in
  /// arrives from the left, a slide-out leaves to the right, and each leaves the other end alone.
  @Test func theStandInAnimatesItsEntryAndItsExitSeparately() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory)
    let plan = try CaptionPlan.decode(Synthetic.plan())
    let context = try #require(
      CGContext(
        data: nil, width: 16, height: 16, bitsPerComponent: 8, bytesPerRow: 64,
        space: CGColorSpace(name: CGColorSpace.sRGB)!,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
    context.setFillColor(red: 0, green: 1, blue: 0, alpha: 1)
    context.fill(CGRect(x: 0, y: 0, width: 16, height: 16))
    let green = try #require(context.makeImage())
    let slot = CGRect(x: 10, y: 10, width: 40, height: 40)
    let output = directory.appendingPathComponent("stand-in-both-ends.mp4")
    _ = try await CaptionExport.export(
      movie: movie, plan: plan, ranges: [CaptionExportRange(start: 0, end: 1)],
      standIn: CaptionExportStandIn(
        image: green, slot: slot, windows: [(0, 30)], fadeSeconds: 0,
        animation: .slide, exitAnimation: .slide),
      output: output)
    let frames = try await Synthetic.frames(output)
    func pixel(_ frame: Int) -> [UInt8] {
      let index = (20 * 320 + 20) * 4
      return Array(frames[frame][index..<(index + 4)])
    }
    #expect(pixel(0)[1] < 200)  // still sliding in from the left
    #expect(pixel(15)[1] > 200)  // in place in the middle of the window
    #expect(pixel(29)[1] < 200)  // sliding out to the right: gone on the window's last frames

    // An exit on its own leaves the picture in place until the window starts to close.
    let entryFree = directory.appendingPathComponent("stand-in-exit-only.mp4")
    _ = try await CaptionExport.export(
      movie: movie, plan: plan, ranges: [CaptionExportRange(start: 0, end: 1)],
      standIn: CaptionExportStandIn(
        image: green, slot: slot, windows: [(0, 30)], fadeSeconds: 0, exitAnimation: .scale),
      output: entryFree)
    let scaleFrames = try await Synthetic.frames(entryFree)
    let index = (20 * 320 + 20) * 4
    let firstPixel = Array(scaleFrames[0][index..<(index + 4)])
    #expect(firstPixel[1] > 200)
  }

  /// The clip's own length and curve reach the rendered frames: half way through a one-second
  /// scale-in an ease-in has grown the picture far less than the straight ramp, and neither has
  /// finished, which the old fixed 0.3 s ramp would have (user, 2026-11-29).
  @Test func theChosenDurationAndEasingReachTheRenderedFrames() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory)
    let plan = try CaptionPlan.decode(Synthetic.plan())
    let context = try #require(
      CGContext(
        data: nil, width: 16, height: 16, bitsPerComponent: 8, bytesPerRow: 64,
        space: CGColorSpace(name: CGColorSpace.sRGB)!,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
    context.setFillColor(red: 0, green: 1, blue: 0, alpha: 1)
    context.fill(CGRect(x: 0, y: 0, width: 16, height: 16))
    let green = try #require(context.makeImage())
    let slot = CGRect(x: 10, y: 10, width: 40, height: 40)
    /// How wide the picture is, in output pixels, on the frame half way through its entry.
    func grownWidth(_ easing: CaptionStandInEasing) async throws -> Int {
      let output = directory.appendingPathComponent("eased-\(easing.rawValue).mp4")
      _ = try await CaptionExport.export(
        movie: movie, plan: plan, ranges: [CaptionExportRange(start: 0, end: 1)],
        standIn: CaptionExportStandIn(
          image: green, slot: slot, windows: [(0, 30)], fadeSeconds: 0,
          animation: .scale, animationSeconds: 1, easing: easing),
        output: output)
      let frames = try await Synthetic.frames(output)
      let half = frames[15]
      var first = -1
      var last = -1
      for column in 0..<120 {
        let index = (20 * 320 + column) * 4
        if half[index + 1] > 200, half[index] < 100, half[index + 2] < 100 {
          if first < 0 { first = column }
          last = column
        }
      }
      return first < 0 ? 0 : last - first + 1
    }
    let straight = try await grownWidth(.linear)
    let easedIn = try await grownWidth(.quadIn)
    // Both are still growing: the 0.3 s ramp every clip had would be whole (40) by this frame.
    #expect(straight < 40, "the entry ignored the clip's own length")
    #expect(straight > 20)
    // The curve is the clip's: an ease-in is behind the straight ramp at the same moment.
    #expect(easedIn < straight - 2, "the entry ignored the clip's own curve")
  }

  /// A stand-in with no exit animation keeps the whole picture on its last frames, so an image
  /// that runs unbroken across a cut is not faded away just before it (user, 2026-11-24).
  @Test func aStandInWithoutAnExitAnimationIsWholeToItsLastFrame() {
    let window = (start: 100, end: 130)
    for frame in 100..<130 {
      #expect(
        CaptionExport.standInExitProgress(
          delivery: frame, window: window, span: 9, exitAnimation: .none) == 1)
    }
    // The last frame before the window closes is still the full picture.
    #expect(
      CaptionExport.standInExitProgress(
        delivery: 129, window: window, span: 9, exitAnimation: .none) == 1)
    // An exit animation still ramps to nothing over its last `span` frames.
    #expect(
      CaptionExport.standInExitProgress(
        delivery: 121, window: window, span: 9, exitAnimation: .fade) == 1)
    #expect(
      CaptionExport.standInExitProgress(
        delivery: 126, window: window, span: 9, exitAnimation: .fade) < 0.5)
    #expect(
      CaptionExport.standInExitProgress(
        delivery: 129, window: window, span: 9, exitAnimation: .fade) < 0.2)
  }

  /// The exit ramp takes the shape the clip chose: half way through it an ease-in has barely
  /// started while an ease-out is nearly gone, and every curve still meets the same ends
  /// (user, 2026-11-29).
  @Test func theExitRampFollowsTheChosenEasing() {
    let window = (start: 100, end: 130)
    let half = 125  // five frames of a ten-frame ramp left
    let linear = CaptionExport.standInExitProgress(
      delivery: half, window: window, span: 10, exitAnimation: .fade)
    #expect(abs(linear - 0.5) < 1e-9)
    let easedIn = CaptionExport.standInExitProgress(
      delivery: half, window: window, span: 10, exitAnimation: .fade, easing: .quadIn)
    let easedOut = CaptionExport.standInExitProgress(
      delivery: half, window: window, span: 10, exitAnimation: .fade, easing: .quadOut)
    #expect(easedIn > linear)
    #expect(easedOut < linear)
    for easing in CaptionStandInEasing.allCases {
      #expect(
        CaptionExport.standInExitProgress(
          delivery: 120, window: window, span: 10, exitAnimation: .fade, easing: easing) == 1,
        "\(easing.rawValue) does not start whole")
      #expect(
        CaptionExport.standInExitProgress(
          delivery: 130, window: window, span: 10, exitAnimation: .fade, easing: easing) == 0,
        "\(easing.rawValue) is still there when the window ends")
    }
  }

  /// The stand-in is burned straight into the output frame, so it takes the output's scale. Laid
  /// out on the supersampled caption canvas instead, it would be drawn twice its size and cut off
  /// (user, 2026-11-19: the marshmallow card overflows the frame).
  @Test func theStandInKeepsItsSlotWhenTheExportScalesDown() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: false)
    let plan = try CaptionPlan.decode(Synthetic.plan())
    // The image shares the slot's aspect, so an aspect-fit stand-in fills it exactly.
    let slot = CGRect(x: 10, y: 10, width: 280, height: 200)
    let context = try #require(
      CGContext(
        data: nil, width: 280, height: 200, bitsPerComponent: 8, bytesPerRow: 280 * 4,
        space: CGColorSpace(name: CGColorSpace.sRGB)!,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
    context.setFillColor(red: 1, green: 0, blue: 0, alpha: 1)
    context.fill(CGRect(x: 0, y: 0, width: 280, height: 200))
    let red = try #require(context.makeImage())
    let output = directory.appendingPathComponent("stand-in-scaled.mp4")
    _ = try await CaptionExport.export(
      movie: movie, plan: plan, ranges: [CaptionExportRange(start: 0, end: 1)],
      standIn: CaptionExportStandIn(image: red, slot: slot, fadeSeconds: 0),
      output: output, maxShortEdge: 200)
    let frames = try await Synthetic.frames(output)
    let asset = AVURLAsset(url: output)
    let track = try #require(try await asset.loadTracks(withMediaType: .video).first)
    let size = try await track.load(.naturalSize)
    let frame = frames[10]
    let width = Int(size.width)
    let height = Int(size.height)
    // Where the slot lands on the 200-short-edge output.
    let scale = Double(width) / 320
    let expected = CGRect(
      x: slot.minX * scale, y: slot.minY * scale,
      width: slot.width * scale, height: slot.height * scale)
    var painted = (minX: width, minY: height, maxX: -1, maxY: -1)
    for y in 0..<height {
      for x in 0..<width {
        let index = (y * width + x) * 4
        if frame[index + 2] > 150, frame[index + 1] < 90, frame[index] < 90 {
          painted = (
            min(painted.minX, x), min(painted.minY, y), max(painted.maxX, x),
            max(painted.maxY, y))
        }
      }
    }
    #expect(painted.maxX >= 0)
    #expect(abs(Double(painted.minX) - expected.minX) <= 2)
    #expect(abs(Double(painted.minY) - expected.minY) <= 2)
    #expect(abs(Double(painted.maxX + 1) - expected.maxX) <= 2)
    #expect(abs(Double(painted.maxY + 1) - expected.maxY) <= 2)
  }

  @Test func burnsACanvasOverAnOpaqueFrameWithStraightAlpha() throws {
    var allocated: CVPixelBuffer?
    CVPixelBufferCreate(nil, 2, 1, kCVPixelFormatType_32BGRA, nil, &allocated)
    let buffer = try #require(allocated)
    try Synthetic.fill(buffer, 0)
    CVPixelBufferLockBaseAddress(buffer, [])
    let base = try #require(CVPixelBufferGetBaseAddress(buffer))
    let pixels = base.bindMemory(to: UInt8.self, capacity: 8)
    (pixels[0], pixels[1], pixels[2]) = (30, 20, 10)
    CVPixelBufferUnlockBaseAddress(buffer, [])
    try CaptionFrame.burn([200, 100, 0, 128, 9, 9, 9, 0], into: buffer)
    CVPixelBufferLockBaseAddress(buffer, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
    #expect((0..<8).map { pixels[$0] } == [15, 60, 105, 255, 0, 0, 0, 255])
    #expect(throws: CaptionRenderError.invalid("A caption canvas must match its 32BGRA frame")) {
      try CaptionFrame.burn([0, 0, 0, 0], into: buffer)
    }
  }
}

/// A range saved before speaker mutes existed decodes with the mark off, so sidecars keep
/// loading (user, 2026-12-03).
struct CaptionExportRangeDecodingTests {
  @Test func anOlderRangeDecodesWithoutTheMute() throws {
    let old = Data("{\"start\": 1.5, \"end\": 2.5}".utf8)
    let range = try JSONDecoder().decode(CaptionExportRange.self, from: old)
    #expect(range.start == 1.5)
    #expect(range.end == 2.5)
    #expect(!range.speakerMuted)
    let marked = Data("{\"start\": 1.5, \"end\": 2.5, \"speakerMuted\": true}".utf8)
    #expect(try JSONDecoder().decode(CaptionExportRange.self, from: marked).speakerMuted)
    // And it is still written with the key, so the mute survives a round trip.
    let encoded = try JSONEncoder().encode(CaptionExportRange(start: 0, end: 1, speakerMuted: true))
    #expect(try JSONDecoder().decode(CaptionExportRange.self, from: encoded).speakerMuted)
  }

  /// The mix really silences a range marked off, bed or no bed: the parameter that plays the
  /// movie's own sound sets it to zero at the muted piece's first frame (user, 2026-12-03).
  @Test func aMutedPiecePlaysSilentInTheMix() throws {
    let composition = AVMutableComposition()
    let track = try #require(
      composition.addMutableTrack(withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid))
    func level(_ muted: Bool) -> (start: Float, end: Float)? {
      let segment = CaptionExportSegment(
        start: 0, end: 1, startFrame: 0, endFrame: 30, outputFrame: 0, speakerMuted: muted)
      let parameters = MusicLoopFit.speechParameters(voice: track, segments: [segment], rate: 30)
      var start: Float = 0
      var end: Float = 0
      var range = CMTimeRange.zero
      guard parameters.getVolumeRamp(for: .zero, startVolume: &start, endVolume: &end, timeRange: &range)
      else { return nil }
      return (start, end)
    }
    #expect(level(false)?.start == 1)
    #expect(level(true)?.start == 0)
    #expect(level(true)?.end == 0)
  }

  /// And the written movie really carries it: a tone is heard in the range that sounds and is
  /// gone in the one marked off, so the mute is proved in the samples rather than the parameters
  /// (user, 2026-12-03).
  @Test func aMutedRangePlaysSilentInTheWrittenMovie() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: true, tone: true)
    let written = directory.appendingPathComponent("muted.mp4")
    _ = try await CaptionExport.export(
      movie: movie, plan: nil,
      ranges: [
        CaptionExportRange(start: 0, end: 0.5, speakerMuted: true),
        CaptionExportRange(start: 0.5, end: 1),
      ], output: written)
    let silent = try await Synthetic.loudness(written, 0.1, 0.4)
    let heard = try await Synthetic.loudness(written, 0.6, 0.9)
    #expect(silent < -60)
    #expect(heard > -20)
  }

  /// The same with a bed under it, the way a delivered piece is written: the speaker is gone from
  /// the marked range and the BGM still plays there (user, 2026-12-03).
  @Test func aMutedRangeKeepsTheBedButNotTheSpeaker() async throws {
    let directory = try Synthetic.directory()
    defer { Synthetic.remove(directory) }
    let movie = try await Synthetic.movie(in: directory, audio: true, tone: true)
    let bed = directory.appendingPathComponent("bed.m4a")
    try Synthetic.sine(bed)
    let written = directory.appendingPathComponent("muted-bed.mp4")
    _ = try await CaptionExport.export(
      movie: movie, plan: nil,
      ranges: [
        CaptionExportRange(start: 0, end: 0.5, speakerMuted: true),
        CaptionExportRange(start: 0.5, end: 1),
      ], output: written,
      music: CaptionExportMusic(file: bed, gain: 0.05, compressorEnabled: false))
    let silent = try await Synthetic.loudness(written, 0.1, 0.4)
    let heard = try await Synthetic.loudness(written, 0.6, 0.9)
    // The bed alone is about 26 dB below the tone that plays beside it.
    #expect(silent > -60)
    #expect(heard - silent > 20)
  }
}

/// Progress calls, recorded across the exporter's calls.
final class Counter: Sendable {
  private let state = Mutex<(Int, Int)?>(nil)
  func add(_ done: Int, _ total: Int) { state.withLock { $0 = (done, total) } }
  var last: (Int, Int)? { state.withLock { $0 } }
}
