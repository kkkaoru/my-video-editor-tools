import Foundation

/// A delivery's caption position (`<movie stem>.caption-layout.json`), as
/// `replay.caption_layout_file` validates it. Absent options take the documented defaults.
/// Version 2 adds `speakers`: per-speaker options over the top-level ones.
public struct CaptionLayout: Codable, Equatable, Sendable {
  public enum Mode: String, Codable, Sendable {
    case plan
    case aboveFace
    case bottom
    case top
    case center
  }

  public static let suffix = ".caption-layout.json"
  /// The layout of a movie that has none: the plan's own positions.
  public static let plan = CaptionLayout(mode: .plan)

  public let version: Int
  public let mode: Mode
  public let offsetX: Double?
  public let offsetY: Double?
  public let margin: Double?
  public let faceGap: Double?
  public let minScore: Double?
  public let maxDrift: Double?
  /// Version 2: options of a speaker's titles, key by key over the top-level ones.
  public let speakers: [String: SpeakerOptions]?

  /// A speaker's layout options; nil keeps the layout's own.
  public struct SpeakerOptions: Codable, Equatable, Sendable {
    public let mode: Mode?
    public let offsetX: Double?
    public let offsetY: Double?
    public let margin: Double?
    public let faceGap: Double?
    public let minScore: Double?
    public let maxDrift: Double?

    public init(
      mode: Mode? = nil, offsetX: Double? = nil, offsetY: Double? = nil, margin: Double? = nil,
      faceGap: Double? = nil, minScore: Double? = nil, maxDrift: Double? = nil
    ) {
      self.mode = mode
      self.offsetX = offsetX
      self.offsetY = offsetY
      self.margin = margin
      self.faceGap = faceGap
      self.minScore = minScore
      self.maxDrift = maxDrift
    }
  }

  /// Version 1 without `speakers`, version 2 with them.
  public init(
    mode: Mode, offsetX: Double? = nil, offsetY: Double? = nil, margin: Double? = nil,
    faceGap: Double? = nil, minScore: Double? = nil, maxDrift: Double? = nil,
    speakers: [String: SpeakerOptions]? = nil
  ) {
    version = speakers == nil ? 1 : 2
    self.speakers = speakers
    self.mode = mode
    self.offsetX = offsetX
    self.offsetY = offsetY
    self.margin = margin
    self.faceGap = faceGap
    self.minScore = minScore
    self.maxDrift = maxDrift
  }

  static let required: Set<String> = ["version", "mode"]
  static let options: Set<String> = [
    "offsetX", "offsetY", "margin", "faceGap", "minScore", "maxDrift",
  ]

  /// The layout in `data`, validated (unknown keys are refused, as the Python reader does).
  public static func decode(_ data: Data) throws -> CaptionLayout {
    let shape = try JSONShape.of(data)
    try shape.requireKeys(
      required, allowed: required.union(options).union(["speakers"]), in: "A caption layout")
    if case .object(let speakers) = shape["speakers"] {
      for entry in speakers.values {
        try entry.requireKeys([], allowed: options.union(["mode"]), in: "A speaker's layout")
      }
    }
    let layout: CaptionLayout
    do {
      layout = try JSONDecoder().decode(CaptionLayout.self, from: data)
    } catch {
      throw CaptionRenderError.invalid("Unreadable caption layout: \(error)")
    }
    try layout.validate()
    return layout
  }

  /// This layout with the given options replaced (nil keeps each one).
  public func overriding(mode: Mode? = nil, offsetX: Double? = nil, offsetY: Double? = nil)
    -> CaptionLayout
  {
    CaptionLayout(
      mode: mode ?? self.mode, offsetX: offsetX ?? self.offsetX, offsetY: offsetY ?? self.offsetY,
      margin: margin, faceGap: faceGap, minScore: minScore, maxDrift: maxDrift,
      speakers: speakers)
  }

  public func validate() throws {
    let entries = (speakers ?? [:]).values.map {
      ($0.offsetX, $0.offsetY, $0.margin, $0.faceGap, $0.minScore, $0.maxDrift)
    }
    let sets = [(offsetX, offsetY, margin, faceGap, minScore, maxDrift)] + entries
    let valid = sets.allSatisfy { set in
      let values = [set.0, set.1, set.2, set.3, set.4, set.5].compactMap { $0 }
      return values.allSatisfy(\.isFinite)
        && [set.2, set.3, set.5].compactMap({ $0 }).allSatisfy({ $0 >= 0 })
        && (0...1).contains(set.4 ?? 0.5)
    }
    guard (1...2).contains(version), version == 2 || speakers == nil, valid else {
      throw CaptionRenderError.invalid("Invalid caption layout")
    }
  }
}

/// A delivery's face track (`<movie stem>.faces.json`, `replay.caption_faces`). Version 1: the
/// highest-scoring face of each observed delivery frame and how many faces it showed;
/// version 2: every face of the frame (`boxes`).
public struct CaptionFaces: Codable, Equatable, Sendable {
  public struct Box: Codable, Equatable, Sendable {
    public let x: Double
    public let y: Double
    public let w: Double
    public let h: Double
    public let score: Double
  }

