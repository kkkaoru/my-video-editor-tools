import CoreGraphics
import Foundation
import ImageIO

/// One `caption-burn` invocation: export (ranges of) a delivery with its caption plan burned in.
///
///     caption-burn MOVIE PLAN.captions.json OUTPUT.mp4 [--range START:END]...
///       [--no-nameplate] [--nameplate-font FONT] [--no-gradient] [--top #RRGGBB]
///       [--bottom #RRGGBB] [--border #RRGGBB] [--codec h264|hevc] [--over-burned] [--layout FILE]
///       [--mode plan|aboveFace|bottom|top|center] [--offset-x PX] [--offset-y PX]
///       [--shadow-colour #RRGGBB] [--shadow-offset-y PX] [--shadow-blur PX]
///       [--shadow-opacity 0...1] [--no-shadow]
///       [--speaker ID]... [--hide-speaker ID]... [--music FILE [--music-gain-db DB]]
///     caption-burn check-loop MOVIE
///
/// `--music` moves the ranges' ends into pauses (`LoopBoundary`) and mixes a BGM under the export
/// so that it wraps with it (`CaptionExportMusic`); the report's `loopAudio` says how clean the
/// wrap measures. `check-loop` measures any movie's wrap and fails unless it is clean.
/// `--speaker` keeps only the named speakers' titles and `--hide-speaker` drops a speaker's
/// (`unassigned`: titles without a speaker); positions are resolved before, so shown titles
/// never move. A version-2 plan's speakers keep their own colours (`--no-gradient`: each its
/// top colour); `--top`/`--bottom` recolour the unassigned titles and `--border` their white
/// border (the Viewer's look). `--shadow-colour`,
/// `--shadow-offset-y`, `--shadow-blur` and `--shadow-opacity` restyle the shadow and
/// `--no-shadow` draws none; the plan's shadow is kept otherwise.
///
/// Captions are placed by `FILE`, else by the movie's `<stem>.caption-layout.json`, else where
/// the plan puts them; `--mode` and the offsets override the layout's, and `aboveFace` reads the
/// movie's `<stem>.faces.json`.
/// Ranges are seconds on the delivery's clock, joined in the order given (any order, overlaps
/// allowed); none is the whole delivery. A plan's
/// nameplate (unless already burned) is drawn from the icon beside the plan and the font file
/// the plan names, found by name and SHA-256 beside the plan or in the font folders the
/// pipeline reads (`FONT` overrides the search); `--no-nameplate` leaves it out.
public struct CaptionBurnCommand: Equatable, Sendable {
  public static let usage =
    "usage: caption-burn MOVIE PLAN OUTPUT.mp4 [--range START:END]... [--no-nameplate]"
    + " [--nameplate-font FONT] [--no-gradient] [--top #RRGGBB] [--bottom #RRGGBB] [--border #RRGGBB]"
    + " [--codec h264|hevc] [--over-burned] [--layout FILE]"
    + " [--mode plan|aboveFace|bottom|top|center] [--offset-x PX] [--offset-y PX]"
    + " [--shadow-colour #RRGGBB] [--shadow-offset-y PX] [--shadow-blur PX]"
    + " [--shadow-opacity 0...1] [--no-shadow]"
    + " [--speaker ID]... [--hide-speaker ID]... [--music FILE [--music-gain-db DB]]"

  public let movie: URL
  public let plan: URL
  public let output: URL
  public let ranges: [CaptionExportRange]?
  public let nameplate: Bool
  public let nameplateFont: URL?
  public let gradient: Bool
  public let top: String?
  public let bottom: String?
  public let border: String?
  public let codec: CaptionVideoCodec
  public let overBurned: Bool
  public let layout: URL?
  public let mode: CaptionLayout.Mode?
  public let offsetX: Double?
  public let offsetY: Double?
  /// The shadow asked for, over the plan's own; nil keeps the plan's.
  public let shadow: CaptionShadow?
  /// The speakers to keep (nil: all) and to drop.
  public let speakers: Set<String>?
  public let hiddenSpeakers: Set<String>
  public let music: CaptionExportMusic?
  public let maxShortEdge: Int?

