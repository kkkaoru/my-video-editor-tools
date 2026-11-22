import Foundation

/// A delivery's caption plan (`<movie stem>.captions.json`, written by `replay.caption_plan`):
/// the style-20 titles to draw live over the delivery movie, every frame on the delivery's
/// clock. Version 1 has one speaker; version 2 adds a `speakers` table (`docs/caption-plan.md`
/// "Multiple speakers").
public struct CaptionPlan: Codable, Equatable, Sendable {
  public static let versions = 1...2
  public static let clock = "delivery"
  /// How titles without a speaker are named where speakers are chosen (`--speaker`).
  public static let unassigned = "unassigned"
  static let maximumSide = 8192

  public let version: Int
  public let clock: String
  /// The delivery movie's file name, beside the plan.
  public let movie: String
  /// Whether the delivery already has these captions burned in.
  public let burned: Bool
  public let width: Int
  public let height: Int
  public let rate: Int
  public let frames: Int
  public let style: MotionCaptionStyle
  /// In display order. Version 1: none overlaps the next; version 2: none overlaps another
  /// title of its own speaker (unassigned titles may overlap and are stacked).
  public let titles: [MotionCaptionTitle]
  public let nameplate: CaptionNameplate?
  /// Version 2 only: the speakers in lane order, left to right.
  public var speakers: [CaptionSpeaker]?
  /// The margins captions keep clear of, in canvas pixels (`replay.caption_safe_zone`). The side
  /// pair and the top/bottom pair each come together or not at all; a plan without them keeps
  /// only each title's anchor inside the canvas.
  public let safeLeft: Int?
  public let safeRight: Int?
  public var safeTop: Int? = nil
  public var safeBottom: Int? = nil
  /// The caption logic that wrote the plan (`replay.caption_revision`); absent on older plans.
  public let captionRevision: Int?
  /// Never in a plan file: the title logo, the speakers' live names and the text logo of the
  /// caption edits applied to it (`CaptionEdits`), drawn with the speaker icons.
  public var logo: CaptionEdits.Logo? = nil
  public var label: CaptionEdits.Label? = nil
  public var banner: CaptionEdits.Banner? = nil
  /// Version 2 only: `[startFrame, endFrame]` spans, in order, where the speakers' icons are not
  /// drawn (a clip's footage from another movie); the nameplate and the title logo still are.
  public var iconsHidden: [[Int]]? = nil
  /// Version 2 only: the speakers' icons drawn only in these boxes over these frames, instead of
  /// for the whole movie (captions in slots that move, `replay.face_columns_clip`).
  public var iconSpans: [CaptionIconSpan]? = nil

  enum CodingKeys: String, CodingKey {
    case version, clock, movie, burned, width, height, rate, frames, style, titles, nameplate,
      speakers, safeLeft, safeRight, safeTop, safeBottom, captionRevision, iconsHidden, iconSpans
  }

  /// Whether the speakers' icons are drawn on `frame`.
  public func showsIcons(at frame: Int) -> Bool {
    !(iconsHidden ?? []).contains { $0[0] <= frame && frame < $0[1] }
  }

  /// This plan with its titles replaced (a resolved placement), validated like the plan.
  public func replacing(titles: [MotionCaptionTitle]) throws -> CaptionPlan {
    let plan = CaptionPlan(
      version: version, clock: clock, movie: movie, burned: burned, width: width,
      height: height, rate: rate, frames: frames, style: style, titles: titles,
      nameplate: nameplate, speakers: speakers, safeLeft: safeLeft, safeRight: safeRight,
      safeTop: safeTop, safeBottom: safeBottom,
      captionRevision: captionRevision, logo: logo, label: label, banner: banner,
      iconsHidden: iconsHidden, iconSpans: iconSpans)
    try plan.validate()
    return plan
  }