  public struct Sample: Codable, Equatable, Sendable {
    public let frame: Int
    /// Version 1.
    public let faceCount: Int?
    /// Version 1; nil: observed, no face.
    public let box: Box?
    /// Version 2: every face at or above the YOLO floor (empty: observed, no face).
    public let boxes: [Box]?
  }

  public static let suffix = ".faces.json"

  public let version: Int
  public let clock: String
  public let rate: Int
  public let width: Int
  public let height: Int
  /// Strictly increasing delivery frames.
  public let samples: [Sample]

  /// The face track in `data`, validated (exact key sets, as `replay.caption_faces`).
  public static func decode(_ data: Data) throws -> CaptionFaces {
    let shape = try JSONShape.of(data)
    try shape.requireKeys(
      ["version", "clock", "rate", "width", "height", "source", "samples"], in: "A face track")
    try shape["source"].requireKeys(
      ["model", "modelSha256", "file", "sha256"], in: "A face track source")
    let version2 = shape["samples"].items.contains { $0.has("boxes") }
    for sample in shape["samples"].items {
      try sample.requireKeys(
        version2 ? ["frame", "boxes"] : ["frame", "faceCount", "box"], in: "A face sample")
      for box in [sample["box"]] + sample["boxes"].items {
        try box.requireKeys(["x", "y", "w", "h", "score"], in: "A face box")
      }
    }
    let faces: CaptionFaces
    do {
      faces = try JSONDecoder().decode(CaptionFaces.self, from: data)
    } catch {
      throw CaptionRenderError.invalid("Unreadable face track: \(error)")
    }
    try faces.validate()
    return faces
  }

  public func validate() throws {
    let shaped = samples.allSatisfy { sample in
      guard version == 1 else { return sample.boxes != nil && sample.faceCount == nil }
      guard let count = sample.faceCount, sample.boxes == nil else { return false }
      return count >= 0 && (sample.box == nil) == (count == 0)
    }
    let boxes = samples.flatMap { ($0.boxes ?? []) + [$0.box].compactMap { $0 } }
    guard (1...2).contains(version), clock == CaptionPlan.clock, rate > 0, width > 0, height > 0,
      zip(samples, samples.dropFirst()).allSatisfy({ $0.frame < $1.frame }), shaped,
      boxes.allSatisfy({
        [$0.x, $0.y, $0.w, $0.h, $0.score].allSatisfy(\.isFinite) && $0.w > 0 && $0.h > 0
      })
    else { throw CaptionRenderError.invalid("Invalid face track") }
  }
}

/// Resolves a plan's caption positions under a layout and face track, by the rule in
/// `docs/caption-plan.md` ("Caption position") that `replay.caption_layout_file.resolve`, the
/// web viewer and the Mac viewer share. It is arithmetic on the calibrated style-20 box (no
/// glyphs are measured), so a whole plan resolves in microseconds per title.
public enum CaptionPlacement {
  /// Where a title's vertical position came from.
  public enum Basis: String, Codable, Sendable {
    case plan
    case mode
    case face
    case held
  }

  public struct Placement: Equatable, Sendable {
    public let x: Double
    public var y: Double
    public let basis: Basis
    /// The font size this title has to be drawn at, when the room above its face needed a
    /// smaller one; nil keeps the plan's (or the title's own) size.
    public var fontSize: Double?

    public init(x: Double, y: Double, basis: Basis, fontSize: Double? = nil) {
      self.x = x
      self.y = y
      self.basis = basis
      self.fontSize = fontSize
    }
  }

  static let padding = 24.0
  /// What `MotionCaptionRenderer` draws past the rim on each side.
  static let rimAntialias = 2.0
  static let emAscent = 1.16
  static let emAdvance = 1.448
  /// One line's native measurement at the style-20 calibration: 150 px at 82.9558 pt.
  static let emLineHeight = 150 / 82.95580110497238
  static let defaultMargin = 120.0
  static let defaultFaceGap = 60.0
  static let defaultMinScore = 0.5
  static let defaultMaxDrift = 150.0
  /// The room a caption keeps beside its speaker's icon.
  static let iconGap = 12.0

  /// The plan with every title moved to its resolved position. `faces` is needed only by
  /// `aboveFace`.
  public static func resolve(plan: CaptionPlan, layout: CaptionLayout, faces: CaptionFaces?)
    throws -> CaptionPlan
  {
    // Lines the plan wrapped by character can split a word; the room beside each icon re-breaks
    // them between words before anything is placed (user, 2026-12-01).
    let broken = try plan.moving(titles: reworded(plan.titles, plan: plan))
    let resolved = try placements(plan: broken, layout: layout, faces: faces)
    return try broken.moving(
      titles: zip(broken.titles, resolved).map { title, place in
        let moved = title.moved(x: place.x, y: place.y)
        guard let size = place.fontSize else { return moved }
        let base = title.style ?? plan.style
        return moved.styled(base.scaled(by: size / base.fontSize))
      })
  }

