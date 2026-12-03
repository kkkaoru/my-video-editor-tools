import AVFoundation
import Accelerate
import CoreGraphics
import CoreVideo
import Darwin
import Foundation

/// A range of the delivery to export, `[start, end)` seconds on the delivery's clock. Ranges
/// are joined in the order given; they may be in any order and may overlap.
public struct CaptionExportRange: Codable, Equatable, Sendable {
  public let start: Double
  public let end: Double
  /// This range is written without the movie's own sound (user, 2026-12-03).
  public let speakerMuted: Bool

  public init(start: Double, end: Double, speakerMuted: Bool = false) {
    self.start = start
    self.end = end
    self.speakerMuted = speakerMuted
  }

  /// A sidecar written before speaker mutes existed has no such key, and every saved group
  /// would stop loading if decoding demanded one (user, 2026-12-03).
  public init(from decoder: Decoder) throws {
    let values = try decoder.container(keyedBy: CodingKeys.self)
    start = try values.decode(Double.self, forKey: .start)
    end = try values.decode(Double.self, forKey: .end)
    speakerMuted = try values.decodeIfPresent(Bool.self, forKey: .speakerMuted) ?? false
  }
}

/// A range as exported: snapped to the delivery's frames `[startFrame, endFrame)` and placed
/// at `outputFrame` in the exported movie.
public struct CaptionExportSegment: Codable, Equatable, Sendable {
  public let start: Double
  public let end: Double
  public let startFrame: Int
  public let endFrame: Int
  public let outputFrame: Int
  /// This range is written without the movie's own sound: its voices and room alike, while the
  /// bed and the placed effects still play (user, 2026-12-03).
  public var speakerMuted: Bool = false

  public init(
    start: Double, end: Double, startFrame: Int, endFrame: Int, outputFrame: Int,
    speakerMuted: Bool = false
  ) {
    self.start = start
    self.end = end
    self.startFrame = startFrame
    self.endFrame = endFrame
    self.outputFrame = outputFrame
    self.speakerMuted = speakerMuted
  }

  /// Reports written before speaker mutes existed carry no such key.
  public init(from decoder: Decoder) throws {
    let values = try decoder.container(keyedBy: CodingKeys.self)
    start = try values.decode(Double.self, forKey: .start)
    end = try values.decode(Double.self, forKey: .end)
    startFrame = try values.decode(Int.self, forKey: .startFrame)
    endFrame = try values.decode(Int.self, forKey: .endFrame)
    outputFrame = try values.decode(Int.self, forKey: .outputFrame)
    speakerMuted = try values.decodeIfPresent(Bool.self, forKey: .speakerMuted) ?? false
  }
}

/// What `CaptionExport.export` wrote.
public struct CaptionExportReport: Codable, Equatable, Sendable {
  public let output: String
  public let frames: Int
  public let ranges: [CaptionExportSegment]
  /// Seconds of exported video.
  public let duration: Double
  /// The part of the BGM mixed under it, when one was.
  public let music: CaptionExportMusicFit?
  /// Titles left out where a range holds none of their speech, only the end of their display.
  public let speechlessTitles: [String]
  /// How the audio's end runs into its start, when a BGM was mixed for looping.
  public let loopAudio: LoopAudioReport?
}

/// A stand-in image drawn in the caption column when no caption is on screen.
/// How a stand-in image comes in when its window opens (user, 2026-11-23).
public enum CaptionStandInAnimation: String, Sendable {
  case none, fade, slide, scale
}

/// The shape an animation's progress takes between its start and its end (user, 2026-11-29):
/// `linear` is the straight ramp every animation played before easing was chosen, so a clip with
/// no easing recorded draws exactly as it did.
public enum CaptionStandInEasing: String, Sendable, CaseIterable {
  case linear
  case sineIn, sineOut, sineInOut
  case quadIn, quadOut, quadInOut
  case cubicIn, cubicOut, cubicInOut
  case quartIn, quartOut, quartInOut
  case quintIn, quintOut, quintInOut
  case expoIn, expoOut, expoInOut

  /// Where the animation is at `t` of its length (0 its start, 1 its end). The ends are exact:
  /// a curve that stopped a hair short would leave the picture a hair off its place.
  public func eased(_ t: Double) -> Double {
    let t = min(1, max(0, t))
    guard t > 0 else { return 0 }
    guard t < 1 else { return 1 }
    switch self {
    case .linear: return t
    case .sineIn: return 1 - cos(t * .pi / 2)
    case .sineOut: return sin(t * .pi / 2)
    case .sineInOut: return -(cos(.pi * t) - 1) / 2
    case .quadIn: return t * t
    case .quadOut: return 1 - (1 - t) * (1 - t)
    case .quadInOut: return t < 0.5 ? 2 * t * t : 1 - pow(-2 * t + 2, 2) / 2
    case .cubicIn: return t * t * t
    case .cubicOut: return 1 - pow(1 - t, 3)
    case .cubicInOut: return t < 0.5 ? 4 * t * t * t : 1 - pow(-2 * t + 2, 3) / 2
    case .quartIn: return t * t * t * t
    case .quartOut: return 1 - pow(1 - t, 4)
    case .quartInOut: return t < 0.5 ? 8 * t * t * t * t : 1 - pow(-2 * t + 2, 4) / 2
    case .quintIn: return t * t * t * t * t
    case .quintOut: return 1 - pow(1 - t, 5)
    case .quintInOut: return t < 0.5 ? 16 * t * t * t * t * t : 1 - pow(-2 * t + 2, 5) / 2
    case .expoIn: return t == 0 ? 0 : pow(2, 10 * t - 10)
    case .expoOut: return t == 1 ? 1 : 1 - pow(2, -10 * t)
    case .expoInOut:
      return t < 0.5 ? pow(2, 20 * t - 10) / 2 : (2 - pow(2, -20 * t + 10)) / 2
    }
  }
}

public struct CaptionExportStandIn: @unchecked Sendable {
  public let image: CGImage
  public let slot: CGRect
  public let windows: [(start: Int, end: Int)]
  /// Windows where caption titles are hidden while the stand-in is shown (speaker underlay stays).
  public let hiddenCaptionWindows: [(start: Int, end: Int)]
  public let fadeSeconds: Double
  /// The entry animation, and how long it takes.
  public let animation: CaptionStandInAnimation
  public let animationSeconds: Double
  /// The exit animation: it plays over the last `exitSeconds` of the window.
  public let exitAnimation: CaptionStandInAnimation
  public let exitSeconds: Double
  /// How long the picture takes to fade away after its window ends.
  public let exitFadeSeconds: Double
  /// The shapes the entry and exit ramps take (user, 2026-11-29).
  public let easing: CaptionStandInEasing
  public let exitEasing: CaptionStandInEasing

  public init(
    image: CGImage, slot: CGRect, windows: [(start: Int, end: Int)] = [],
    hiddenCaptionWindows: [(start: Int, end: Int)] = [],
    fadeSeconds: Double = 0.35,
    animation: CaptionStandInAnimation = .none, animationSeconds: Double = 0.3,
    exitAnimation: CaptionStandInAnimation = .none, exitSeconds: Double? = nil,
    exitFadeSeconds: Double? = nil,
    easing: CaptionStandInEasing = .linear, exitEasing: CaptionStandInEasing = .linear
  ) {
    self.image = image
    self.slot = slot
    self.windows = windows
    self.hiddenCaptionWindows = hiddenCaptionWindows
    self.fadeSeconds = fadeSeconds
    self.animation = animation
    self.animationSeconds = animationSeconds
    self.exitAnimation = exitAnimation
    self.exitSeconds = exitSeconds ?? animationSeconds
    self.exitFadeSeconds = exitFadeSeconds ?? fadeSeconds
    self.easing = easing
    self.exitEasing = exitEasing
  }
}