  /// Scales a resolved plan to a target canvas size so captions render natively at output
  /// resolution without post-burn bitmap downscaling.
  public func scaled(toWidth targetWidth: Int, height targetHeight: Int) throws -> CaptionPlan {
    guard targetWidth != width || targetHeight != height else { return self }
    let factor = Double(targetWidth) / Double(width)
    let scaledTitles = titles.map { $0.scaled(by: factor) }
    let scaledSpans = iconSpans?.map { span in
      CaptionIconSpan(
        speaker: span.speaker,
        box: span.box.map { Int((Double($0) * factor).rounded()) },
        startFrame: span.startFrame, endFrame: span.endFrame)
    }
    let scaledSpeakers = speakers?.map { speaker in
      CaptionSpeaker(
        id: speaker.id, name: speaker.name, colorTop: speaker.colorTop,
        colorBottom: speaker.colorBottom, laneX: speaker.laneX * factor,
        icon: speaker.icon, iconSha256: speaker.iconSha256,
        iconBox: speaker.iconBox?.map { Int((Double($0) * factor).rounded()) },
        faceLaneX: speaker.faceLaneX.map { $0 * factor })
    }
    let scaledPlan = CaptionPlan(
      version: version, clock: clock, movie: movie, burned: burned,
      width: targetWidth, height: targetHeight, rate: rate, frames: frames,
      style: style.scaled(by: factor), titles: scaledTitles, nameplate: nameplate,
      speakers: scaledSpeakers,
      safeLeft: safeLeft.map { Int((Double($0) * factor).rounded()) },
      safeRight: safeRight.map { Int((Double($0) * factor).rounded()) },
      safeTop: safeTop.map { Int((Double($0) * factor).rounded()) },
      safeBottom: safeBottom.map { Int((Double($0) * factor).rounded()) },
      captionRevision: captionRevision, logo: logo, label: label, banner: banner,
      iconsHidden: iconsHidden, iconSpans: scaledSpans)
    try scaledPlan.validate()
    return scaledPlan
  }

  /// This plan with `titles` moved from its own (a layout placed them), its icon spans moved
  /// with their speakers' titles (`CaptionIconSpan.following`).
  public func moving(titles moved: [MotionCaptionTitle]) throws -> CaptionPlan {
    var plan = try replacing(titles: moved)
    plan.iconSpans = iconSpans.map { CaptionIconSpan.following($0, from: titles, to: moved) }
    try plan.validate()
    return plan
  }

  /// This plan with only the titles of `only` (every speaker when nil) that are not in
  /// `hiding`; `CaptionPlan.unassigned` names the titles without a speaker. Resolve positions
  /// before choosing speakers, so that shown titles keep their places.
  public func showing(only: Set<String>? = nil, hiding: Set<String> = []) throws -> CaptionPlan {
    let known = Set((speakers ?? []).map(\.id)).union([Self.unassigned])
    guard only.map({ $0.isSubset(of: known) }) ?? true, hiding.isSubset(of: known) else {
      throw CaptionRenderError.invalid(
        "Unknown speaker: the plan has \(known.sorted().joined(separator: ", "))")
    }
    return try replacing(
      titles: titles.filter {
        let name = $0.speaker ?? Self.unassigned
        return (only?.contains(name) ?? true) && !hiding.contains(name)
      })
  }

  /// Each speaker's own colours (version 2), single fills of `colorTop` when `gradient` is off.
  public func speakerFills(gradient: Bool = true) -> [String: CaptionFill] {
    Dictionary(
      uniqueKeysWithValues: (speakers ?? []).map {
        ($0.id, CaptionFill(top: $0.colorTop, bottom: $0.colorBottom, gradient: gradient))
      })
  }

  static let keys: Set<String> = [
    "version", "clock", "movie", "burned", "width", "height", "rate", "frames", "style",
    "titles", "nameplate",
  ]
  static let safeKeys: Set<String> = ["safeLeft", "safeRight", "safeTop", "safeBottom"]
  static let styleKeys: Set<String> = [
    "fontName", "fontSize", "faceGrow", "keyline", "whiteBorder", "rim", "shadowOpacity",
    "shadowOffsetY", "shadowSigma", "gradientTop", "gradientBottom", "topLocation",
    "bottomLocation", "outputGamma",
  ]
  static let titleKeys: Set<String> = [
    "text", "startFrame", "endFrame", "x", "y", "graphemeFrames",
  ]
  static let titleOptions: Set<String> = ["style", "alignment", "speaker"]
  static let speakerKeys: Set<String> = ["id", "name", "colorTop", "colorBottom", "laneX"]
  static let speakerOptions: Set<String> = ["icon", "iconSha256", "iconBox", "faceLaneX"]
  static let nameplateKeys: Set<String> = [
    "burned", "icon", "iconSha256", "iconX", "iconY", "iconSize", "ringWidth", "ringColour",
    "name", "nameFont", "nameFontSha256", "nameFontVariation", "nameSize", "nameColour",
    "nameStrokeWidth", "nameStrokeColour", "nameX", "nameY", "nameAnchor",
  ]