  /// `titles` with each one's lines re-broken at word boundaries to the room it has beside its
  /// icon, inside the side margins: a line break falls between words, and only a word wider than
  /// a whole line is broken by characters. Every other character keeps its own onset frame, and
  /// a break takes the frame of the character it puts first (user, 2026-12-01).
  static func reworded(_ titles: [MotionCaptionTitle], plan: CaptionPlan) -> [MotionCaptionTitle] {
    let icons = iconSpanIndex(plan)
    return titles.map { title in
      guard let icon = iconBox(of: title, plan: plan, index: icons) else { return title }
      let style = title.style ?? plan.style
      let room =
        Double(plan.width) - Double(plan.safeRight ?? 0)
        - (iconColumn(plan) + Double(icon[2]) + iconGap)
      // The same width model the plan wrapped with, so a re-break only moves the breaks.
      let fits = { (line: [Character]) in
        estimatedBlockWidth(
          MotionCaptionTitle(
            text: String(line), startFrame: title.startFrame, endFrame: title.endFrame,
            x: title.x, y: title.y, graphemeFrames: [], style: title.style,
            speaker: title.speaker),
          style: style) <= room
      }
      let characters = Array(title.text)
      let onsets = Array(title.graphemeFrames)
      guard characters.count == onsets.count else { return title }
      let spoken = characters.indices.filter { characters[$0] != "\n" }
      guard !spoken.isEmpty else { return title }
      let said = spoken.map { characters[$0] }
      let lines = CaptionEdits.broken(said, fits: fits)
      // The segmentation must account for every character once; otherwise the frames no longer
      // match the text and the plan's own wrap stands (a trap in the viewer is worse than a break).
      guard lines.map(\.count).reduce(0, +) == said.count else { return title }
      var text = ""
      var frames: [Int] = []
      var next = 0
      for (number, line) in lines.enumerated() {
        if number > 0 {
          text.append("\n")
          frames.append(onsets[spoken[next]])
        }
        for character in line {
          text.append(character)
          frames.append(onsets[spoken[next]])
          next += 1
        }
      }
      guard text != title.text else { return title }
      return MotionCaptionTitle(
        text: text, startFrame: title.startFrame, endFrame: title.endFrame, x: title.x,
        y: title.y, graphemeFrames: frames, style: title.style, alignment: title.alignment,
        speaker: title.speaker)
    }
  }

  /// One title's effective options: the layout's, with its speaker's laid over them.
  struct Options {
    let mode: CaptionLayout.Mode
    let offsetX: Double
    let offsetY: Double
    let margin: Double
    let faceGap: Double
    let minScore: Double
    let maxDrift: Double

    init(_ layout: CaptionLayout, speaker: String?) {
      let own = speaker.flatMap { layout.speakers?[$0] }
      mode = own?.mode ?? layout.mode
      offsetX = own?.offsetX ?? layout.offsetX ?? 0
      offsetY = own?.offsetY ?? layout.offsetY ?? 0
      margin = own?.margin ?? layout.margin ?? defaultMargin
      faceGap = own?.faceGap ?? layout.faceGap ?? defaultFaceGap
      minScore = own?.minScore ?? layout.minScore ?? defaultMinScore
      maxDrift = own?.maxDrift ?? layout.maxDrift ?? defaultMaxDrift
    }
  }

  /// The gap between stacked titles (`speaker_subtitles.STACK_GAP`).
  static let stackGap = 12.0

  /// The smallest factor a stack shrinks to (`caption_layout_file.MIN_STACK_SCALE`): a factor of
  /// 0 made the style's fontSize zero, which is not a style at all, so the whole placement was
  /// refused and every row fell back to its raw plan coordinate (measured 2026-12-01).
  static let minStackScale = 0.35