/// Timed images drawn over their delivery-frame window (with an optional canvas box).
public struct CaptionExportCountdown: @unchecked Sendable {
  public let images: [CGImage]
  public let startFrame: Int
  public let endFrame: Int
  public let box: [Int]?
  public let fadeSeconds: Double

  public init(
    images: [CGImage], startFrame: Int, endFrame: Int, box: [Int]? = nil,
    fadeSeconds: Double = 0.35
  ) {
    self.images = images
    self.startFrame = startFrame
    self.endFrame = endFrame
    self.box = box
    self.fadeSeconds = fadeSeconds
  }
}

/// The exported movie's video codec.
public enum CaptionVideoCodec: String, Codable, Sendable {
  case h264
  case hevc
}

/// Burns a delivery's caption plan into (ranges of) the delivery movie, or exports the ranges
/// without captions when there is no plan: the ranges are joined in order, each frame gets the captions of its own delivery frame, composited with the burned
/// path's straight-alpha "over" (`CaptionFrame.burn`), and the original audio is re-encoded as
/// AAC. The movie is written beside `output` under a hidden staging name, checked (frame count,
/// tracks) and only then renamed onto `output`, which must not exist (never overwritten).
public enum CaptionExport {
  /// Bits per pixel per frame of the video's average bit rate (~7.7 Mbit/s at 720p30, ~17 Mbit/s
  /// at 1080p30) so sharp subtitle outlines and gradients encode without compression smear.
  static let bitsPerPixel = 0.28
  /// Captions are drawn at this multiple of the output canvas and downsampled: a keyline thinner
  /// than a pixel (0.93 px at 720p) would otherwise become a soft grey halo instead of an edge.
  static let captionSupersample = 2
  static let audioRate = 48_000
  static let audioChannels = 2
  static let audioBitRate = 256_000
  static var pcmSettings: [String: Any] {
    [
      AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: audioRate,
      AVNumberOfChannelsKey: audioChannels, AVLinearPCMBitDepthKey: 32,
      AVLinearPCMIsFloatKey: true, AVLinearPCMIsBigEndianKey: false,
      AVLinearPCMIsNonInterleaved: false,
    ]
  }
  static let writerPollInterval = Duration.milliseconds(2)

  /// - Parameters:
  ///   - plan: the captions to burn; nil exports the ranges without captions or nameplate, on
  ///     the movie's own canvas and (whole-number) frame rate.
  ///   - layout: places the captions (nil keeps the plan's positions); `faces` is needed by
  ///     `aboveFace`.
  ///   - fill: replaces every caption's face colours (nil keeps the plan's).
  ///   - shadow: replaces every caption's shadow colour, offset, blur and opacity (nil keeps
  ///     the plan's).
  ///   - speakerFills: a speaker's own face colours, over `fill` for that speaker's titles.
  ///   - nameplate: drawn under the captions on every frame (`CaptionNameplateRenderer.bitmap`).
  ///   - iconless: drawn instead of `nameplate` on the plan's `iconsHidden` frames (the layer
  ///     without the speakers' icons; nil draws nothing there).
  ///   - spanIcons: the plan's speaker icons drawn only on their own frames (`iconSpans`).
  ///   - allowBurned: export a plan whose movie already has these captions burned in.
  ///   - music: a BGM mixed under the movie so that it wraps with it (the movie needs audio).
  ///   - progress: called with (frames written, frames in total) after each frame.
  public static func export(
    movie: URL, plan: CaptionPlan?, ranges: [CaptionExportRange]?, layout: CaptionLayout? = nil,
    faces: CaptionFaces? = nil, style: MotionCaptionStyle? = nil, fill: CaptionFill? = nil,
    shadow: CaptionShadow? = nil,
    speakerFills: [String: CaptionFill] = [:],
    nameplate: MotionCaptionBitmap? = nil, iconless: MotionCaptionBitmap? = nil,
    spanIcons: [CaptionSpanIcon] = [],
    standIn: CaptionExportStandIn? = nil, standIns: [CaptionExportStandIn] = [],
    countdown: CaptionExportCountdown? = nil,
    output: URL,
    codec: CaptionVideoCodec = .h264, allowBurned: Bool = false, music: CaptionExportMusic? = nil,
    maxShortEdge: Int? = nil, crop: CaptionCropRect? = nil,
    progress: (@Sendable (Int, Int) -> Void)? = nil
  ) async throws -> CaptionExportReport {
    let staging = try staging(for: output)
    let asset = AVURLAsset(url: movie)
    let (source, canvas) = try await tracks(asset, expected: plan.map(Canvas.init))
    // The written picture is the window, so its canvas is the window's: the same 9:16 shape the
    // source is cropped to (user, 2026-11-21).
    if let crop, !crop.fits(width: canvas.width, height: canvas.height) {
      throw CaptionRenderError.invalid("The crop window is outside the movie's picture")
    }
    // shortcut: a crop writes the picture alone; captions, nameplates, stand-ins and countdowns
    // are laid out on the full frame, so combining them needs a portrait caption layout.
    if crop != nil, plan != nil || nameplate != nil || iconless != nil || standIn != nil
      || countdown != nil || !spanIcons.isEmpty
    {
      throw CaptionRenderError.invalid(
        "A crop writes the picture alone; this export also draws captions")
    }
    let framed =
      crop.map {
        Canvas(width: $0.width, height: $0.height, rate: canvas.rate, frames: canvas.frames)
      } ?? canvas
    let outputCanvas = scaledCanvas(framed, maxShortEdge: maxShortEdge)
    // Supersample only when downscaling: the plan's own renderer already antialiases its outlines
    // at full size, and drawing a full-size export twice as large would only cost time.
    let captionCanvas = outputCanvas == framed ? framed : supersampled(outputCanvas)
    let factor = Double(captionCanvas.width) / Double(framed.width)
    var captions: Captions?
    if let plan {
      try plan.validate()
      guard allowBurned || !plan.burned else {
        throw CaptionRenderError.invalid("The plan's movie already has its captions burned in")
      }
      for layer in [nameplate, iconless].compactMap({ $0 }) {
        guard (layer.width, layer.height) == (plan.width, plan.height) else {
          throw CaptionRenderError.invalid("The nameplate is not on the plan's canvas")
        }
      }
      let resolved = try layout.map {
        try CaptionPlacement.resolve(plan: plan, layout: $0, faces: faces)
      } ?? plan
      let targetPlan =
        captionCanvas == canvas
        ? resolved
        : try resolved.scaled(toWidth: captionCanvas.width, height: captionCanvas.height)
      let targetShadow = captionCanvas == canvas ? shadow : shadow?.scaled(by: factor)
      let targetStyle =
        captionCanvas == canvas ? style : style.map { $0.scaled(by: factor) }
      var overlay = try CaptionOverlay(
        plan: targetPlan, layout: nil, faces: nil, style: targetStyle, fill: fill,
        shadow: targetShadow, speakerFills: speakerFills)
      overlay.spanIcons =
        captionCanvas == canvas
        ? spanIcons
        : try spanIcons.map { span in
          let scaled = try scaledBitmap(span.layer.bitmap, by: factor)
          return CaptionSpanIcon(
            startFrame: span.startFrame, endFrame: span.endFrame,
            layer: CaptionLayer(bitmap: scaled, image: try scaled.image()))
        }
      let scaledNameplate = try nameplate.map {
        captionCanvas == canvas
          ? $0 : try scaledBitmap($0, toWidth: captionCanvas.width, height: captionCanvas.height)
      }
      let scaledIconless = try iconless.map {
        captionCanvas == canvas
          ? $0 : try scaledBitmap($0, toWidth: captionCanvas.width, height: captionCanvas.height)
      }
      captions = Captions(
        overlay: overlay,
        titles: targetPlan.titles, nameplate: scaledNameplate, iconless: scaledIconless,
        iconsShown: targetPlan)
    }
    // The stand-in and countdown are burned straight into the output frame, not resampled with
    // the captions, so they are laid out on the output canvas: on the supersampled caption canvas
    // they would be drawn `captionSupersample` times too large.
    let overlayFactor = Double(outputCanvas.width) / Double(canvas.width)
    let scaledStandIn = standIn.map { item in
      outputCanvas == canvas
        ? item
        : CaptionExportStandIn(
          image: item.image,
          slot: CGRect(
            x: item.slot.origin.x * overlayFactor, y: item.slot.origin.y * overlayFactor,
            width: item.slot.width * overlayFactor, height: item.slot.height * overlayFactor),
          windows: item.windows, hiddenCaptionWindows: item.hiddenCaptionWindows,
          fadeSeconds: item.fadeSeconds, animation: item.animation,
          animationSeconds: item.animationSeconds, exitAnimation: item.exitAnimation,
          exitFadeSeconds: item.exitFadeSeconds)
    }
    let scaledStandIns = standIns.map { item in
      outputCanvas == canvas
        ? item
        : CaptionExportStandIn(
          image: item.image,
          slot: CGRect(
            x: item.slot.origin.x * overlayFactor, y: item.slot.origin.y * overlayFactor,
            width: item.slot.width * overlayFactor, height: item.slot.height * overlayFactor),
          windows: item.windows, hiddenCaptionWindows: item.hiddenCaptionWindows,
          fadeSeconds: item.fadeSeconds, animation: item.animation,
          animationSeconds: item.animationSeconds, exitAnimation: item.exitAnimation,
          exitFadeSeconds: item.exitFadeSeconds)
    }
    let scaledCountdown = countdown.map { item in
      outputCanvas == canvas
        ? item
        : CaptionExportCountdown(
          images: item.images, startFrame: item.startFrame, endFrame: item.endFrame,
          box: item.box?.map { Int((Double($0) * overlayFactor).rounded()) },
          fadeSeconds: item.fadeSeconds)
    }
    let segments = try segments(ranges, canvas: canvas)
    do {
      if music != nil, source.audio == nil {
        throw CaptionRenderError.invalid("BGM is mixed under a movie's audio; it has none")
      }
      let seconds =
        Double(segments.reduce(0) { $0 + $1.endFrame - $1.startFrame }) / Double(canvas.rate)
      var fit = music?.fit
      if let music, fit == nil { fit = try await MusicLoopFit.fit(music, seconds: seconds) }
      let frames = try await write(
        source, segments: segments, sourceCanvas: canvas, outputCanvas: outputCanvas,
        captionCanvas: captionCanvas, crop: crop,
        captions: &captions, standIn: scaledStandIn, standIns: scaledStandIns,
        countdown: scaledCountdown,
        to: staging,
        codec: codec, music: music.flatMap { chosen in fit.map { (chosen, $0) } },
        progress: progress)
      try await verify(staging, frames: frames, audio: source.audio != nil)
      let loopAudio = music == nil ? nil : try await LoopAudioCheck.measure(staging)
      guard renamex_np(staging.path, output.path, UInt32(RENAME_EXCL)) == 0 else {
        throw CaptionRenderError.invalid("Refusing to overwrite \(output.path)")
      }
      return CaptionExportReport(
        output: output.path, frames: frames, ranges: segments,
        duration: Double(frames) / Double(canvas.rate), music: fit,
        speechlessTitles: speechless(captions?.titles ?? [], in: segments).flatMap { $0 }.map {
          (captions?.titles ?? [])[$0].text
        }, loopAudio: loopAudio)
    } catch {
      try discard(staging)
      throw error
    }
  }