  /// The plan in `data`, validated; unknown keys are refused, as `replay.caption_plan` does.
  public static func decode(_ data: Data) throws -> CaptionPlan {
    let shape = try JSONShape.of(data)
    let speakers = shape.has("speakers")
    let required = speakers ? keys.union(["speakers"]) : keys
    try shape.requireKeys(
      required,
      allowed: required.union(safeKeys).union(["captionRevision", "iconsHidden", "iconSpans"]),
      in: "A caption plan")
    for speaker in shape["speakers"].items {
      try speaker.requireKeys(
        speakerKeys, allowed: speakerKeys.union(speakerOptions), in: "A caption speaker")
    }
    try shape["style"].requireKeys(styleKeys, in: "A caption style")
    for title in shape["titles"].items {
      try title.requireKeys(
        titleKeys, allowed: titleKeys.union(titleOptions), in: "A caption title")
      try title["style"].requireKeys(styleKeys, in: "A caption style")
    }
    try shape["nameplate"].requireKeys(nameplateKeys, in: "A caption nameplate")
    let plan: CaptionPlan
    do {
      plan = try JSONDecoder().decode(CaptionPlan.self, from: data)
    } catch {
      throw CaptionRenderError.invalid("Unreadable caption plan: \(error)")
    }
    guard speakers == (plan.version == 2) else {
      throw CaptionRenderError.invalid("Only a version-2 caption plan has speakers")
    }
    try plan.validate()
    return plan
  }

  /// Throws `CaptionRenderError.invalid` unless this is a delivery-clock plan whose style,
  /// titles and (version 2) speakers are valid and whose titles keep their order within the
  /// movie: version 1 titles never overlap; version 2 titles start in order and never overlap
  /// another title of their own speaker (unassigned titles may).
  public func validate() throws {
    guard Self.versions.contains(version), clock == Self.clock, !movie.isEmpty,
      URL(fileURLWithPath: movie).lastPathComponent == movie,
      (1...Self.maximumSide).contains(width), (1...Self.maximumSide).contains(height), rate > 0,
      frames > 0, (version == 2) == (speakers != nil),
      (safeLeft == nil) == (safeRight == nil),
      (safeTop == nil) == (safeBottom == nil),
      (captionRevision ?? 0) >= 0, (safeLeft ?? 0) >= 0, (safeRight ?? 0) >= 0,
      (safeLeft ?? 0) + (safeRight ?? 0) < width,
      (safeTop ?? 0) >= 0, (safeBottom ?? 0) >= 0,
      (safeTop ?? 0) + (safeBottom ?? 0) < height
    else { throw CaptionRenderError.invalid("Invalid caption plan header") }
    try style.validate()
    let ids = try validateSpeakers()
    var previous = 0
    var ends: [String: Int] = [:]
    for title in titles {
      try title.validate()
      try title.style?.validate()
      guard title.endFrame <= frames else {
        throw CaptionRenderError.invalid("Caption title \(title.text) runs past the end")
      }
      if version == 1 {
        guard title.startFrame >= previous else {
          throw CaptionRenderError.invalid("Caption title \(title.text) overlaps another")
        }
        previous = title.endFrame
        continue
      }
      guard title.startFrame >= previous, title.speaker.map(ids.contains) ?? true else {
        throw CaptionRenderError.invalid("Caption title \(title.text) is out of order or unknown")
      }
      previous = title.startFrame
      guard let speaker = title.speaker else { continue }
      guard title.startFrame >= ends[speaker, default: 0] else {
        throw CaptionRenderError.invalid("Caption title \(title.text) overlaps its speaker's")
      }
      ends[speaker] = title.endFrame
    }
    try nameplate?.validate()
    var hiddenEnd = 0
    for span in iconsHidden ?? [] {
      guard version == 2, span.count == 2, hiddenEnd <= span[0], span[0] < span[1],
        span[1] <= frames
      else { throw CaptionRenderError.invalid("iconsHidden spans are inside the movie, in order") }
      hiddenEnd = span[1]
    }
    let iconic = Set((speakers ?? []).filter { $0.icon != nil }.map(\.id))
    for span in iconSpans ?? [] {
      guard version == 2, iconic.contains(span.speaker), span.box.count == 4,
        span.box.allSatisfy({ $0 >= 0 }), span.box[2] >= 1, span.box[3] >= 1,
        0 <= span.startFrame, span.startFrame < span.endFrame, span.endFrame <= frames
      else {
        throw CaptionRenderError.invalid(
          "An icon span names a speaker with an icon, a box and frames inside the movie")
      }
    }
  }

  /// The speaker ids, refused unless there are at least two, unique and valid.
  func validateSpeakers() throws -> Set<String> {
    guard let speakers else { return [] }
    let ids = Set(speakers.map(\.id))
    guard speakers.count >= 2, ids.count == speakers.count, !ids.contains(Self.unassigned) else {
      throw CaptionRenderError.invalid("A version-2 plan has two or more distinct speakers")
    }
    for speaker in speakers { try speaker.validate() }
    return ids
  }
}

