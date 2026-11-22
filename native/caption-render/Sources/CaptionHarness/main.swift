import AVFoundation
import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

import CaptionRender

/// Renders a delivery's caption plan over its own frames and reports where captions and
/// speaker icons collide, so a position problem is measured instead of guessed.
///
///     caption-harness MOVIE PLAN [--frame N]... [--time SECONDS]... [--out DIR]
///       [--layout FILE]
///
/// Each frame is written as `<out>/frame-<N>.png` with the plan and its edits drawn exactly as
/// the viewers draw them (edits beside the plan, the plan's layout, the span icons). For every
/// frame the report lists each icon's and each caption's drawn rectangle and their overlap, so a
/// caption reaching into its speaker's icon is a number, not an impression.
enum Harness {
  static let usage = "usage: caption-harness MOVIE PLAN [--frame N]... [--time S]... [--out DIR]"

  static func run(_ arguments: [String]) throws {
    let options = try Options(arguments)
    let plan = try CaptionEdits.applying(beside: options.plan, to: CaptionPlan.decode(
      try Data(contentsOf: options.plan)))
    let layout = try options.layout.map {
      try JSONDecoder().decode(CaptionLayout.self, from: Data(contentsOf: $0))
    }
    let faces = options.faces
    var overlay = try CaptionOverlay(plan: plan, layout: layout, faces: faces)
    try FileManager.default.createDirectory(at: options.out, withIntermediateDirectories: true)
    let frames = try options.frames(of: options.movie)
    print("movie\t\(options.movie.lastPathComponent)")
    print("titles\t\(plan.titles.count)\ticons\t\(plan.iconSpans?.count ?? 0)")
    if options.placementsOnly {
      let placed = try CaptionPlacement.placements(
        plan: plan, layout: layout ?? CaptionLayout(mode: .plan), faces: faces)
      for (index, title) in plan.titles.enumerated() {
        let place = placed[index]
        print(
          "place\t\(index)\t\(title.startFrame)..\(title.endFrame)\t\(title.speaker ?? "-")"
            + "\tplan \(fmt(title.x)),\(fmt(title.y))\tgot \(fmt(place.x)),\(fmt(place.y))"
            + "\t\(place.basis.rawValue)\t\(title.text.replacingOccurrences(of: "\n", with: "/"))")
      }
      return
    }
    print("overlayTitles\t\(overlay.titles.count)")
    for title in plan.titles.prefix(3) {
      print("title\t\(title.startFrame)..\(title.endFrame)\tx \(title.x)\ty \(title.y)\t\(title.text.replacingOccurrences(of: "\n", with: "/"))")
    }
    var collisions = 0
    for frame in frames {
      let layers = try overlay.layers(at: frame)
      let iconRects = plan.showsIcons(at: frame)
        ? (plan.iconSpans ?? []).filter { ($0.startFrame..<$0.endFrame).contains(frame) }
          .map { CGRect(x: $0.box[0], y: $0.box[1], width: $0.box[2], height: $0.box[3]) }
        : []
      let icons = iconRects.count
      let captionRects = layers.map(\.rect)
      let hits = captionRects.flatMap { caption in
        iconRects.filter { $0.intersects(caption) && !$0.intersection(caption).isNull }
          .map { (caption, $0) }
      }
      collisions += hits.count
      for (caption, icon) in hits {
        print(
          "overlap\tframe \(frame)\timpossible=\(hits.isEmpty)"
            + "\tcaption \(rect(caption))\ticon \(rect(icon))\t"
            + "\(rect(caption.intersection(icon)))")
      }
      if !hits.isEmpty, let first = layers.first {
        print("captionText\tframe \(frame)\t\(first.bitmap.width)x\(first.bitmap.height)")
      }
      try render(options, frame: frame, overlay: &overlay)
      print("frame\t\(frame)\tlayers \(layers.count)\ticons \(icons)\toverlaps \(hits.count)")
    }
    print("collisions\t\(collisions)")
    if collisions > 0 { exit(3) }
  }

  static func fmt(_ value: Double) -> String { String(format: "%.1f", value) }

  static func iconLayerCount(plan: CaptionPlan, frame: Int) -> Int {
    guard plan.showsIcons(at: frame) else { return 0 }
    return (plan.iconSpans ?? []).filter { ($0.startFrame..<$0.endFrame).contains(frame) }.count
  }

  static func rect(_ value: CGRect) -> String {
    String(
      format: "%.0f,%.0f %.0fx%.0f", value.origin.x, value.origin.y, value.width, value.height)
  }