  /// Each title's resolved Motion position and its basis.
  public static func placements(plan: CaptionPlan, layout: CaptionLayout, faces: CaptionFaces?)
    throws -> [Placement]
  {
    try plan.validate()
    try layout.validate()
    let ids = Set((plan.speakers ?? []).map(\.id))
    guard Set((layout.speakers ?? [:]).keys).isSubset(of: ids) else {
      throw CaptionRenderError.invalid("The caption layout names a speaker the plan lacks")
    }
    let height = Double(plan.height)
    let width = Double(plan.width)
    let margins = verticalMargins(plan)
    let icons = iconSpanIndex(plan)
    var observed: [String: [(frame: Int, top: Double, left: Double, width: Double)]] = [:]
    var result: [Placement] = []
    var desired: [Double] = []
    var boxes: [Double] = []
    var sizes: [Double] = []
    var reaches: [(above: Double, below: Double)] = []
    var ceilings: [Double] = []
    var spans: [(left: Double, right: Double)] = []
    var indexes: [Double: [Int: [(top: Double, left: Double, width: Double)]]] = [:]
    var indexFrames: [Double: [Int]] = [:]
    for title in plan.titles {
      let speaker = plan.version == 2 ? title.speaker : nil
      let options = Options(layout, speaker: speaker)
      var size = (title.style ?? plan.style).fontSize
      let lines = Double(title.text.count { $0 == "\n" } + 1)
      var top = height / 2 - title.y - padding - emAscent * size
      var box = emLineHeight * size + (lines - 1) * emAdvance * size
      var basis = Basis.mode
      var fontSize: Double?
      var ceiling = Double.infinity
      // The block's horizontal span, so only a face actually in the way lifts the row: a face
      // beside the block is not the caption's to cover (`caption_layout_file.resolve`).
      var x = clearOfIcon(
        insideSafeZone(
          max(-width / 2, min(title.x + options.offsetX, width / 2)), title: title, plan: plan),
        title: title, plan: plan, index: icons)
      var half = estimatedBlockWidth(title, style: title.style ?? plan.style) / 2
      // A block cleared of the icon column can still reach past the right margin: drawn at the
      // size that fits beside the icon, it never leaves the safe zone (`caption_layout_file`,
      // measured 2026-12-03: a lane caption 23 px past the margin). The rim does not shrink with
      // the text, so the size that fits is solved rather than scaled.
      let sideLeft = Double(plan.safeLeft ?? 0)
      let sideRight = Double(plan.safeRight ?? 0)
      let leftEdge = width / 2 + x - half
      let room = width - sideRight - leftEdge
      if plan.safeLeft != nil, plan.safeRight != nil, room < 2 * half,
        2 * half <= width - sideLeft - sideRight
      {
        let style = title.style ?? plan.style
        let rim = 2 * (style.rim + 2)
        let em = (2 * half - rim) / size
        size = max(size * minStackScale, min(size, (room - rim) / em))
        half = room / 2
        x = leftEdge + half - width / 2
        box = emLineHeight * size + (lines - 1) * emAdvance * size
        top = height / 2 - title.y - padding - emAscent * size
      }
      let span = (width / 2 + x - half)...(width / 2 + x + half)
      var placed: Double
      switch options.mode {
      case .plan: (basis, placed) = (.plan, top)
      case .top: placed = options.margin
      case .bottom: placed = height - options.margin - box
      case .center: placed = (height - box) / 2
      case .aboveFace:
        let key = speaker ?? ""
        let tops =
          try observed[key]
          ?? faceTops(plan: plan, speaker: speaker, minScore: options.minScore, faces: faces)
        observed[key] = tops
        if let face = faceTop(tops, title: title, maxDrift: options.maxDrift) {
          basis = face.held ? .held : .face
          ceiling = face.top - options.faceGap
          // A face overlapping the block is cleared whichever speaker it belongs to: the
          // single-face rule above cannot see the second face on a frame (`facesInTheWay`).
          let score = options.minScore
          if indexes[score] == nil {
            indexes[score] = faceIndex(faces, minScore: score)
            indexFrames[score] = (indexes[score] ?? [:]).keys.sorted()
          }
          let inTheWay = facesInTheWay(
            indexes[score] ?? [:], frames: indexFrames[score] ?? [], span: span,
            start: title.startFrame, end: title.endFrame)
          if let other = faceTop(inTheWay, title: title, maxDrift: options.maxDrift) {
            ceiling = min(ceiling, other.top - options.faceGap)
          }
          // A block taller than the room above the face is drawn smaller to fit it: clamped
          // onto the face it would be the defect the viewer reported (user, 2026-12-01).
          let room = ceiling - margins.top
          if box > room, room > 0 {
            size *= room / box
            box = emLineHeight * size + (lines - 1) * emAdvance * size
            fontSize = size
          }
          placed = max(options.margin, min(height - options.margin, ceiling) - box)
        } else {
          (basis, placed) = (.plan, top)
        }
      }
      placed = max(margins.top, min(placed + options.offsetY, height - margins.bottom - box))
      desired.append(placed)
      boxes.append(box)
      sizes.append(size)
      ceilings.append(ceiling)
      let reach = iconReach(plan: plan, title: title, top: top, box: box, index: icons)
      reaches.append(reach)
      // The lane a row occupies is its block plus the icon column when it carries an icon: a
      // caption beside another row's icon is in the way of it even when the two blocks do not
      // meet (measured 2026-12-02, where the row's own icon sat between the two).
      let laneLeft =
        reach.above != 0 || reach.below != 0 ? min(x - half, iconColumn(plan)) : x - half
      spans.append((left: laneLeft, right: x + half))
      result.append(
        Placement(
          x: x, y: height / 2 - (placed + padding + emAscent * size), basis: basis,
          fontSize: fontSize))
    }
    if plan.version == 2 {
      let (tops, scales) = packStacks(
        plan.titles, spans: spans, desired: desired, boxes: boxes, reach: reaches,
        ceilings: ceilings, margins: margins, canvas: height)
      for index in result.indices {
        let size = sizes[index] * scales[index]
        if scales[index] != 1 { result[index].fontSize = size }
        result[index].y = height / 2 - (tops[index] + padding + emAscent * size)
      }
    }
    return result
  }

  /// The plan's top and bottom margins, or a tenth of its height each where it has none
  /// (`replay.caption_safe_zone.safe_vertical`): no block leaves them.
  static func verticalMargins(_ plan: CaptionPlan) -> (top: Double, bottom: Double) {
    let defaultMargin = Int((Double(plan.height) / 10).rounded())
    return (
      Double(plan.safeTop ?? defaultMargin), Double(plan.safeBottom ?? defaultMargin))
  }