  /// Parses the arguments after the program name; relative paths are against `directory`.
  public init(arguments: [String], directory: URL) throws {
    var positional: [URL] = []
    var ranges: [CaptionExportRange] = []
    var nameplate = true
    var font: URL?
    var gradient = true
    var top: String?
    var bottom: String?
    var border: String?
    var codec = CaptionVideoCodec.h264
    var overBurned = false
    var layout: URL?
    var mode: CaptionLayout.Mode?
    var offsetX: Double?
    var offsetY: Double?
    var shadowColour: String?
    var shadowOffsetY: Double?
    var shadowSigma: Double?
    var shadowOpacity: Double?
    var noShadow = false
    var speakers: Set<String>?
    var hidden: Set<String> = []
    var musicFile: URL?
    var musicGain = 0.0
    var musicCompressor = true
    var maxShortEdge: Int?
    var rest = ArraySlice(arguments)
    func value() throws -> String {
      guard let next = rest.popFirst() else { throw CaptionRenderError.invalid(Self.usage) }
      return next
    }
    while let argument = rest.popFirst() {
      switch argument {
      case "--range": ranges.append(try Self.range(try value()))
      case "--no-nameplate": nameplate = false
      case "--nameplate-font": font = Self.path(try value(), directory)
      case "--no-gradient": gradient = false
      case "--top": top = try value()
      case "--bottom": bottom = try value()
      case "--border": border = try value()
      case "--codec":
        guard let chosen = CaptionVideoCodec(rawValue: try value()) else {
          throw CaptionRenderError.invalid(Self.usage)
        }
        codec = chosen
      case "--over-burned": overBurned = true
      case "--layout": layout = Self.path(try value(), directory)
      case "--mode":
        guard let chosen = CaptionLayout.Mode(rawValue: try value()) else {
          throw CaptionRenderError.invalid(Self.usage)
        }
        mode = chosen
      case "--offset-x": offsetX = try Self.number(try value())
      case "--offset-y": offsetY = try Self.number(try value())
      case "--shadow-colour": shadowColour = try value()
      case "--shadow-offset-y": shadowOffsetY = try Self.number(try value())
      case "--shadow-blur": shadowSigma = try Self.number(try value())
      case "--shadow-opacity": shadowOpacity = try Self.number(try value())
      case "--no-shadow": noShadow = true
      case "--speaker": speakers = (speakers ?? []).union([try value()])
      case "--hide-speaker": hidden.insert(try value())
      case "--music": musicFile = Self.path(try value(), directory)
      case "--music-gain-db": musicGain = try Self.number(try value())
      case "--no-bgm-compressor": musicCompressor = false
      case "--720p": maxShortEdge = 720
      case let path where !path.hasPrefix("--"):
        positional.append(Self.path(path, directory))
      default: throw CaptionRenderError.invalid(Self.usage)
      }
    }
    guard positional.count == 3 else { throw CaptionRenderError.invalid(Self.usage) }
    movie = positional[0]
    plan = positional[1]
    output = positional[2]
    self.ranges = ranges.isEmpty ? nil : ranges
    self.nameplate = nameplate
    nameplateFont = font
    self.gradient = gradient
    self.top = top
    self.bottom = bottom
    self.border = border
    self.codec = codec
    self.overBurned = overBurned
    self.layout = layout
    self.mode = mode
    self.offsetX = offsetX
    self.offsetY = offsetY
    let styledShadow =
      shadowColour != nil || shadowOffsetY != nil || shadowSigma != nil || shadowOpacity != nil
    let shadow: CaptionShadow? =
      noShadow || styledShadow
      ? CaptionShadow(
        colour: shadowColour ?? "#000000", offsetY: shadowOffsetY, sigma: shadowSigma,
        opacity: noShadow ? 0 : shadowOpacity) : nil
    try shadow?.validate()
    self.shadow = shadow
    self.speakers = speakers
    hiddenSpeakers = hidden
    music = musicFile.map {
      CaptionExportMusic(
        file: $0, gain: Float(pow(10, musicGain / 20)), compressorEnabled: musicCompressor)
    }
    self.maxShortEdge = maxShortEdge
  }

  static func number(_ text: String) throws -> Double {
    guard let value = Double(text), value.isFinite else {
      throw CaptionRenderError.invalid("Not a finite number: \(text)")
    }
    return value
  }

  /// The movie's sibling with `suffix` in place of its extension.
  func sibling(_ suffix: String) -> URL {
    movie.deletingLastPathComponent().appendingPathComponent(
      movie.deletingPathExtension().lastPathComponent + suffix)
  }

  /// The layout asked for: `--layout`, else the movie's own, else the plan's positions, with the
  /// command-line overrides.
  func resolvedLayout() throws -> CaptionLayout {
    let own = sibling(CaptionLayout.suffix)
    let file = layout ?? (FileManager.default.fileExists(atPath: own.path) ? own : nil)
    let base = try file.map { try CaptionLayout.decode(try Self.read($0)) } ?? .plan
    return base.overriding(mode: mode, offsetX: offsetX, offsetY: offsetY)
  }

