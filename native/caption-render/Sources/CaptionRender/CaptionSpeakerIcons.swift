import CoreGraphics
import CoreText
import Foundation
import ImageIO

/// The speakers' round icons of a version-2 plan (`docs/caption-plan.md` "Speaker icons"):
/// each in a white ring, no name, centred on its lane at the bottom edge, for the whole movie.
public enum CaptionSpeakerIcons {
  /// One icon's square in canvas pixels (origin top left) and its ring width.
  public struct Placement: Decodable, Equatable, Sendable {
    public let id: String
    public let x: Int
    public let y: Int
    public let size: Int
    public let ring: Int
    /// Set for an `iconBox`: the file is drawn as it is in `size` x `height`, no disc or ring.
    public let height: Int?

    public init(id: String, x: Int, y: Int, size: Int, ring: Int, height: Int? = nil) {
      self.id = id
      self.x = x
      self.y = y
      self.size = size
      self.ring = ring
      self.height = height
    }
  }

  static let ringColour = "#FFFFFF"
  /// The title logo's placement id and key among the icon files (no speaker id has a `#`).
  public static let logoKey = "#logo"
  /// Canvas pixels between an icon and its live name, at an icon 160 px wide.
  static let labelGap = 6.0 / 160

  /// Where the plan's speakers with an icon draw it, in lane order.
  public static func placements(_ plan: CaptionPlan) -> [Placement] {
    let width = Double(plan.width)
    let height = Double(plan.height)
    let size = Int((0.08 * height + 0.5).rounded(.down))
    let ring = max(2, Int((Double(size) * 4 / 150 + 0.5).rounded(.down)))
    let gap = Int((0.02 * height + 0.5).rounded(.down))
    let logo = plan.logo.map { logo in
      Placement(
        id: logoKey, x: logo.box[0], y: logo.box[1], size: logo.box[2], ring: 0,
        height: logo.box[3])
    }
    // A plan with icon spans draws its speakers' icons only there (`spanIcons`).
    let speakers = plan.iconSpans == nil ? plan.speakers ?? [] : []
    return speakers.filter { $0.icon != nil }.map { speaker in
      if let box = speaker.iconBox {
        return Placement(
          id: speaker.id, x: box[0], y: box[1], size: box[2], ring: 0, height: box[3])
      }
      let centre = width / 2 + speaker.laneX
      let left = Int((centre - Double(size) / 2 + 0.5).rounded(.down))
      return Placement(
        id: speaker.id, x: min(max(left, 0), plan.width - size), y: plan.height - gap - size,
        size: size, ring: ring)
    } + (logo.map { [$0] } ?? [])
  }