  /// The ranges snapped to delivery frames, joined in the order given (any order, overlaps
  /// allowed); nil is the whole delivery.
  static func segments(_ ranges: [CaptionExportRange]?, canvas plan: Canvas) throws
    -> [CaptionExportSegment]
  {
    let wanted =
      ranges ?? [CaptionExportRange(start: 0, end: Double(plan.frames) / Double(plan.rate))]
    guard !wanted.isEmpty else { throw CaptionRenderError.invalid("No range to export") }
    var result: [CaptionExportSegment] = []
    var output = 0
    for range in wanted {
      guard range.start.isFinite, range.end.isFinite else {
        throw CaptionRenderError.invalid("Export ranges must be finite seconds")
      }
      let start = Int((range.start * Double(plan.rate)).rounded())
      let end = Int((range.end * Double(plan.rate)).rounded())
      guard start >= 0, start < end, end <= plan.frames else {
        throw CaptionRenderError.invalid(
          "Export range [\(range.start), \(range.end)) is empty or outside the movie")
      }
      result.append(
        CaptionExportSegment(
          start: range.start, end: range.end, startFrame: start, endFrame: end,
          outputFrame: output, speakerMuted: range.speakerMuted)
      )
      output += end - start
    }
    return result
  }

  /// Removes the staging file and the writer's own temporary siblings of it (`NAME.sb-*`, left
  /// behind by a cancelled writer). The fresh hidden name is ours alone; a finished output is
  /// never touched.
  static func discard(_ staging: URL) throws {
    let directory = staging.deletingLastPathComponent()
    for name in try FileManager.default.contentsOfDirectory(atPath: directory.path)
    where name.hasPrefix(staging.lastPathComponent) {
      do {
        try FileManager.default.removeItem(at: directory.appendingPathComponent(name))
      } catch CocoaError.fileNoSuchFile {
        continue  // the writer removed it meanwhile
      }
    }
  }

  /// The delivery frame shown at exported frame `frame`.
  static func deliveryFrame(_ frame: Int, in segments: [CaptionExportSegment]) -> Int? {
    guard
      let segment = segments.last(where: { $0.outputFrame <= frame }),
      frame - segment.outputFrame < segment.endFrame - segment.startFrame
    else { return nil }
    return segment.startFrame + frame - segment.outputFrame
  }

  /// How far through its exit the picture is at `delivery`: the last `span` frames of the window
  /// ramp to nothing when the stand-in has an exit animation, and stay whole otherwise.
  static func standInExitProgress(
    delivery: Int, window: (start: Int, end: Int), span: Double,
    exitAnimation: CaptionStandInAnimation, easing: CaptionStandInEasing = .linear
  ) -> Double {
    guard exitAnimation != .none else { return 1 }
    let leaving = Double(window.end - delivery)
    guard leaving < span else { return 1 }
    // The remaining share of the window runs through the chosen curve, so the picture leaves on
    // the shape the clip chose; `linear` leaves it on the straight ramp it always had.
    return 1 - easing.eased(1 - min(1, max(0, leaving / span)))
  }

  /// The index of the segment holding exported frame `frame`.
  static func segmentIndex(_ frame: Int, in segments: [CaptionExportSegment]) -> Int {
    segments.lastIndex { $0.outputFrame <= frame } ?? 0
  }