  /// The one x every speaker icon is drawn at: the plan's left safe margin
  /// (`replay.caption_layout_file.icon_column`), so the icons form a single column.
  static func iconColumn(_ plan: CaptionPlan) -> Double {
    Double(plan.safeLeft ?? 0)
  }

  /// Each speaker's icon spans sorted by start frame, built once per plan
  /// (`caption_layout_file.icon_span_index`): reading every span for every title blocked the main
  /// queue past its watchdog limit on a 2760-title plan (measured 2026-12-01, 2.0s).
  static func iconSpanIndex(_ plan: CaptionPlan)
    -> [String: [(start: Int, end: Int, box: [Int])]]
  {
    var index: [String: [(start: Int, end: Int, box: [Int])]] = [:]
    for span in plan.iconSpans ?? [] {
      index[span.speaker, default: []].append((span.startFrame, span.endFrame, span.box))
    }
    for key in index.keys { index[key]?.sort { $0.start < $1.start } }
    return index
  }

  /// The icon box of `speaker`'s span over `start`, if one covers it.
  static func spanBox(
    _ index: [String: [(start: Int, end: Int, box: [Int])]], speaker: String, start: Int
  ) -> [Int]? {
    guard let spans = index[speaker] else { return nil }
    var low = 0
    var high = spans.count
    while low < high {
      let middle = (low + high) / 2
      if spans[middle].start <= start { low = middle + 1 } else { high = middle }
    }
    guard low > 0, start < spans[low - 1].end else { return nil }
    return spans[low - 1].box
  }

  /// A title's x with its block starting a gap right of the icon column: every icon in the
  /// delivery shares one x and no caption is ever drawn over the icon beside it (user,
  /// 2026-12-01). Every plan is placed through here, so a new delivery's captions clear their
  /// icons without per-video settings.
  static func clearOfIcon(
    _ x: Double, title: MotionCaptionTitle, plan: CaptionPlan,
    index: [String: [(start: Int, end: Int, box: [Int])]]? = nil
  ) -> Double {
    guard let icon = iconBox(of: title, plan: plan, index: index) else { return x }
    // Positions are Motion's (canvas centre, x right); the icon box is top-left pixels.
    let width = estimatedBlockWidth(title, style: title.style ?? plan.style)
    let left = iconColumn(plan) + Double(icon[2]) + iconGap
    return left + width / 2 - Double(plan.width) / 2
  }

  /// The icon a title shows beside it: the span over its start, else its speaker's box when
  /// that speaker draws one on every frame. A span's box is the stored one: the caption is
  /// cleared of it first, then the icon is drawn beside that cleared caption
  /// (`CaptionSpeakerIcons.beside`), so the two steps never chase each other.
  static func iconBox(
    of title: MotionCaptionTitle, plan: CaptionPlan,
    index: [String: [(start: Int, end: Int, box: [Int])]]? = nil
  ) -> [Int]? {
    guard let speaker = title.speaker else { return nil }
    // A title whose speaker has no span over it (a plan whose spans were left behind by an
    // earlier cut) still keeps clear of its own icon's box (user, 2026-12-01).
    let box: [Int]?
    if let index {
      box = spanBox(index, speaker: speaker, start: title.startFrame)
    } else {
      box = plan.iconSpans?.first {
        $0.speaker == speaker && ($0.startFrame..<$0.endFrame).contains(title.startFrame)
      }?.box
    }
    return box ?? (plan.speakers ?? []).first { $0.id == speaker }?.iconBox
  }

  /// A centred title's position with its estimated block between the plan's margins; a block wider
  /// than they leave sits in their middle. The estimate needs no installed font, so every reader
  /// of the plan agrees (`docs/caption-plan.md` "Safe zone").
  static func insideSafeZone(_ x: Double, title: MotionCaptionTitle, plan: CaptionPlan) -> Double {
    guard let left = plan.safeLeft, let right = plan.safeRight, title.alignment == nil else {
      return x
    }
    let width = Double(plan.width)
    let (low, high) = (Double(left) - width / 2, width / 2 - Double(right))
    let half = estimatedBlockWidth(title, style: title.style ?? plan.style) / 2
    return high - low <= 2 * half ? (low + high) / 2 : max(low + half, min(x, high - half))
  }

  /// The widest line at 0.6 em per ASCII character, 0.5 em per half-width form and 1 em per other
  /// character, with the rim on both sides.
  static func estimatedBlockWidth(_ title: MotionCaptionTitle, style: MotionCaptionStyle) -> Double
  {
    let widest =
      title.text.split(separator: "\n", omittingEmptySubsequences: false)
      .map { line in
        line.unicodeScalars.reduce(0.0) { total, scalar in
          total + (scalar.isASCII ? 0.6 : (0xFF61...0xFFDC).contains(scalar.value) ? 0.5 : 1.0)
        }
      }
      .max() ?? 0
    return widest * style.fontSize + 2 * (style.rim + rimAntialias)
  }