  /// The icons of the speakers in `showing` (all when nil) as one full-canvas straight-alpha
  /// bitmap, or nil when none has an icon. `icons` are the files the plan names, by speaker id,
  /// refused unless their SHA-256 matches.
  public static func bitmap(_ plan: CaptionPlan, icons: [String: Data], showing: Set<String>? = nil)
    throws -> MotionCaptionBitmap?
  {
    // The logo shows whichever speakers do, once its file was read (a caller reports a miss).
    let shown = placements(plan).filter {
      $0.id == logoKey ? icons[logoKey] != nil : showing?.contains($0.id) ?? true
    }
    guard !shown.isEmpty || plan.banner != nil else { return nil }
    let speakers = Dictionary(uniqueKeysWithValues: (plan.speakers ?? []).map { ($0.id, $0) })
    let (context, space) = try CaptionNameplateRenderer.canvas(
      width: plan.width, height: plan.height)
    // The text logo shows whichever speakers do, drawn like a caption.
    var names = try plan.banner.map { [try bannerBitmap($0, plan: plan)] } ?? []
    for placement in shown {
      if placement.id == logoKey, let logo = plan.logo, let image = icons[logoKey] {
        try CaptionNameplateRenderer.requireDigest(image, logo.imageSha256, logo.image)
        try drawBoxed(
          image, named: logo.image,
          in: CGRect(x: logo.box[0], y: logo.box[1], width: logo.box[2], height: logo.box[3]),
          space: space, context: context)
        continue
      }
      guard let speaker = speakers[placement.id], let name = speaker.icon,
        let digest = speaker.iconSha256, let icon = icons[placement.id]
      else { throw CaptionRenderError.invalid("No icon file for speaker \(placement.id)") }
      try CaptionNameplateRenderer.requireDigest(icon, digest, name)
      if let height = placement.height {
        // With live names the file is the round icon alone, in the box's top square.
        let square = plan.label == nil ? height : placement.size
        try drawBoxed(
          icon, named: name,
          in: CGRect(x: placement.x, y: placement.y, width: placement.size, height: square),
          space: space, context: context)
        if let label = plan.label {
          names.append(try nameBitmap(speaker, placement: placement, label: label, plan: plan))
        }
        continue
      }
      try CaptionNameplateRenderer.drawIcon(
        icon, named: name,
        disc: CGRect(x: placement.x, y: placement.y, width: placement.size, height: placement.size),
        ring: CGFloat(placement.ring), ringColour: ringColour, space: space, in: context)
    }
    guard let image = context.makeImage() else {
      throw CaptionRenderError.unavailable("Cannot read the speaker icon canvas")
    }
    let layer = try CaptionNameplateRenderer.straight(
      image, width: plan.width, height: plan.height)
    guard !names.isEmpty else { return layer }
    return MotionCaptionBitmap(
      originX: 0, originY: 0, width: plan.width, height: plan.height,
      rgba: CaptionFrame.composite([layer] + names, width: plan.width, height: plan.height))
  }

  /// The icons of the speakers in `showing` (all when nil) that have a caption on screen, each
  /// drawn once per speaker and box as `bitmap` draws an `iconBox` icon (with its live name),
  /// cropped to it. Each span is one placed title's own frames, so an icon shows exactly while
  /// its speaker says something: a span left by an earlier cut, or one speaker's span covering
  /// the frames another speaks on, cannot leak an icon (user, 2026-12-01).
  public static func spanIcons(
    _ plan: CaptionPlan, icons: [String: Data], showing: Set<String>? = nil
  )
    throws -> [CaptionSpanIcon]
  {
    var found: [CaptionSpanIcon] = []
    // A speaker this plan no longer draws is skipped: that keeps the other speakers' icons,
    // where failing would drop every icon in the movie (user, 2026-12-01).
    let drawable = Set((plan.speakers ?? []).filter { $0.icon != nil }.map(\.id))
    let boxes = Dictionary(
      uniqueKeysWithValues: (plan.speakers ?? []).compactMap { speaker in
        speaker.iconBox.map { (speaker.id, $0) }
      })
    // Each speaker's spans indexed once and one icon rendered per speaker: scanning every span
    // and re-rendering the canvas for every caption row stalled the main thread for seconds
    // (user, 2026-12-01).
    var spansBySpeaker: [String: [CaptionIconSpan]] = [:]
    for span in plan.iconSpans ?? [] { spansBySpeaker[span.speaker, default: []].append(span) }
    let ordered = spansBySpeaker.mapValues { $0.sorted { $0.startFrame < $1.startFrame } }
    var rendered: [String: (delta: (Int, Int), layer: CaptionLayer)] = [:]
    for title in plan.titles {
      guard let speaker = title.speaker, drawable.contains(speaker),
        showing?.contains(speaker) ?? true
      else { continue }
      // The icon's box is the stored span's over this caption when the plan has one (a plan cut
      // with spans but no per-speaker box), else the speaker's own; `beside` moves it onto this
      // caption's row (user, 2026-12-01).
      let stored = ordered[speaker].flatMap { spans -> CaptionIconSpan? in
        var low = 0
        var high = spans.count - 1
        var candidate: CaptionIconSpan?
        while low <= high {
          let mid = (low + high) / 2
          if spans[mid].startFrame <= title.startFrame {
            candidate = spans[mid]
            low = mid + 1
          } else {
            high = mid - 1
          }
        }
        return candidate.flatMap {
          ($0.startFrame..<$0.endFrame).contains(title.startFrame) ? $0 : nil
        }
      }
      // A plan cut with spans but no per-speaker box still says how big its icons are: any span
      // of that speaker lends its box, and `beside` moves it onto this caption's row.
      guard
        let base = stored?.box ?? boxes[speaker]
          ?? spansBySpeaker[speaker]?.first?.box
      else { continue }
      let box = beside(
        CaptionIconSpan(
          speaker: speaker, box: base, startFrame: title.startFrame, endFrame: title.endFrame),
        row: title, plan: plan)
      if rendered[speaker] == nil {
        let boxed = (plan.speakers ?? []).filter { $0.id == speaker }.map {
          CaptionSpeaker(
            id: $0.id, name: $0.name, colorTop: $0.colorTop, colorBottom: $0.colorBottom,
            laneX: $0.laneX, icon: $0.icon, iconSha256: $0.iconSha256, iconBox: box,
            faceLaneX: $0.faceLaneX)
        }
        var alone = plan
        alone.speakers = boxed
        alone.iconSpans = nil
        alone.logo = nil
        alone.banner = nil
        guard
          let canvas = try bitmap(
            alone, icons: icons.filter { $0.key == speaker }, showing: [speaker]),
          let cropped = canvas.cropped()
        else { throw CaptionRenderError.invalid("No icon drawn for speaker \(speaker)") }
        rendered[speaker] = (
          (cropped.originX - box[0], cropped.originY - box[1]),
          CaptionLayer(bitmap: cropped, image: try cropped.image())
        )
      }
      if let one = rendered[speaker] {
        // The same drawn icon, moved onto this caption's row: its pixels never change.
        let placed = MotionCaptionBitmap(
          originX: box[0] + one.delta.0, originY: box[1] + one.delta.1,
          width: one.layer.bitmap.width, height: one.layer.bitmap.height,
          rgba: one.layer.bitmap.rgba)
        found.append(
          CaptionSpanIcon(
            startFrame: title.startFrame, endFrame: title.endFrame,
            layer: CaptionLayer(bitmap: placed, image: one.layer.image), speaker: speaker))
      }
    }
    return found
  }