  /// Per segment, the titles on screen in it none of whose graphemes are spoken in it: only the
  /// end of their display falls inside, over other sound or silence. They would read as captions
  /// for speech the clip does not hold (user, 2026-11-08).
  static func speechless(_ titles: [MotionCaptionTitle], in segments: [CaptionExportSegment])
    -> [[Int]]
  {
    segments.map { segment in
      let frames = segment.startFrame..<segment.endFrame
      return titles.indices.filter { index in
        let title = titles[index]
        return title.startFrame < segment.endFrame && segment.startFrame < title.endFrame
          && !title.graphemeFrames.contains(where: frames.contains)
      }
    }
  }

  /// A fresh hidden name beside `output`, so the final rename stays on one volume.
  static func staging(for output: URL) throws -> URL {
    guard output.isFileURL, output.path.hasPrefix("/"), output.pathExtension == "mp4" else {
      throw CaptionRenderError.invalid("The output must be an absolute .mp4 path")
    }
    guard !FileManager.default.fileExists(atPath: output.path) else {
      throw CaptionRenderError.invalid("Refusing to overwrite \(output.path)")
    }
    let directory = output.deletingLastPathComponent()
    var isDirectory: ObjCBool = false
    guard FileManager.default.fileExists(atPath: directory.path, isDirectory: &isDirectory),
      isDirectory.boolValue
    else { throw CaptionRenderError.invalid("No directory for \(output.path)") }
    return directory.appendingPathComponent(
      ".\(output.deletingPathExtension().lastPathComponent).partial-\(UUID().uuidString).mp4")
  }

  struct Source {
    let video: AVAssetTrack
    let audio: AVAssetTrack?
  }

  /// A movie's frame size, whole-number rate and length in frames.
  struct Canvas: Equatable {
    let width: Int
    let height: Int
    let rate: Int
    let frames: Int

    init(width: Int, height: Int, rate: Int, frames: Int) {
      self.width = width
      self.height = height
      self.rate = rate
      self.frames = frames
    }

    init(_ plan: CaptionPlan) {
      self.init(width: plan.width, height: plan.height, rate: plan.rate, frames: plan.frames)
    }
  }

  /// The captions drawn over each frame.
  struct Captions {
    var overlay: CaptionOverlay
    let titles: [MotionCaptionTitle]
    let nameplate: MotionCaptionBitmap?
    let iconless: MotionCaptionBitmap?
    /// The plan whose `iconsHidden` says on which frames `iconless` is drawn instead.
    let iconsShown: CaptionPlan
  }

  /// The movie's tracks and canvas, refused unless it is `expected` (the plan's) when given.
  static func tracks(_ asset: AVURLAsset, expected: Canvas?) async throws -> (Source, Canvas) {
    let video: AVAssetTrack
    let audio: AVAssetTrack?
    let size: CGSize
    let rate: Float
    let range: CMTimeRange
    do {
      guard let first = try await asset.loadTracks(withMediaType: .video).first else {
        throw CaptionRenderError.invalid("\(asset.url.path) has no video")
      }
      video = first
      audio = try await asset.loadTracks(withMediaType: .audio).first
      (size, rate, range) = try await video.load(.naturalSize, .nominalFrameRate, .timeRange)
    } catch let error where error is CaptionRenderError || error is CancellationError {
      throw error
    } catch {
      throw CaptionRenderError.invalid("Unreadable movie \(asset.url.path): \(error)")
    }
    // shortcut: whole-number constant frame rates only (deliveries are 30 fps); a fractional
    // or variable rate needs time-based ranges and frame mapping.
    let whole = Int(Double(rate).rounded())
    guard whole > 0, abs(Double(rate) - Double(whole)) < 0.01 else {
      throw CaptionRenderError.invalid(
        "\(asset.url.path) is at \(rate) fps; only whole-number frame rates are exported")
    }
    let measured = Canvas(
      width: Int(size.width), height: Int(size.height), rate: whole,
      frames: Int((range.duration.seconds * Double(whole)).rounded()))
    if let expected, measured != expected {
      throw CaptionRenderError.invalid(
        "\(asset.url.path) is \(measured.width)x\(measured.height) at \(rate) fps for"
          + " \(measured.frames) frames, not the plan's \(expected.width)x\(expected.height)"
          + " at \(expected.rate) fps for \(expected.frames)")
    }
    return (Source(video: video, audio: audio), measured)
  }

  static func time(_ frame: Int, _ rate: Int) -> CMTime {
    CMTime(value: CMTimeValue(frame), timescale: CMTimeScale(rate))
  }