  /// Each title's top (top-down canvas pixels) with the titles alive together in its cluster
  /// (`caption_layout_file.stacked`): one stack per cluster, packed from its blocks' own heights
  /// and their icons' reach, `stackGap` apart, and clamped inside the margins — so a moment with
  /// three speakers keeps its rows together and never draws one above the top margin (user,
  /// 2026-12-01). The order is where each would sit alone, so a speaker keeps its place. A stack
  /// taller than the band keeps its top margin and is reported by the safe-zone check.
  static func packStacks(
    _ titles: [MotionCaptionTitle], spans: [(left: Double, right: Double)], desired: [Double],
    boxes: [Double], reach: [(above: Double, below: Double)], ceilings: [Double],
    margins: (top: Double, bottom: Double), canvas: Double
  ) -> ([Double], [Double]) {
    var tops = desired
    var scales = [Double](repeating: 1, count: titles.count)
    // Two titles share a stack when both are unassigned, when the plan puts them at one x
    // (`stack_group`: speakers sharing one place show together), or their lanes meet across the
    // canvas: keyed on the exact x alone, two captions alive together at slightly different x
    // were drawn on one row, 53 px apart with 150 px blocks (measured 2026-12-02, the viewer's
    // 4WAX 17:05.688).
    let shares = { (one: Int, other: Int) -> Bool in
      guard titles[one].speaker != nil || titles[other].speaker != nil else { return true }
      guard titles[one].speaker != nil, titles[other].speaker != nil else { return false }
      if abs(titles[one].x - titles[other].x) < 1 { return true }
      return spans[one].left < spans[other].right && spans[other].left < spans[one].right
    }
    // One stack's rows, `icons` apart by their spans, clamped inside the margins.
    func packed(_ order: [Int]) -> ([Double], Double) {
      var out = tops
      let base = order.reduce(0.0) { $0 + boxes[$1] }
      let fixed = order.reduce(0.0) { $0 + reach[$1].above + reach[$1].below }
      let gaps = stackGap * Double(order.count - 1)
      var total = base + fixed + gaps
      // The whole stack clears the highest live face, not just each row its own: a lower row
      // anchored on a lower face would otherwise be drawn across the speaker above it
      // (measured: three rows, the last over the face at 114940).
      var scale = 1.0
      // The stack must fit the band as well as the room above its face: packing the rows on
      // their captions alone to fit the band drew the next row's icon over the nameplate under
      // the one above (measured 2026-12-01), so the band shrinks the stack instead.
      let band = canvas - margins.top - margins.bottom
      let face = order.map({ ceilings[$0] }).min() ?? .infinity
      // The safe band is the hard limit; the face tightens it when it is closer.
      let room = min(face - margins.top, band)
      // A stack taller than the band is drawn smaller to fit it: held at the top margin its last
      // row crossed the bottom margin (measured: block top 1989 on a 1920 canvas). Only the block
      // shrinks; the icon reach is not the caption's to spend. The floor keeps the factor
      // non-zero, so the style stays valid even when the room is very small.
      if total > room, room > 0, base > 0 {
        scale = min(1, max(minStackScale, (room - fixed - gaps) / base))
        total = base * scale + fixed + gaps
      }
      // The stack is anchored on the row of the speaker whose captions carry through the cluster:
      // a caption that joins for a moment (a split part) is packed above the speaker who was there
      // before and after, so that speaker's line does not jump between its neighbouring subtitles
      // (user, 2026-12-03). Anchoring on the longest row alone moved the speaker whose chain
      // outlived it (measured: the left row at 30764-30809 moved 251 px for a 33-frame part that
      // appeared at 30765).
      let low = order.map { titles[$0].startFrame }.min() ?? 0
      let high = order.map { titles[$0].endFrame }.max() ?? 0
      func carries(_ member: Int) -> (Int, Int) {
        guard let speaker = titles[member].speaker else { return (0, 0) }
        let held = titles.reduce(0) { total, title in
          guard title.speaker == speaker, title.startFrame <= high, title.endFrame >= low else {
            return total
          }
          return total + title.endFrame - title.startFrame
        }
        return (held, titles[member].endFrame - titles[member].startFrame)
      }
      let anchor =
        order.max {
          let one = carries($0)
          let other = carries($1)
          return one.0 == other.0 ? one.1 < other.1 : one.0 < other.0
        } ?? order[0]
      func span(_ member: Int) -> Double {
        boxes[member] * scale + reach[member].above + reach[member].below
      }
      // The anchor keeps the top it would have alone, and every other row keeps its own top too
      // unless it would be drawn over a row it is alive with, and then moves just clear of it. A
      // caption that spans a speaker change therefore stays put while the captions that come and go
      // move around it (user, 2026-12-03); packing the whole cluster from one cursor moved captions
      // that had not changed by hundreds of pixels (measured: the left row 1519 -> 1268 because a
      // row that had already ended was counted in its stack).
      out[anchor] = max(
        margins.top, min(desired[anchor], canvas - margins.bottom - span(anchor)))
      var placedRows = [anchor]
      for member in order.sorted(by: {
        (titles[$0].startFrame, $0) < (titles[$1].startFrame, $1)
      }) where member != anchor {
        var top = desired[member]
        for _ in 0..<order.count {
          var moved = false
          for taken in placedRows {
            guard titles[member].startFrame < titles[taken].endFrame,
              titles[taken].startFrame < titles[member].endFrame
            else { continue }
            guard top < out[taken] + span(taken) + stackGap,
              out[taken] < top + span(member) + stackGap
            else { continue }
            let above = out[taken] - span(member) - stackGap
            let below = out[taken] + span(taken) + stackGap
            top = above >= margins.top ? above : below
            moved = true
          }
          if !moved { break }
        }
        out[member] = max(margins.top, min(top, canvas - margins.bottom - span(member)))
        placedRows.append(member)
      }
      return (out, scale)
    }
    func inside(_ candidate: [Double], _ order: [Int]) -> Bool {
      order.allSatisfy {
        candidate[$0] >= margins.top - 0.5
          && candidate[$0] + boxes[$0] <= canvas - margins.bottom + 0.5
      }
    }
    // One stack per cluster of titles that can share a moment and a row, packed once: packing each
    // title's own live set let a later title's stack overwrite an earlier one's row, so three
    // speakers chained 397-398-399 left two blocks 53 px apart with 150 px boxes (measured
    // 2026-12-02, the viewer's 4WAX 17:05.688). A cluster never overlaps another in time, so its
    // rows can be packed as one.
    var seen = [Bool](repeating: false, count: titles.count)
    for index in titles.indices where !seen[index] {
      seen[index] = true
      var cluster = [index]
      var cursor = 0
      while cursor < cluster.count {
        let member = cluster[cursor]
        cursor += 1
        for other in titles.indices where !seen[other] {
          guard shares(member, other) else { continue }
          guard titles[member].startFrame < titles[other].endFrame,
            titles[other].startFrame < titles[member].endFrame
          else { continue }
          seen[other] = true
          cluster.append(other)
        }
      }
      guard cluster.count > 1 else { continue }
      let byIcon = cluster.sorted {
        (desired[$0] - reach[$0].above, $0) < (desired[$1] - reach[$1].above, $1)
      }
      let (withIcons, iconScale) = packed(byIcon)
      for member in byIcon {
        tops[member] = withIcons[member]
        scales[member] = iconScale
      }
    }
    return (tops, scales)
  }