  /// `span`'s box with both coordinates taken from its caption: its top on the row the plan
  /// places that caption on, its left the plan's one icon column, so every icon shares that x and
  /// none is placed free or meets its caption's text (user, 2026-12-01). A span no title covers
  /// keeps its box.
  static func beside(_ span: CaptionIconSpan, plan: CaptionPlan) -> [Int] {
    guard
      let row = plan.titles.first(where: {
        $0.speaker == span.speaker && $0.startFrame < span.endFrame
          && $0.endFrame > span.startFrame
      })
    else { return span.box }
    return beside(span, row: row, plan: plan)
  }

  /// `span`'s box beside `row`, the caption it belongs to (the caller already has it).
  static func beside(_ span: CaptionIconSpan, row: MotionCaptionTitle, plan: CaptionPlan) -> [Int] {
    let font = row.style?.fontSize ?? plan.style.fontSize
    let top =
      Double(plan.height) / 2 - row.y - CaptionPlacement.padding
      - CaptionPlacement.emAscent * Double(font)
    let low = CaptionPlacement.iconColumn(plan)
    let high = Double(plan.width) - Double(plan.safeRight ?? 0) - Double(span.box[2])
    let x = max(0, min(low, high))
    // A row placed off the canvas keeps its icon on the canvas, beside the row's nearest edge.
    let y = max(0, min(top, Double(plan.height - span.box[3])))
    return [Int(x.rounded()), Int(y.rounded()), span.box[2], span.box[3]]
  }

  /// Whether `box` meets the caption `title` placed at `x`: the two never share a pixel when the
  /// icon is computed beside it, so a plan that says otherwise is refused (user, 2026-12-01).
  static func meetsCaption(
    _ box: [Int], title: MotionCaptionTitle, plan: CaptionPlan
  ) -> Bool {
    let centre = Double(plan.width) / 2 + title.x
    let block = CaptionPlacement.estimatedBlockWidth(title, style: title.style ?? plan.style)
    let left = title.alignment == .left ? centre : centre - block / 2
    return Double(box[0] + box[2]) > left
  }