  /// Writes the joined, captioned ranges to `staging` and returns the frames written.
  /// Video frames are scaled to `outputCanvas` before burning; captions, icons and stand-ins are
  /// drawn on `captionCanvas` (a supersampled multiple of it) and downsampled, so sub-pixel
  /// outlines stay crisp at any output size.
  static func write(
    _ source: Source, segments: [CaptionExportSegment], sourceCanvas plan: Canvas,
    outputCanvas: Canvas, captionCanvas: Canvas, crop: CaptionCropRect? = nil,
    captions: inout Captions?,
    standIn: CaptionExportStandIn?,
    standIns: [CaptionExportStandIn] = [],
    countdown: CaptionExportCountdown?, to staging: URL,
    codec: CaptionVideoCodec, music: (CaptionExportMusic, CaptionExportMusicFit)?,
    progress: (@Sendable (Int, Int) -> Void)?
  ) async throws -> Int {
    let composition = AVMutableComposition()
    guard
      let video = composition.addMutableTrack(
        withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid)
    else { throw CaptionRenderError.unavailable("Cannot compose the movie's video") }
    let audio =
      source.audio == nil
      ? nil
      : composition.addMutableTrack(
        withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid)
    for segment in segments {
      let range = CMTimeRange(
        start: time(segment.startFrame, plan.rate),
        end: time(segment.endFrame, plan.rate))
      let at = time(segment.outputFrame, plan.rate)
      try video.insertTimeRange(range, of: source.video, at: at)
      if let audio, let track = source.audio {
        try audio.insertTimeRange(range, of: track, at: at)
      }
    }
    let total = segments.reduce(0) { $0 + $1.endFrame - $1.startFrame }
    let reader = try AVAssetReader(asset: composition)
    let frames = AVAssetReaderVideoCompositionOutput(
      videoTracks: [video],
      videoSettings: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA])
    frames.videoComposition = videoComposition(composition, plan: plan, frames: total)
    reader.add(frames)
    var sound: AVAssetReaderAudioMixOutput?
    // Beside the staging file, so `discard` removes it with the rest on a failure.
    let looped = staging.appendingPathExtension("music.caf")
    defer { try? FileManager.default.removeItem(at: looped) }
    var loop: AVURLAsset?
    defer { withExtendedLifetime(loop) {} }
    if let audio {
      var mix: (tracks: [AVCompositionTrack], audioMix: AVAudioMix)?
      if let (chosen, fit) = music {
        try await MusicLoopFit.render(
          chosen, fit, seconds: Double(total) / Double(plan.rate), from: chosen.from, to: looped)
        if chosen.compressorEnabled,
          Double(total) / Double(plan.rate) <= CaptionBGMCompressor.longestDuckedSeconds
        {
          try await CaptionBGMCompressor.duck(
            bgmFile: looped, byVoiceTrack: audio, in: composition)
        }
        let asset = AVURLAsset(url: looped)
        loop = asset
        mix = try await MusicLoopFit.mix(
          loop: asset, total: time(total, plan.rate), voice: audio, segments: segments,
          rate: plan.rate, into: composition, bed: chosen.segments)
      } else if segments.contains(where: \.speakerMuted) {
        // With no bed the mix is the movie's own sound alone, silenced on the ranges marked off
        // (user, 2026-12-03).
        mix = ([], MusicLoopFit.speechMix(voice: audio, segments: segments, rate: plan.rate))
      }
      let output = AVAssetReaderAudioMixOutput(
        audioTracks: [audio] + (mix?.tracks ?? []), audioSettings: pcmSettings)
      output.audioMix = mix?.audioMix
      reader.add(output)
      sound = output
    }
    let writer = try AVAssetWriter(outputURL: staging, fileType: .mp4)
    writer.shouldOptimizeForNetworkUse = true
    let picture = AVAssetWriterInput(
      mediaType: .video, outputSettings: videoSettings(plan: outputCanvas, codec: codec))
    picture.expectsMediaDataInRealTime = false
    let adaptor = AVAssetWriterInputPixelBufferAdaptor(
      assetWriterInput: picture,
      sourcePixelBufferAttributes: [
        kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
        kCVPixelBufferWidthKey as String: outputCanvas.width,
        kCVPixelBufferHeightKey as String: outputCanvas.height,
      ])
    guard writer.canAdd(picture) else {
      throw CaptionRenderError.unavailable("The encoder rejected \(codec.rawValue)")
    }
    writer.add(picture)
    let voice: AVAssetWriterInput? =
      sound == nil
      ? nil
      : AVAssetWriterInput(
        mediaType: .audio,
        outputSettings: [
          AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: audioRate,
          AVNumberOfChannelsKey: audioChannels, AVEncoderBitRateKey: audioBitRate,
        ])
    if let voice {
      voice.expectsMediaDataInRealTime = false
      guard writer.canAdd(voice) else {
        throw CaptionRenderError.unavailable("The encoder rejected AAC")
      }
      writer.add(voice)
    }
    guard reader.startReading() else {
      throw failure("Cannot read the movie", reader.error)
    }
    guard writer.startWriting() else {
      reader.cancelReading()
      throw failure("Cannot start the encoder", writer.error)
    }
    writer.startSession(atSourceTime: .zero)
    var written = 0
    var videoDone = false
    var audioDone = voice == nil
    var shown: [Int: Int]? = nil
    var shownIcons: Bool? = nil
    var shownSpans: [Int]? = nil
    let silent = speechless(captions?.titles ?? [], in: segments).map { Set($0) }
    var drawn: [UInt8] = []
    var drawnOutput: [UInt8] = []
    let standInItems = (standIn.map { [$0] } ?? []) + standIns
    // A stand-in that slides or zooms in needs its picture at each step of the way; the others
    // are one fixed picture (user, 2026-11-23). The steps are as many as the longer animation
    // lasts, so a clip that asks for a slow ease is not drawn as eight jumps (user, 2026-11-29).
    func stepCount(_ item: CaptionExportStandIn) -> Int {
      let seconds = max(item.animationSeconds, item.exitSeconds)
      return min(48, max(8, Int((seconds * Double(plan.rate)).rounded())))
    }
    let standInBitmaps: [[MotionCaptionBitmap]] = try standInItems.map { item in
      try motionBitmaps(
        of: item.image, slot: item.slot, animation: item.animation,
        steps: stepCount(item), canvas: outputCanvas)
    }
    // Going out runs the same pictures the other way, so a slide-out leaves the frame and a
    // zoom-out shrinks (user, 2026-11-23).
    let standInExitBitmaps: [[MotionCaptionBitmap]] = try standInItems.map { item in
      try motionBitmaps(
        of: item.image, slot: item.slot, animation: item.exitAnimation,
        steps: stepCount(item), canvas: outputCanvas, leaving: true)
    }
    var standInOpacities = [Double](repeating: 0, count: standInItems.count)
    let countdownRect: CGRect = {
      if let box = countdown?.box, box.count == 4 {
        return CGRect(x: box[0], y: box[1], width: box[2], height: box[3])
      }
      let side = Double(captionCanvas.width) * 0.34
      return CGRect(
        x: Double(captionCanvas.width) / 2 - side / 2,
        y: Double(captionCanvas.height) / 2 - side / 2,
        width: side, height: side)
    }()
    let countdownFill = countdown?.box?.count == 4
    let countdownBitmaps = try (countdown?.images ?? []).map {
      try bitmap(of: $0, in: countdownRect, aspectFill: countdownFill, canvas: outputCanvas)
    }
    var countdownOpacity = 0.0
    do {
      while !videoDone || !audioDone {
        try Task.checkCancellation()
        var moved = false
        if !videoDone, picture.isReadyForMoreMediaData {
          moved = true
          if let sample = frames.copyNextSampleBuffer() {
            let pts = CMSampleBufferGetPresentationTimeStamp(sample)
            let frame = Int((pts.seconds * Double(plan.rate)).rounded())
            guard let buffer = CMSampleBufferGetImageBuffer(sample),
              let delivery = deliveryFrame(frame, in: segments)
            else { throw CaptionRenderError.unavailable("The movie gave an unexpected frame") }
            if var current = captions {
              let hidesTitles =
                standIn?.hiddenCaptionWindows.contains {
                  delivery >= $0.start && delivery < $0.end
                } ?? false
              let hidden = silent[segmentIndex(frame, in: segments)]
              let state =
                hidesTitles
                ? [:] : visible(current.titles, at: delivery).filter { !hidden.contains($0.key) }
              let icons = current.iconsShown.showsIcons(at: delivery)
              let spans =
                hidesTitles
                ? []
                : current.overlay.spanIcons.indices.filter {
                  current.overlay.spanIcons[$0].shows(at: delivery)
                }
              if state != shown || icons != shownIcons || spans != shownSpans {
                let bitmaps =
                  hidesTitles
                  ? [] : try current.overlay.layers(at: delivery, hiding: hidden).map(\.bitmap)
                let under = icons ? current.nameplate : current.iconless
                let layers = (under.map { [$0] } ?? []) + bitmaps
                drawn =
                  layers.isEmpty
                  ? []
                  : CaptionFrame.composite(
                    layers, width: captionCanvas.width, height: captionCanvas.height)
                drawnOutput =
                  captionCanvas == outputCanvas
                  ? drawn
                  : try resampleCanvas(
                    drawn, width: captionCanvas.width, height: captionCanvas.height,
                    toWidth: outputCanvas.width, height: outputCanvas.height)
                shown = state
                shownIcons = icons
                shownSpans = spans
                captions = current
              }
            }
            let outputBuffer: CVPixelBuffer =
              outputCanvas == plan
              ? buffer
              : try scale(buffer, crop: crop, to: outputCanvas, pool: adaptor.pixelBufferPool)
            // The stand-in is the caption column's backdrop: it stays for its whole window and
            // the captions are burned over it. Hiding it whenever a caption appeared made it
            // blink in and out through a talking stretch (user, 2026-11-18). A registered image
            // belongs to one interval, so each of them fades on its own window (user, 2026-11-22).
            for (index, item) in standInItems.enumerated() {
              let window = item.windows.first { delivery >= $0.start && delivery < $0.end }
              let inWindow = item.windows.isEmpty || window != nil
              let step =
                item.fadeSeconds > 0
                ? 1.0 / (item.fadeSeconds * Double(plan.rate)) : 1.0
              let outStep =
                item.exitFadeSeconds > 0
                ? 1.0 / (item.exitFadeSeconds * Double(plan.rate)) : 1.0
              standInOpacities[index] =
                inWindow
                ? min(1, standInOpacities[index] + step) : max(0, standInOpacities[index] - outStep)
              if standInOpacities[index] > 0.001 {
                let span = max(1, item.animationSeconds * Double(plan.rate))
                let exitSpan = max(1, item.exitSeconds * Double(plan.rate))
                // The last frames of the window play the exit animation, fading as they go, so
                // the picture is gone on the frame the next interval starts on. A stand-in with
                // no exit animation stays whole to its last frame: fading every window made a
                // picture that runs unbroken across a cut vanish before it (user, 2026-11-24).
                let exitProgress =
                  window.map {
                    standInExitProgress(
                      delivery: delivery, window: $0, span: exitSpan,
                      exitAnimation: item.exitAnimation, easing: item.exitEasing)
                  } ?? 1
                let pictures =
                  exitProgress < 1 ? standInExitBitmaps[index] : standInBitmaps[index]
                let picture: MotionCaptionBitmap
                if pictures.count == 1 {
                  picture = pictures[0]
                } else {
                  let progress =
                    exitProgress < 1
                    ? 1 - exitProgress
                    : item.easing.eased(
                      window.map {
                        min(1, max(0, Double(delivery - $0.start) / Double(span)))
                      } ?? 1)
                  picture = pictures[
                    min(pictures.count - 1, Int(progress * Double(pictures.count - 1)))]
                }
                try burnOverlay(
                  picture, opacity: Float(standInOpacities[index] * exitProgress),
                  into: outputBuffer)
              }
            }
            if !drawnOutput.isEmpty { try CaptionFrame.burn(drawnOutput, into: outputBuffer) }
            if let countdown, !countdownBitmaps.isEmpty {
              let active = (countdown.startFrame..<countdown.endFrame).contains(delivery)
              let step =
                countdown.fadeSeconds > 0
                ? 1.0 / (countdown.fadeSeconds * Double(plan.rate)) : 1.0
              countdownOpacity =
                active
                ? min(1, countdownOpacity + step) : max(0, countdownOpacity - step)
              if countdownOpacity > 0.001 {
                let share =
                  Double(countdown.endFrame - countdown.startFrame)
                  / Double(countdownBitmaps.count)
                let rawIndex = Int(Double(delivery - countdown.startFrame) / share)
                let index = min(max(rawIndex, 0), countdownBitmaps.count - 1)
                try burnOverlay(
                  countdownBitmaps[index], opacity: Float(countdownOpacity), into: outputBuffer)
              }
            }
            guard adaptor.append(outputBuffer, withPresentationTime: pts) else {
              throw failure("The encoder rejected a frame", writer.error)
            }
            written += 1
            progress?(written, total)
          } else {
            try readerFinished(reader)
            picture.markAsFinished()
            videoDone = true
          }
        }
        if !audioDone, let voice, let sound, voice.isReadyForMoreMediaData {
          moved = true
          if let sample = sound.copyNextSampleBuffer() {
            guard voice.append(sample) else {
              throw failure("The encoder rejected audio", writer.error)
            }
          } else {
            try readerFinished(reader)
            voice.markAsFinished()
            audioDone = true
          }
        }
        if !moved { try await Task.sleep(for: writerPollInterval) }
      }
    } catch {
      reader.cancelReading()
      writer.cancelWriting()
      throw error
    }
    // Exactly the movie's length: an encoder's padding after the end would be a gap in a loop.
    writer.endSession(atSourceTime: time(total, plan.rate))
    await writer.finishWriting()
    guard writer.status == .completed else {
      throw failure("The encoder did not finish", writer.error)
    }
    return written
  }

  static func failure(_ what: String, _ cause: (any Error)?) -> CaptionRenderError {
    .unavailable(cause.map { "\(what): \($0)" } ?? what)
  }

  static func readerFinished(_ reader: AVAssetReader) throws {
    guard reader.status != .failed else {
      throw failure("Reading the movie failed", reader.error)
    }
  }

  /// Visible graphemes per showing title, the key of the composited caption canvas.
  static func visible(_ titles: [MotionCaptionTitle], at frame: Int) -> [Int: Int] {
    var result: [Int: Int] = [:]
    for (index, title) in titles.enumerated() {
      let count = title.visible(at: frame)
      if count > 0 { result[index] = count }
    }
    return result
  }

  /// One pass-through layer on the plan's canvas, with BT.709 colour properties so the
  /// compositor leaves the decoded code values as they are.
  static func videoComposition(_ composition: AVComposition, plan: Canvas, frames: Int)
    -> AVVideoComposition
  {
    let instruction = AVMutableVideoCompositionInstruction()
    instruction.timeRange = CMTimeRange(start: .zero, duration: time(frames, plan.rate))
    instruction.layerInstructions = composition.tracks(withMediaType: .video).map {
      AVMutableVideoCompositionLayerInstruction(assetTrack: $0)
    }
    let result = AVMutableVideoComposition()
    result.renderSize = CGSize(width: plan.width, height: plan.height)
    result.frameDuration = time(1, plan.rate)
    result.instructions = [instruction]
    result.colorPrimaries = AVVideoColorPrimaries_ITU_R_709_2
    result.colorTransferFunction = AVVideoTransferFunction_ITU_R_709_2
    result.colorYCbCrMatrix = AVVideoYCbCrMatrix_ITU_R_709_2
    return result
  }

  /// The caption canvas at `captionSupersample` times `canvas`.
  static func supersampled(_ canvas: Canvas) -> Canvas {
    guard captionSupersample > 1 else { return canvas }
    return Canvas(
      width: canvas.width * captionSupersample, height: canvas.height * captionSupersample,
      rate: canvas.rate, frames: canvas.frames)
  }

  /// A straight-alpha RGBA canvas resampled to another size, in premultiplied space so no dark
  /// fringe appears on partly transparent edges.
  static func resampleCanvas(
    _ straight: [UInt8], width: Int, height: Int, toWidth: Int, height targetHeight: Int
  ) throws -> [UInt8] {
    var canvas = straight
    guard width > 0, height > 0, toWidth > 0, targetHeight > 0,
      straight.count == width * height * 4
    else { return [] }
    guard
      let space = MotionCaptionBitmap.videoColorSpace ?? CGColorSpace(name: CGColorSpace.sRGB),
      let source = CGContext(
        data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
        space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue),
      let target = CGContext(
        data: nil, width: toWidth, height: targetHeight, bitsPerComponent: 8,
        bytesPerRow: toWidth * 4, space: space,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
    else { throw CaptionRenderError.unavailable("Cannot resample a caption canvas") }
    // Premultiply the straight-alpha source once, then let CoreGraphics filter it.
    canvas.withUnsafeMutableBytes { raw in
      let pixels = raw.bindMemory(to: UInt8.self)
      for index in stride(from: 0, to: width * height * 4, by: 4) {
        let alpha = Float(pixels[index + 3]) / 255
        for channel in 0..<3 {
          pixels[index + channel] = UInt8(min(255, Float(pixels[index + channel]) * alpha + 0.5))
        }
      }
      source.data?.copyMemory(from: raw.baseAddress!, byteCount: width * height * 4)
    }
    guard let image = source.makeImage() else {
      throw CaptionRenderError.unavailable("Cannot read a caption canvas")
    }
    target.clear(CGRect(x: 0, y: 0, width: toWidth, height: targetHeight))
    target.interpolationQuality = .high
    target.draw(image, in: CGRect(x: 0, y: 0, width: toWidth, height: targetHeight))
    guard let data = target.data else {
      throw CaptionRenderError.unavailable("Cannot read the resampled canvas")
    }
    let count = toWidth * targetHeight * 4
    var result = [UInt8](repeating: 0, count: count)
    let sourcePointer = data.bindMemory(to: UInt8.self, capacity: count)
    for index in stride(from: 0, to: count, by: 4) {
      let alpha = sourcePointer[index + 3]
      guard alpha > 0 else { continue }
      if alpha == 255 {
        result[index] = sourcePointer[index]
        result[index + 1] = sourcePointer[index + 1]
        result[index + 2] = sourcePointer[index + 2]
        result[index + 3] = 255
      } else {
        let inverse = 255.0 / Float(alpha)
        for channel in 0..<3 {
          result[index + channel] = UInt8(
            min(255, Float(sourcePointer[index + channel]) * inverse + 0.5))
        }
        result[index + 3] = alpha
      }
    }
    return result
  }

  /// Target canvas scaled so its short edge is at most `maxShortEdge` (even dimensions).
  static func scaledCanvas(_ plan: Canvas, maxShortEdge: Int?) -> Canvas {
    guard let maxShortEdge, maxShortEdge > 0, min(plan.width, plan.height) > maxShortEdge else {
      return plan
    }
    let width: Int
    let height: Int
    if plan.width <= plan.height {
      width = maxShortEdge & ~1
      height = max(2, Int((Double(plan.height) * Double(width) / Double(plan.width) / 2).rounded()) * 2)
    } else {
      height = maxShortEdge & ~1
      width = max(2, Int((Double(plan.width) * Double(height) / Double(plan.height) / 2).rounded()) * 2)
    }
    return Canvas(width: width, height: height, rate: plan.rate, frames: plan.frames)
  }

  /// Renders `image` into `rect` on `canvas` (top-left origin), aspect-fill cropped or aspect-fit.
  /// The pictures a stand-in animation draws: one fixed picture for `none` and `fade`, else the
  /// slot moving through each step of the way (user, 2026-11-23). Coming in starts off screen and
  /// ends in place; going out starts in place and ends off screen.
  static func motionBitmaps(
    of image: CGImage, slot: CGRect, animation: CaptionStandInAnimation, steps: Int,
    canvas: Canvas, leaving: Bool = false
  ) throws -> [MotionCaptionBitmap] {
    switch animation {
    case .none, .fade:
      return [try bitmap(of: image, in: slot, aspectFill: false, canvas: canvas)]
    case .slide:
      let travel = slot.minX + slot.width
      return try (0..<steps).map { step in
        let progress = Double(step) / Double(steps - 1)
        var rect = slot
        rect.origin.x += (leaving ? progress : progress - 1) * travel
        return try bitmap(of: image, in: rect, aspectFill: false, canvas: canvas)
      }
    case .scale:
      return try (0..<steps).map { step in
        let progress = Double(step) / Double(steps - 1)
        let share = leaving ? 1 - 0.3 * progress : 0.7 + 0.3 * progress
        let width = slot.width * share
        let height = slot.height * share
        return try bitmap(
          of: image,
          in: CGRect(
            x: slot.midX - width / 2, y: slot.midY - height / 2, width: width, height: height),
          aspectFill: false, canvas: canvas)
      }
    }
  }

  static func bitmap(of image: CGImage, in rect: CGRect, aspectFill: Bool, canvas: Canvas) throws
    -> MotionCaptionBitmap
  {
    let boxWidth = max(1, Int(rect.width.rounded()))
    let boxHeight = max(1, Int(rect.height.rounded()))
    let originX = Int(rect.minX.rounded())
    let originY = Int(rect.minY.rounded())
    guard
      let space = CGColorSpace(name: CGColorSpace.sRGB),
      let context = CGContext(
        data: nil, width: boxWidth, height: boxHeight, bitsPerComponent: 8,
        bytesPerRow: boxWidth * 4, space: space,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
    else { throw CaptionRenderError.unavailable("Cannot allocate overlay bitmap") }
    context.clear(CGRect(x: 0, y: 0, width: boxWidth, height: boxHeight))
    let srcW = Double(image.width)
    let srcH = Double(image.height)
    let scaleX = Double(boxWidth) / max(srcW, 1)
    let scaleY = Double(boxHeight) / max(srcH, 1)
    let factor = aspectFill ? max(scaleX, scaleY) : min(scaleX, scaleY)
    let drawW = srcW * factor
    let drawH = srcH * factor
    let drawRect = CGRect(
      x: (Double(boxWidth) - drawW) / 2, y: (Double(boxHeight) - drawH) / 2,
      width: drawW, height: drawH)
    context.interpolationQuality = .high
    context.draw(image, in: drawRect)
    guard let data = context.data else {
      throw CaptionRenderError.unavailable("Cannot read overlay bitmap")
    }
    let count = boxWidth * boxHeight * 4
    var rgba = [UInt8](repeating: 0, count: count)
    let ptr = data.bindMemory(to: UInt8.self, capacity: count)
    for i in stride(from: 0, to: count, by: 4) {
      let a = ptr[i + 3]
      if a == 0 { continue }
      if a == 255 {
        rgba[i] = ptr[i]
        rgba[i + 1] = ptr[i + 1]
        rgba[i + 2] = ptr[i + 2]
        rgba[i + 3] = 255
      } else {
        let inv = 255.0 / Float(a)
        rgba[i] = UInt8(min(255, Float(ptr[i]) * inv + 0.5))
        rgba[i + 1] = UInt8(min(255, Float(ptr[i + 1]) * inv + 0.5))
        rgba[i + 2] = UInt8(min(255, Float(ptr[i + 2]) * inv + 0.5))
        rgba[i + 3] = a
      }
    }
    return MotionCaptionBitmap(
      originX: originX, originY: originY, width: boxWidth, height: boxHeight, rgba: rgba)
  }

  /// Composites `bitmap` scaled by `opacity` directly onto an opaque 32BGRA `frame`.
  static func burnOverlay(_ bitmap: MotionCaptionBitmap, opacity: Float, into frame: CVPixelBuffer)
    throws
  {
    let width = CVPixelBufferGetWidth(frame)
    let height = CVPixelBufferGetHeight(frame)
    guard CVPixelBufferGetPixelFormatType(frame) == kCVPixelFormatType_32BGRA,
      CVPixelBufferLockBaseAddress(frame, []) == kCVReturnSuccess
    else { throw CaptionRenderError.unavailable("Cannot lock a video frame for overlay") }
    defer { CVPixelBufferUnlockBaseAddress(frame, []) }
    guard let base = CVPixelBufferGetBaseAddress(frame) else {
      throw CaptionRenderError.unavailable("Cannot address a video frame for overlay")
    }
    let rowBytes = CVPixelBufferGetBytesPerRow(frame)
    let pixels = base.bindMemory(to: UInt8.self, capacity: rowBytes * height)
    for row in 0..<bitmap.height {
      let y = bitmap.originY + row
      guard (0..<height).contains(y) else { continue }
      for col in 0..<bitmap.width {
        let x = bitmap.originX + col
        guard (0..<width).contains(x) else { continue }
        let src = (row * bitmap.width + col) * 4
        let alpha = bitmap.rgba[src + 3]
        guard alpha > 0 else { continue }
        let top = (Float(alpha) / 255) * opacity
        let under = 1 - top
        let dst = y * rowBytes + x * 4
        pixels[dst] = UInt8(min(max(Float(bitmap.rgba[src + 2]) * top + Float(pixels[dst]) * under, 0), 255) + 0.5)
        pixels[dst + 1] = UInt8(min(max(Float(bitmap.rgba[src + 1]) * top + Float(pixels[dst + 1]) * under, 0), 255) + 0.5)
        pixels[dst + 2] = UInt8(min(max(Float(bitmap.rgba[src]) * top + Float(pixels[dst + 2]) * under, 0), 255) + 0.5)
      }
    }
  }

  /// Scales a 32BGRA `CVPixelBuffer` to `target` using Accelerate vImage.
  static func scale(
    _ source: CVPixelBuffer, crop: CaptionCropRect? = nil, to target: Canvas,
    pool: CVPixelBufferPool?
  ) throws
    -> CVPixelBuffer
  {
    var outBuffer: CVPixelBuffer?
    let status: CVReturn
    if let pool {
      status = CVPixelBufferPoolCreatePixelBuffer(nil, pool, &outBuffer)
    } else {
      status = CVPixelBufferCreate(
        nil, target.width, target.height, kCVPixelFormatType_32BGRA, nil, &outBuffer)
    }
    guard status == kCVReturnSuccess, let dest = outBuffer else {
      throw CaptionRenderError.unavailable("Cannot allocate scaled video frame")
    }
    guard CVPixelBufferLockBaseAddress(source, .readOnly) == kCVReturnSuccess else {
      throw CaptionRenderError.unavailable("Cannot lock source frame for scaling")
    }
    defer { CVPixelBufferUnlockBaseAddress(source, .readOnly) }
    guard CVPixelBufferLockBaseAddress(dest, []) == kCVReturnSuccess else {
      throw CaptionRenderError.unavailable("Cannot lock target frame for scaling")
    }
    defer { CVPixelBufferUnlockBaseAddress(dest, []) }
    guard let srcBase = CVPixelBufferGetBaseAddress(source),
      let dstBase = CVPixelBufferGetBaseAddress(dest)
    else { throw CaptionRenderError.unavailable("Cannot address frames for scaling") }
    let srcRowBytes = CVPixelBufferGetBytesPerRow(source)
    // The window is read in place: its first pixel is the frame's, offset by the crop's origin.
    let window = crop ?? CaptionCropRect(
      x: 0, y: 0, width: CVPixelBufferGetWidth(source), height: CVPixelBufferGetHeight(source))
    var srcImg = vImage_Buffer(
      data: srcBase.advanced(by: window.y * srcRowBytes + window.x * 4),
      height: vImagePixelCount(window.height),
      width: vImagePixelCount(window.width),
      rowBytes: srcRowBytes)
    var dstImg = vImage_Buffer(
      data: dstBase,
      height: vImagePixelCount(target.height),
      width: vImagePixelCount(target.width),
      rowBytes: CVPixelBufferGetBytesPerRow(dest))
    let err = vImageScale_ARGB8888(&srcImg, &dstImg, nil, vImage_Flags(kvImageHighQualityResampling))
    guard err == kvImageNoError else {
      throw CaptionRenderError.unavailable("Frame scaling failed (\(err))")
    }
    return dest
  }

  /// Scales a `MotionCaptionBitmap` cleanly via high-quality CoreGraphics resampling, keeping
  /// its `videoColorSpace` code values untouched.
  static func scaledBitmap(_ source: MotionCaptionBitmap, by factor: Double) throws
    -> MotionCaptionBitmap
  {
    let targetW = max(1, Int((Double(source.width) * factor).rounded()))
    let targetH = max(1, Int((Double(source.height) * factor).rounded()))
    let resampled = try resampleVideoBitmap(source, toWidth: targetW, height: targetH)
    return MotionCaptionBitmap(
      originX: Int((Double(source.originX) * factor).rounded()),
      originY: Int((Double(source.originY) * factor).rounded()),
      width: targetW, height: targetH, rgba: resampled)
  }

  static func scaledBitmap(_ source: MotionCaptionBitmap, toWidth width: Int, height: Int) throws
    -> MotionCaptionBitmap
  {
    let resampled = try resampleVideoBitmap(source, toWidth: width, height: height)
    return MotionCaptionBitmap(
      originX: 0, originY: 0, width: width, height: height, rgba: resampled)
  }

  private static func resampleVideoBitmap(
    _ source: MotionCaptionBitmap, toWidth width: Int, height: Int
  ) throws -> [UInt8] {
    let cg = try source.image()
    guard
      let space = MotionCaptionBitmap.videoColorSpace ?? CGColorSpace(name: CGColorSpace.sRGB),
      let context = CGContext(
        data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
        space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
    else { throw CaptionRenderError.unavailable("Cannot allocate scaled bitmap") }
    context.clear(CGRect(x: 0, y: 0, width: width, height: height))
    context.interpolationQuality = .high
    context.draw(cg, in: CGRect(x: 0, y: 0, width: width, height: height))
    guard let data = context.data else {
      throw CaptionRenderError.unavailable("Cannot read scaled bitmap")
    }
    let count = width * height * 4
    var rgba = [UInt8](repeating: 0, count: count)
    let ptr = data.bindMemory(to: UInt8.self, capacity: count)
    for i in stride(from: 0, to: count, by: 4) {
      let a = ptr[i + 3]
      if a == 0 { continue }
      if a == 255 {
        rgba[i] = ptr[i]
        rgba[i + 1] = ptr[i + 1]
        rgba[i + 2] = ptr[i + 2]
        rgba[i + 3] = 255
      } else {
        let inv = 255.0 / Float(a)
        rgba[i] = UInt8(min(255, Float(ptr[i]) * inv + 0.5))
        rgba[i + 1] = UInt8(min(255, Float(ptr[i + 1]) * inv + 0.5))
        rgba[i + 2] = UInt8(min(255, Float(ptr[i + 2]) * inv + 0.5))
        rgba[i + 3] = a
      }
    }
    return rgba
  }

  /// The writer input's settings; `[String: Any]` is AVAssetWriterInput's own parameter type.
  static func videoSettings(plan: Canvas, codec: CaptionVideoCodec) -> [String: Any] {
    var compression: [String: Any] = [
      AVVideoAverageBitRateKey: Int(Double(plan.width * plan.height * plan.rate) * bitsPerPixel),
      AVVideoExpectedSourceFrameRateKey: plan.rate,
      AVVideoMaxKeyFrameIntervalKey: plan.rate * 2,
    ]
    if codec == .h264 {
      compression[AVVideoProfileLevelKey] = AVVideoProfileLevelH264HighAutoLevel
    }
    return [
      AVVideoCodecKey: codec == .h264 ? AVVideoCodecType.h264 : AVVideoCodecType.hevc,
      AVVideoWidthKey: plan.width, AVVideoHeightKey: plan.height,
      AVVideoCompressionPropertiesKey: compression,
      AVVideoColorPropertiesKey: [
        AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_709_2,
        AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_709_2,
        AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_709_2,
      ],
    ]
  }

  /// The staged movie holds exactly `frames` video samples (and audio when the source had it).
  static func verify(_ staged: URL, frames: Int, audio: Bool) async throws {
    let asset = AVURLAsset(url: staged)
    let videos = try await asset.loadTracks(withMediaType: .video)
    let sounds = try await asset.loadTracks(withMediaType: .audio)
    guard let video = videos.first, videos.count == 1, sounds.count == (audio ? 1 : 0) else {
      throw CaptionRenderError.unavailable("The exported movie lacks its tracks")
    }
    let reader = try AVAssetReader(asset: asset)
    let output = AVAssetReaderTrackOutput(track: video, outputSettings: nil)
    reader.add(output)
    guard reader.startReading() else {
      throw CaptionRenderError.unavailable("Cannot read back the exported movie")
    }
    var count = 0
    while let sample = output.copyNextSampleBuffer() {
      count += CMSampleBufferGetNumSamples(sample)
    }
    try readerFinished(reader)
    guard count == frames else {
      throw CaptionRenderError.unavailable(
        "The exported movie holds \(count) frames, not \(frames)")
    }
  }
}