  /// How far the icon span over a title's start reaches above and below the title's plan box
  /// (`caption_layout_file.icon_reach`): a span moves with its title, so stacking keeps the
  /// icons, and the names under them, clear as well.
  static func iconReach(
    plan: CaptionPlan, title: MotionCaptionTitle, top: Double, box: Double,
    index: [String: [(start: Int, end: Int, box: [Int])]]? = nil
  ) -> (above: Double, below: Double) {
    let found = iconBox(of: title, plan: plan, index: index)
    guard let icon = found else { return (0, 0) }
    // Drawn beside its row with its top at the row's top (`CaptionSpeakerIcons.beside`), an icon
    // reaches only as far below as its own height exceeds the block. Measuring the span's stored
    // absolute box spent the icon's whole offset from the canvas top on every row and shrank
    // three-speaker stacks to the floor (measured 2026-12-01: 1735px reach, row at top 1927).
    // Reading only spans left a row whose speaker draws an every-frame box with no reach at all,
    // so two icons were packed 12 px apart and drawn over one another (measured 2026-12-03, the
    // viewer's 4WAX 17:05.745).
    let side = Double(icon[2])
    var low = max(Double(icon[3]), side)
    // The speaker's live name is drawn under the icon (`CaptionSpeakerIcons.nameBitmap`) and
    // reaches past the square the icon file fills; a row packed without it drew its icon over the
    // name under the row above (measured 2026-12-03, the viewer's 4WAX 17:05.745).
    if let label = plan.label, label.share > 0, let speaker = title.speaker,
      (plan.speakers ?? []).contains(where: { $0.id == speaker && !$0.name.isEmpty })
    {
      low = max(low, side + CaptionSpeakerIcons.labelGap * side + emLineHeight * label.share * side)
    }
    return (0, max(0, low - box))
  }