  /// The plan style for a speaker's live name: `label.share` of the icon's width, every length
  /// scaled with it, filled with the label's colours or else the speaker's.
  public static func labelStyle(
    _ label: CaptionEdits.Label, speaker: CaptionSpeaker, iconWidth: Int, base: MotionCaptionStyle
  ) -> MotionCaptionStyle {
    let size = max(1, label.share * Double(iconWidth))
    let factor = size / base.fontSize
    return MotionCaptionStyle(
      fontName: label.fontName ?? base.fontName, fontSize: size,
      faceGrow: base.faceGrow * factor, keyline: (label.keyline ?? base.keyline) * factor,
      whiteBorder: (label.whiteBorder ?? base.whiteBorder) * factor,
      rim: (label.rim ?? base.rim) * factor,
      shadowOpacity: label.shadowOpacity ?? base.shadowOpacity,
      shadowOffsetY: base.shadowOffsetY * factor, shadowSigma: base.shadowSigma * factor,
      gradientTop: label.colorTop ?? speaker.colorTop,
      gradientBottom: label.colorBottom ?? label.colorTop ?? speaker.colorBottom,
      topLocation: base.topLocation, bottomLocation: base.bottomLocation,
      outputGamma: base.outputGamma)
  }

  /// The edits' text logo: its block centred `x` from the canvas centre, its top at `top`.
  static func bannerBitmap(_ banner: CaptionEdits.Banner, plan: CaptionPlan) throws
    -> MotionCaptionBitmap
  {
    let font = CTFontCreateWithName(banner.style.fontName as CFString, banner.style.fontSize, nil)
    let baseline = banner.top + banner.style.rim + Double(CTFontGetAscent(font))
    let title = MotionCaptionTitle(
      text: banner.text, startFrame: 0, endFrame: 1, x: banner.x,
      y: Double(plan.height) / 2 - baseline, graphemeFrames: banner.text.map { _ in 0 },
      style: nil, alignment: nil, speaker: nil)
    return try MotionCaptionRenderer(
      title, style: banner.style, canvasWidth: plan.width, canvasHeight: plan.height
    ).bitmap(visible: Int.max)
  }

  /// A speaker's name centred under its icon's top square.
  static func nameBitmap(
    _ speaker: CaptionSpeaker, placement: Placement, label: CaptionEdits.Label, plan: CaptionPlan
  ) throws -> MotionCaptionBitmap {
    let style = labelStyle(label, speaker: speaker, iconWidth: placement.size, base: plan.style)
    let font = CTFontCreateWithName(style.fontName as CFString, style.fontSize, nil)
    let baseline =
      Double(placement.y + placement.size) + labelGap * Double(placement.size)
      + style.keyline + Double(CTFontGetAscent(font))
    let title = MotionCaptionTitle(
      text: speaker.name, startFrame: 0, endFrame: 1,
      x: Double(placement.x) + Double(placement.size) / 2 - Double(plan.width) / 2,
      y: Double(plan.height) / 2 - baseline, graphemeFrames: speaker.name.map { _ in 0 },
      style: nil, alignment: nil, speaker: nil)
    return try MotionCaptionRenderer(
      title, style: style, canvasWidth: plan.width, canvasHeight: plan.height
    ).bitmap(visible: Int.max)
  }
}

extension CaptionSpeakerIcons {
  /// An `iconBox` icon: the file as it is, scaled into `box` (its own ring and name included).
  static func drawBoxed(
    _ icon: Data, named name: String, in box: CGRect, space: CGColorSpace, context: CGContext
  ) throws {
    guard let source = CGImageSourceCreateWithData(icon as CFData, nil),
      let picture = CGImageSourceCreateImageAtIndex(source, 0, nil)
    else { throw CaptionRenderError.invalid("\(name) is not a readable image") }
    context.saveGState()
    defer { context.restoreGState() }
    // Undo the canvas flip for the image, which CoreGraphics draws bottom-up.
    context.translateBy(x: 0, y: box.maxY + box.minY)
    context.scaleBy(x: 1, y: -1)
    context.draw(picture.copy(colorSpace: space) ?? picture, in: box)
  }
}