  static func render(_ options: Options, frame: Int, overlay: inout CaptionOverlay) throws {
    let image = try frameImage(options.movie, frame: frame, plan: options.planSize)
    guard
      let context = CGContext(
        data: nil, width: image.width, height: image.height, bitsPerComponent: 8, bytesPerRow: 0,
        space: MotionCaptionBitmap.videoColorSpace ?? CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
    else { throw HarnessError.rendering("no context for \(image.width)x\(image.height)") }
    context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
    try overlay.draw(frame: frame, in: context)
    guard let composed = context.makeImage() else {
      throw HarnessError.rendering("frame \(frame) drew nothing")
    }
    let target = options.out.appendingPathComponent("frame-\(frame).png")
    guard
      let destination = CGImageDestinationCreateWithURL(
        target as CFURL, UTType.png.identifier as CFString, 1, nil)
    else { throw HarnessError.rendering("cannot write \(target.path)") }
    CGImageDestinationAddImage(destination, composed, nil)
    guard CGImageDestinationFinalize(destination) else {
      throw HarnessError.rendering("cannot finish \(target.path)")
    }
  }

  /// The movie's own frame at the plan's canvas size (the plan describes the delivery's pixels).
  static func frameImage(_ movie: URL, frame: Int, plan: CGSize) throws -> CGImage {
    let generator = AVAssetImageGenerator(asset: AVURLAsset(url: movie))
    generator.appliesPreferredTrackTransform = true
    generator.requestedTimeToleranceBefore = .zero
    generator.requestedTimeToleranceAfter = .zero
    generator.maximumSize = plan
    let time = CMTime(value: CMTimeValue(frame), timescale: 30)
    return try generator.copyCGImage(at: time, actualTime: nil)
  }
}

enum HarnessError: Error, CustomStringConvertible {
  case rendering(String)
  var description: String {
    switch self {
    case .rendering(let message): message
    }
  }
}

struct Options {
  let movie: URL
  let plan: URL
  let out: URL
  let layout: URL?
  var faces: CaptionFaces?
  let placementsOnly: Bool
  let requestedFrames: [Int]
  let requestedTimes: [Double]

  init(_ arguments: [String]) throws {
    var positional: [URL] = []
    var frames: [Int] = []
    var times: [Double] = []
    var layout: URL?
    var out: URL?
    var placementsOnly = false
    var rest = ArraySlice(arguments)
    func value() throws -> String {
      guard let next = rest.popFirst() else { throw HarnessError.rendering(Harness.usage) }
      return next
    }
    while let argument = rest.popFirst() {
      switch argument {
      case "--frame": frames.append(try Int(value()) ?? 0)
      case "--time": times.append(try Double(value()) ?? 0)
      case "--layout": layout = URL(fileURLWithPath: try value())
      case "--out": out = URL(fileURLWithPath: try value())
      case "--placements": placementsOnly = true
      default: positional.append(URL(fileURLWithPath: argument))
      }
    }
    guard positional.count == 2 else { throw HarnessError.rendering(Harness.usage) }
    movie = positional[0]
    plan = positional[1]
    let stem = plan.path.replacingOccurrences(of: ".captions.json", with: "")
    self.layout = layout ?? Self.existing(URL(fileURLWithPath: "\(stem).caption-layout.json"))
    faces = try Self.existing(URL(fileURLWithPath: "\(stem).faces.json")).map {
      try CaptionFaces.decode(try Data(contentsOf: $0))
    }
    self.out = out ?? URL(fileURLWithPath: "\(stem).harness")
    self.placementsOnly = placementsOnly
    requestedFrames = frames
    requestedTimes = times
  }

  static func existing(_ url: URL) -> URL? {
    FileManager.default.fileExists(atPath: url.path) ? url : nil
  }

  /// The movie's canvas, from the plan beside it (the plan is written at the delivery's size).
  var planSize: CGSize {
    let decoded = try? CaptionPlan.decode(try Data(contentsOf: plan))
    return CGSize(
      width: decoded?.width ?? 1080, height: decoded?.height ?? 1920)
  }

  func frames(of movie: URL) throws -> [Int] {
    if !requestedFrames.isEmpty { return requestedFrames.sorted() }
    if !requestedTimes.isEmpty { return requestedTimes.map { Int(($0 * 30).rounded()) } }
    let asset = AVURLAsset(url: movie)
    let seconds = CMTimeGetSeconds(asset.duration)
    return [0, Int(seconds * 0.25 * 30), Int(seconds * 0.5 * 30), Int(seconds * 0.75 * 30)]
  }
}

let harnessArguments = Array(CommandLine.arguments.dropFirst())
do {
  try Harness.run(harnessArguments)
} catch {
  FileHandle.standardError.write(Data("caption-harness: \(error)\n".utf8))
  exit(2)
}