/// A speaker's icon drawn in `box` (`[x, y, width, height]`, canvas pixels, origin top left)
/// on frames `startFrame..<endFrame`.
public struct CaptionIconSpan: Codable, Equatable, Hashable, Sendable {
  public let speaker: String
  public let box: [Int]
  public let startFrame: Int
  public let endFrame: Int

  public init(speaker: String, box: [Int], startFrame: Int, endFrame: Int) {
    self.speaker = speaker
    self.box = box
    self.startFrame = startFrame
    self.endFrame = endFrame
  }

  /// `spans` moved with their speakers' titles from `before` to `after` (an edit or a layout
  /// moved the captions; user, 2026-11-14: icons stay with their captions). A span is cut at
  /// the starts of the titles it holds and each piece moves as its title did, found in `after`
  /// by speaker and start frame, else the first of that speaker's titles overlapping it; a
  /// piece whose title is gone stays. A title an edit gave another speaker, or split into parts
  /// of several, is found in `after` by the starts inside it: its piece is cut at them and each
  /// shows that title's speaker (the old speaker's icon showed beside a renamed caption, left
  /// where it was, user 2026-11-14). Boxes stay inside the canvas's top and left edges.
  public static func following(
    _ spans: [CaptionIconSpan], from before: [MotionCaptionTitle], to after: [MotionCaptionTitle]
  ) -> [CaptionIconSpan] {
    // Titles an edit made: another speaker's title that was already there is not this one's.
    let existing = Set(before.map { "\($0.speaker ?? "")#\($0.startFrame)" })
    var extra: [CaptionIconSpan] = []
    let moved = spans.flatMap { span in
      let own = before.filter {
        $0.speaker == span.speaker && (span.startFrame..<span.endFrame).contains($0.startFrame)
      }.sorted { $0.startFrame < $1.startFrame }
      guard !own.isEmpty else { return [span] }
      var pieces: [CaptionIconSpan] = []
      for (index, title) in own.enumerated() {
        let start = index == 0 ? span.startFrame : title.startFrame
        let end = index + 1 < own.count ? own[index + 1].startFrame : span.endFrame
        guard start < end else { continue }
        let same = after.first { $0.speaker == title.speaker && $0.startFrame == title.startFrame }
        let others = after.filter {
          // A part kept by the old speaker counts too: it starts later than the title did.
          $0.speaker != nil && (title.startFrame..<title.endFrame).contains($0.startFrame)
            && !existing.contains("\($0.speaker ?? "")#\($0.startFrame)")
        }
        // A title starting before the one ahead of it ends (an edit laid it over the kept title,
        // or overlapped split parts) shows its own icon beside that one, not instead of it.
        var found: [MotionCaptionTitle] = []
        for other in ((same.map { [$0] } ?? []) + others).sorted(by: {
          $0.startFrame < $1.startFrame
        }) {
          guard let ahead = found.last, other.startFrame < ahead.endFrame else {
            found.append(other)
            continue
          }
          let dx = Int((other.x - title.x).rounded())
          let dy = Int((title.y - other.y).rounded())
          extra.append(
            CaptionIconSpan(
              speaker: other.speaker ?? span.speaker,
              box: [max(0, span.box[0] + dx), max(0, span.box[1] + dy), span.box[2], span.box[3]],
              startFrame: other.startFrame, endFrame: other.endFrame))
        }
        let became: [MotionCaptionTitle?] =
          found.isEmpty
          ? [
            after.first {
              $0.speaker == title.speaker && $0.startFrame < title.endFrame
                && title.startFrame < $0.endFrame
            }
          ] : found
        for (part, moved) in became.enumerated() {
          let from = part == 0 ? start : max(start, moved?.startFrame ?? start)
          let to = part + 1 < became.count ? min(end, became[part + 1]?.startFrame ?? end) : end
          guard from < to else { continue }
          let dx = moved.map { Int(($0.x - title.x).rounded()) } ?? 0
          let dy = moved.map { Int((title.y - $0.y).rounded()) } ?? 0
          let box = [max(0, span.box[0] + dx), max(0, span.box[1] + dy), span.box[2], span.box[3]]
          let speaker = moved?.speaker ?? span.speaker
          if let last = pieces.last, last.box == box, last.speaker == speaker, last.endFrame == from
          {
            pieces[pieces.count - 1] = CaptionIconSpan(
              speaker: speaker, box: box, startFrame: last.startFrame, endFrame: to)
          } else {
            pieces.append(
              CaptionIconSpan(speaker: speaker, box: box, startFrame: from, endFrame: to))
          }
        }
      }
      return pieces
    }
    return moved + extra
  }
}