  /// (frame, top) observations of `speaker`'s face (nil: an unassigned title or a version-1
  /// plan), in frame order: version-1 tracks and unassigned titles take frames showing exactly
  /// one face; a speaker takes frames with exactly one qualifying face in its lane band.
  static func faceTops(
    plan: CaptionPlan, speaker: String?, minScore: Double, faces: CaptionFaces?
  ) throws -> [(frame: Int, top: Double, left: Double, width: Double)] {
    guard let faces else {
      throw CaptionRenderError.invalid("Caption mode aboveFace needs the delivery's face track")
    }
    try faces.validate()
    guard (faces.width, faces.height) == (plan.width, plan.height) else {
      throw CaptionRenderError.invalid("The face track is not on the plan's canvas")
    }
    let lane = speaker.map { band(of: $0, plan: plan) }
    return faces.samples.compactMap { sample in
      let found: CaptionFaces.Box?
      if let boxes = sample.boxes {
        // A box touching the canvas top is a face clipped by the frame: no caption can sit above
        // it, so it never anchors the above-face row (a hand filling the top of the frame did
        // that to みらいちゃ's block, which then landed over 熊童子かすみ's face).
        let qualifying = boxes.filter { $0.score >= minScore && $0.y > 0 }
        if let lane {
          // Speakers separated by hand can share one lane, and a lane can hold no face at a
          // frame: that speaker clears the highest face on the canvas instead of falling back
          // to the plan row, which sat 熊童子かすみ's captions over her face (user, 2026-12-01).
          let inside = qualifying.filter { lane.contains($0.x + $0.w / 2) }
          found =
            inside.isEmpty
            ? qualifying.min { $0.y < $1.y }
            : (inside.count == 1 ? inside[0] : nil)
        } else {
          found = boxes.count == 1 ? qualifying.first : nil
        }
      } else {
        found = sample.faceCount == 1 ? sample.box.flatMap { $0.score >= minScore ? $0 : nil } : nil
      }
      return found.map { (sample.frame, $0.y, $0.x, $0.w) }
    }
  }

  /// A speaker's lane band in canvas pixels: from the midpoint with its left neighbour
  /// (inclusive) to the one with its right neighbour (exclusive), open at the ends.
  static func band(of speaker: String, plan: CaptionPlan) -> Range<Double> {
    let centres = (plan.speakers ?? []).map {
      (id: $0.id, x: Double(plan.width) / 2 + ($0.faceLaneX ?? $0.laneX))
    }
    .sorted { $0.x < $1.x }
    // Validated plans name only their own speakers; an unknown one has no band.
    guard let index = centres.firstIndex(where: { $0.id == speaker }) else { return 0..<0 }
    let low = index == 0 ? -Double.infinity : (centres[index - 1].x + centres[index].x) / 2
    let high =
      index == centres.count - 1 ? Double.infinity : (centres[index].x + centres[index + 1].x) / 2
    return low..<high
  }

  /// Every face box scoring `minScore`, by sampled frame (`caption_layout_file.face_index`):
  /// built once per score, because a scan per title stalled the main queue on a long plan.
  static func faceIndex(
    _ faces: CaptionFaces?, minScore: Double
  ) -> [Int: [(top: Double, left: Double, width: Double)]] {
    guard let faces else { return [:] }
    var index: [Int: [(top: Double, left: Double, width: Double)]] = [:]
    for sample in faces.samples {
      let boxes = (sample.boxes ?? [sample.box].compactMap { $0 })
        .filter { $0.score >= minScore && $0.y > 0 }
      if !boxes.isEmpty { index[sample.frame] = boxes.map { ($0.y, $0.x, $0.w) } }
    }
    return index
  }

  /// The faces overlapping `span` at the frames of `start...end`, or at the nearest frame either
  /// side when that range holds none (`caption_layout_file.faces_in_the_way`).
  static func facesInTheWay(
    _ index: [Int: [(top: Double, left: Double, width: Double)]], frames: [Int],
    span: ClosedRange<Double>, start: Int, end: Int
  ) -> [(frame: Int, top: Double, left: Double, width: Double)] {
    func overlapping(_ frame: Int) -> [(frame: Int, top: Double, left: Double, width: Double)] {
      (index[frame] ?? [])
        .filter { $0.left < span.upperBound && $0.left + $0.width > span.lowerBound }
        .map { (frame, $0.top, $0.left, $0.width) }
    }
    let low = frames.firstIndex { $0 >= start } ?? frames.count
    let high = frames.firstIndex { $0 > end } ?? frames.count
    let picked = frames[low..<high].flatMap(overlapping)
    if picked.isEmpty, low > 0, high < frames.count {
      return [frames[low - 1], frames[high]].flatMap(overlapping)
    }
    return picked
  }

  /// The highest face top seen in [startFrame, endFrame] (both inclusive); else the higher of
  /// the nearest ones before and after, held when they differ by at most `maxDrift`.
  static func faceTop(
    _ tops: [(frame: Int, top: Double, left: Double, width: Double)], title: MotionCaptionTitle,
    maxDrift: Double
  ) -> (top: Double, held: Bool)? {
    let low = firstIndex(tops) { $0.frame >= title.startFrame }
    let high = firstIndex(tops) { $0.frame > title.endFrame }
    if low < high { return (tops[low..<high].reduce(.infinity) { min($0, $1.top) }, false) }
    guard low > 0, high < tops.count,
      abs(tops[low - 1].top - tops[high].top) <= maxDrift
    else { return nil }
    return (min(tops[low - 1].top, tops[high].top), true)
  }

  /// The first index whose element satisfies `predicate`, which holds from some index on.
  static func firstIndex(
    _ tops: [(frame: Int, top: Double, left: Double, width: Double)],
    where predicate: ((frame: Int, top: Double, left: Double, width: Double)) -> Bool
  ) -> Int {
    var low = 0
    var high = tops.count
    while low < high {
      let middle = (low + high) / 2
      if predicate(tops[middle]) { high = middle } else { low = middle + 1 }
    }
    return low
  }
}