  /// The movie's face track, when it has one.
  func faces() throws -> CaptionFaces? {
    let file = sibling(CaptionFaces.suffix)
    guard FileManager.default.fileExists(atPath: file.path) else { return nil }
    return try CaptionFaces.decode(try Self.read(file))
  }

  static func path(_ text: String, _ directory: URL) -> URL {
    (text.hasPrefix("/") ? URL(fileURLWithPath: text) : directory.appendingPathComponent(text))
      .standardizedFileURL
  }

  static func range(_ text: String) throws -> CaptionExportRange {
    let parts = text.split(separator: ":", omittingEmptySubsequences: false)
    guard parts.count == 2, let start = Double(parts[0]), let end = Double(parts[1]) else {
      throw CaptionRenderError.invalid("A range is START:END seconds, not \(text)")
    }
    return CaptionExportRange(start: start, end: end)
  }

  /// The face colours asked for, over the plan's own; nil when nothing was asked.
  public func fill(for style: MotionCaptionStyle) -> CaptionFill? {
    guard !gradient || top != nil || bottom != nil || border != nil else { return nil }
    return CaptionFill(
      top: top ?? style.gradientTop, bottom: bottom ?? style.gradientBottom, gradient: gradient,
      border: border)
  }

  /// Reads the plan and its nameplate files, exports, and returns the report.
  public func run(progress: (@Sendable (Int, Int) -> Void)? = nil) async throws
    -> CaptionExportReport
  {
    let plan = try CaptionEdits.applying(
      beside: self.plan, to: CaptionPlan.decode(try Self.read(self.plan)))
    var bitmap: MotionCaptionBitmap?
    if nameplate, let plate = plan.nameplate, !plate.burned {
      let font =
        try nameplateFont.map(Self.read)
        ?? Self.font(
          plate, roots: [self.plan.deletingLastPathComponent()] + Self.fontRoots)
      bitmap = try CaptionNameplateRenderer.bitmap(
        plate,
        icon: try Self.read(
          self.plan.deletingLastPathComponent().appendingPathComponent(plate.icon)),
        font: font, canvasWidth: plan.width, canvasHeight: plan.height)
    }
    // Resolved with every title, then the speakers chosen: shown titles keep their places.
    let shown = try CaptionPlacement.resolve(
      plan: plan, layout: try resolvedLayout(), faces: try faces()
    ).showing(only: speakers, hiding: hiddenSpeakers)
    var icons: MotionCaptionBitmap?
    var logoOnly: MotionCaptionBitmap?
    var spanIcons: [CaptionSpanIcon] = []
    if nameplate {
      let ids = (plan.speakers ?? []).map(\.id).filter {
        (speakers?.contains($0) ?? true) && !hiddenSpeakers.contains($0)
      }
      var files: [String: Data] = [:]
      for speaker in plan.speakers ?? [] where ids.contains(speaker.id) {
        guard let icon = speaker.icon else { continue }
        files[speaker.id] = try Self.read(
          self.plan.deletingLastPathComponent().appendingPathComponent(icon))
      }
      if let logo = plan.logo {
        files[CaptionSpeakerIcons.logoKey] = try Self.read(
          self.plan.deletingLastPathComponent().appendingPathComponent(logo.image))
      }
      icons = try CaptionSpeakerIcons.bitmap(plan, icons: files, showing: Set(ids))
      // The placed spans: icons move with their captions.
      spanIcons = try CaptionSpeakerIcons.spanIcons(shown, icons: files, showing: Set(ids))
      if plan.iconsHidden != nil {
        logoOnly = try CaptionSpeakerIcons.bitmap(plan, icons: files, showing: [])
      }
    }
    var chosen = ranges
    if music != nil, let wanted = ranges {
      chosen = try await LoopBoundary.snapped(movie: movie, ranges: wanted)
    }
    let standIn = marshmallowStandIn(plan: plan, segments: chosen)
    return try await CaptionExport.export(
      movie: movie, plan: shown, ranges: chosen, fill: fill(for: plan.style),
      shadow: shadow, speakerFills: plan.speakerFills(gradient: gradient),
      nameplate: CaptionUnderlay.bitmap(
        nameplate: bitmap, icons: icons, width: plan.width, height: plan.height),
      iconless: CaptionUnderlay.bitmap(
        nameplate: bitmap, icons: logoOnly, width: plan.width, height: plan.height),
      spanIcons: spanIcons, standIn: standIn, output: output,
      codec: codec, allowBurned: overBurned, music: music, maxShortEdge: maxShortEdge,
      progress: progress)
  }