/// One speaker of a version-2 plan, in lane order.
public struct CaptionSpeaker: Codable, Equatable, Sendable {
  public let id: String
  public let name: String
  /// sRGB `#RRGGBB` gradient stops of this speaker's captions.
  public let colorTop: String
  public let colorBottom: String
  /// The lane's Motion anchor x (canvas-centre origin).
  public let laneX: Double
  /// Optional icon file beside the plan and its SHA-256, given together.
  public let icon: String?
  public let iconSha256: String?
  /// `[x, y, width, height]` canvas pixels (origin top left) where the icon file is drawn as it
  /// is, instead of the round icon at the bottom edge (rows of captions with their icons).
  public let iconBox: [Int]?
  /// Where this speaker's face is (Motion x, canvas-centre origin) when it is not over the lane:
  /// `aboveFace` assigns faces by these centres instead of `laneX` (captions in rows over
  /// faces in columns).
  public let faceLaneX: Double?

  public init(
    id: String, name: String, colorTop: String, colorBottom: String, laneX: Double,
    icon: String? = nil, iconSha256: String? = nil, iconBox: [Int]? = nil, faceLaneX: Double? = nil
  ) {
    self.id = id
    self.name = name
    self.colorTop = colorTop
    self.colorBottom = colorBottom
    self.laneX = laneX
    self.icon = icon
    self.iconSha256 = iconSha256
    self.iconBox = iconBox
    self.faceLaneX = faceLaneX
  }

  public func validate() throws {
    let iconValid: Bool =
      switch (icon, iconSha256) {
      case (nil, nil): true
      case (let icon?, let digest?):
        !icon.isEmpty && URL(fileURLWithPath: icon).lastPathComponent == icon
          && CaptionNameplate.isDigest(digest)
      default: false
      }
    let boxValid =
      iconBox.map { box in
        icon != nil && box.count == 4 && box.allSatisfy { $0 >= 0 } && box[2] >= 1 && box[3] >= 1
      } ?? true
    guard !id.isEmpty, !name.isEmpty, laneX.isFinite, faceLaneX?.isFinite ?? true, iconValid,
      boxValid,
      CaptionRGB(hex: colorTop) != nil, CaptionRGB(hex: colorBottom) != nil
    else { throw CaptionRenderError.invalid("Invalid caption speaker \(id)") }
  }
}

/// The recording speaker's nameplate, as `replay.caption_layout.badge_image` draws it: the
/// round icon in a ring and the name below it. Lengths are canvas pixels, origin top left.
public struct CaptionNameplate: Codable, Equatable, Sendable {
  public let burned: Bool
  /// File name of the icon beside the plan, and its SHA-256 (lowercase hex).
  public let icon: String
  public let iconSha256: String
  public let iconX: Int
  public let iconY: Int
  public let iconSize: Int
  public let ringWidth: Int
  public let ringColour: String
  public let name: String
  /// File name of the name's font and its SHA-256; the Viewer supplies the file.
  public let nameFont: String
  public let nameFontSha256: String
  /// The font's named instance (`Bold`).
  public let nameFontVariation: String
  /// Pillow's truetype size: pixels per em.
  public let nameSize: Int
  public let nameColour: String
  public let nameStrokeWidth: Int
  public let nameStrokeColour: String
  public let nameX: Double
  public let nameY: Double
  /// Pillow's text anchor; only `mt` (advance middle, top of the ink) is drawn.
  public let nameAnchor: String

  public func validate() throws {
    guard Self.isDigest(iconSha256), Self.isDigest(nameFontSha256),
      !icon.isEmpty, URL(fileURLWithPath: icon).lastPathComponent == icon,
      !nameFont.isEmpty, URL(fileURLWithPath: nameFont).lastPathComponent == nameFont,
      iconSize > 0, ringWidth >= 0, 2 * ringWidth < iconSize, nameSize > 0,
      nameStrokeWidth >= 0, nameX.isFinite, nameY.isFinite, !name.isEmpty, nameAnchor == "mt",
      [ringColour, nameColour, nameStrokeColour].allSatisfy({ CaptionRGB(hex: $0) != nil })
    else { throw CaptionRenderError.invalid("Invalid caption nameplate") }
  }

  static func isDigest(_ text: String) -> Bool {
    text.utf8.count == 64
      && text.utf8.allSatisfy { (0x30...0x39).contains($0) || (0x61...0x66).contains($0) }
  }
}