/// The nameplate and speaker icons as one bitmap under the captions (nil when there is none).
public enum CaptionUnderlay {
  public static func bitmap(
    nameplate: MotionCaptionBitmap?, icons: MotionCaptionBitmap?, width: Int, height: Int,
    extra: [MotionCaptionBitmap] = []
  ) -> MotionCaptionBitmap? {
    let layers = [nameplate, icons].compactMap { $0 } + extra
    guard layers.count > 1 else { return layers.first }
    return MotionCaptionBitmap(
      originX: 0, originY: 0, width: width, height: height,
      rgba: CaptionFrame.composite(layers, width: width, height: height))
  }
}

extension CaptionUnderlay {
  /// The plan's side margins and top and bottom guides as translucent bands with a line along
  /// their inner edge, for a viewer showing where the text may go (never burned). The top and
  /// bottom bands run between the side ones, so no corner is drawn twice.
  public static func safeBands(_ plan: CaptionPlan) -> [MotionCaptionBitmap] {
    let left = plan.safeLeft ?? 0
    let right = plan.safeRight ?? 0
    let top = min(plan.safeTop ?? 0, plan.height)
    let bottom = min(plan.safeBottom ?? 0, plan.height - top)
    let fill: [UInt8] = [255, 80, 80, 64]
    let line: [UInt8] = [255, 80, 80, 220]
    func band(_ x: Int, _ y: Int, _ width: Int, _ height: Int, edgeX: Int?, edgeY: Int?)
      -> MotionCaptionBitmap?
    {
      guard width > 0, height > 0 else { return nil }
      let plain = (0..<width).flatMap { abs($0 - (edgeX ?? -9)) < 2 ? line : fill }
      let edge = Array([[UInt8]](repeating: line, count: width).joined())
      let rows = (0..<height).map { abs($0 - (edgeY ?? -9)) < 2 ? edge : plain }
      return MotionCaptionBitmap(
        originX: x, originY: y, width: width, height: height, rgba: Array(rows.joined()))
    }
    let middle = plan.width - left - right
    return [
      band(0, 0, left, plan.height, edgeX: left - 1, edgeY: nil),
      band(plan.width - right, 0, right, plan.height, edgeX: 0, edgeY: nil),
      band(left, 0, middle, top, edgeX: nil, edgeY: top - 1),
      band(left, plan.height - bottom, middle, bottom, edgeX: nil, edgeY: 0),
    ].compactMap { $0 }
  }
}

/// One icon span ready to draw: its frames, its cropped icon (and live name) and the speaker
/// whose caption puts it on screen.
public struct CaptionSpanIcon: Sendable {
  public let startFrame: Int
  public let endFrame: Int
  public let layer: CaptionLayer
  public let speaker: String?

  public init(startFrame: Int, endFrame: Int, layer: CaptionLayer, speaker: String? = nil) {
    self.startFrame = startFrame
    self.endFrame = endFrame
    self.layer = layer
    self.speaker = speaker
  }

  public func shows(at frame: Int) -> Bool { (startFrame..<endFrame).contains(frame) }
}

extension MotionCaptionBitmap {
  /// This bitmap cut to the rectangle holding its visible pixels; nil when none is.
  func cropped() -> MotionCaptionBitmap? {
    var top = height
    var bottom = -1
    var left = width
    var right = -1
    for y in 0..<height {
      for x in 0..<width where rgba[(y * width + x) * 4 + 3] != 0 {
        top = min(top, y)
        bottom = max(bottom, y)
        left = min(left, x)
        right = max(right, x)
      }
    }
    guard bottom >= 0 else { return nil }
    var rows: [UInt8] = []
    for y in top...bottom {
      let start = (y * width + left) * 4
      let end = (y * width + right + 1) * 4
      rows.append(contentsOf: rgba[start..<end])
    }
    return MotionCaptionBitmap(
      originX: originX + left, originY: originY + top, width: right - left + 1,
      height: bottom - top + 1, rgba: rows)
  }
}