  private struct MarshmallowRecord: Decodable {
    struct Interval: Decodable {
      let startFrame: Int
      let endFrame: Int
      let hidesCaptions: Bool?
    }
    let enabled: Bool?
    let safeLeft: Int?
    let safeRight: Int?
    let safeTop: Int?
    let intervals: [Interval]
  }

  func marshmallowStandIn(plan: CaptionPlan, segments: [CaptionExportRange]? = nil)
    -> CaptionExportStandIn?
  {
    let sidecarURL = sibling(".marshmallow.json")
    guard let data = try? Data(contentsOf: sidecarURL),
      let record = try? JSONDecoder().decode(MarshmallowRecord.self, from: data),
      record.enabled != false, !record.intervals.isEmpty
    else { return nil }
    let cardURL = sibling(".marshmallow.png")
    guard let source = CGImageSourceCreateWithURL(cardURL as CFURL, nil),
      let image = CGImageSourceCreateImageAtIndex(source, 0, nil)
    else { return nil }
    let defaultTop = Int((0.054 * Double(plan.height)).rounded())
    let left = Double(max(0, plan.safeLeft ?? record.safeLeft ?? 0))
    let right = Double(max(0, plan.safeRight ?? record.safeRight ?? 0))
    let top = Double(
      max(0, plan.safeTop ?? record.safeTop.flatMap { $0 > 0 ? $0 : nil } ?? defaultTop))
    let safeWidth = max(1, Double(plan.width) - left - right)
    let wantedHeight =
      (safeWidth * Double(max(1, image.height)) / Double(max(1, image.width))).rounded()
    let maxHeight = max(1, Double(plan.height) - top)
    let slot: CGRect
    if wantedHeight <= maxHeight {
      slot = CGRect(x: left, y: top, width: safeWidth, height: wantedHeight)
    } else {
      let cardWidth =
        (maxHeight * Double(max(1, image.width)) / Double(max(1, image.height))).rounded()
      slot = CGRect(
        x: left + (safeWidth - cardWidth) / 2, y: top, width: cardWidth, height: maxHeight)
    }
    let segmentStarts = (segments ?? []).map { Int(($0.start * Double(plan.rate)).rounded()) }
    let windows: [(Int, Int)] = record.intervals.map { interval in
      let snappedStart =
        segmentStarts.first {
          interval.startFrame > $0 && interval.startFrame - $0 <= plan.rate
        } ?? interval.startFrame
      let delta = interval.startFrame - snappedStart
      return (snappedStart, max(snappedStart + 1, interval.endFrame - delta))
    }
    let hidden: [(Int, Int)] = zip(record.intervals, windows).compactMap { interval, window in
      (interval.hidesCaptions ?? true) ? window : nil
    }
    return CaptionExportStandIn(
      image: image, slot: slot, windows: windows, hiddenCaptionWindows: hidden, fadeSeconds: 0)
  }

  /// The font folders `replay.caption_resource_inputs.font_roots` reads, in its order.
  static let fontRoots = [
    URL(fileURLWithPath: "/Library/Fonts"), URL(fileURLWithPath: "/System/Library/Fonts"),
    FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Fonts"),
  ]

  /// The first `roots/nameFont` whose SHA-256 is the plan's.
  static func font(_ plate: CaptionNameplate, roots: [URL]) throws -> Data {
    var mismatched: [String] = []
    for root in roots {
      let url = root.appendingPathComponent(plate.nameFont)
      guard FileManager.default.fileExists(atPath: url.path) else { continue }
      let data = try read(url)
      if CaptionNameplateRenderer.digest(data) == plate.nameFontSha256 { return data }
      mismatched.append(url.path)
    }
    throw CaptionRenderError.invalid(
      mismatched.isEmpty
        ? "Nameplate font \(plate.nameFont) is in none of \(roots.map(\.path)); pass"
          + " --nameplate-font FILE or --no-nameplate"
        : "Nameplate font \(mismatched.joined(separator: ", ")) is not the plan's"
          + " (SHA-256 \(plate.nameFontSha256)); pass --nameplate-font FILE or --no-nameplate")
  }

  static func read(_ url: URL) throws -> Data {
    do {
      return try Data(contentsOf: url)
    } catch {
      throw CaptionRenderError.invalid("Cannot read \(url.path): \(error.localizedDescription)")
    }
  }
}
