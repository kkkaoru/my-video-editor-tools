import Darwin
import Foundation
import NaturalLanguage

/// A viewer's edits of a version-2 caption plan, saved beside it as
/// `<movie stem>.caption-edits.json` and applied whenever the plan is read (TranscriptViewer,
/// caption-burn, the web viewer), so the published plan itself never changes
/// (docs/caption-plan.md, "Caption edits"). Lengths are canvas pixels, y down.
public struct CaptionEdits: Codable, Equatable, Sendable {
  public static let suffix = ".caption-edits.json"
  /// Written and flushed before `suffix`, so a panic during the visible save can be restored.
  public static let recoverySuffix = ".caption-edits.recovery.json"

  /// One title's new text or speaker, found by its start frame, speaker and text in the plan;
  /// `parts` replace the title with captions of their own (a split), ignoring the other two.
  /// `dx`/`dy` move the title from its place (pixels, y down); parts move by their own.
  public struct Title: Codable, Equatable, Sendable {
    public var startFrame: Int
    public var speaker: String?
    public var text: String
    public var newText: String?
    public var newSpeaker: String?
    public var parts: [Piece]?
    public var dx: Int?
    public var dy: Int?
    /// The title is not shown. Absent means kept.
    public var removed: Bool?

    public init(
      startFrame: Int, speaker: String?, text: String, newText: String? = nil,
      newSpeaker: String? = nil, parts: [Piece]? = nil, dx: Int? = nil, dy: Int? = nil,
      removed: Bool? = nil
    ) {
      self.startFrame = startFrame
      self.speaker = speaker
      self.text = text
      self.newText = newText
      self.newSpeaker = newSpeaker
      self.parts = parts
      self.dx = dx
      self.dy = dy
      self.removed = removed
    }

    /// Whether this edit is of `title`: its start, speaker and text, line breaks aside, so a
    /// plan paged again (another size, another wrap) keeps its edits.
    public func matches(_ title: MotionCaptionTitle) -> Bool {
      startFrame == title.startFrame && speaker == title.speaker
        && Self.unbroken(text) == Self.unbroken(title.text)
    }

    static func unbroken(_ text: String) -> String { text.filter { $0 != "\n" } }
  }

  /// A caption of its own (a part of a split title, or one inserted where nothing was
  /// recognised): shown from `startFrame` until before `endFrame`, at its speaker's row moved by
  /// `dx`/`dy`.
  public struct Piece: Codable, Equatable, Sendable {
    public var text: String
    public var speaker: String?
    public var startFrame: Int
    public var endFrame: Int
    public var dx: Int
    public var dy: Int

    public init(
      text: String, speaker: String?, startFrame: Int, endFrame: Int, dx: Int = 0, dy: Int = 0
    ) {
      self.text = text
      self.speaker = speaker
      self.startFrame = startFrame
      self.endFrame = endFrame
      self.dx = dx
      self.dy = dy
    }

    var isValid: Bool {
      !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && startFrame >= 0
        && startFrame < endFrame && speaker.map { !$0.isEmpty } ?? true
    }
  }

  /// A speaker icon's move and scale from its `iconBox` (the scale keeps the box's top left),
  /// and the image file beside the plan that replaces the plan's icon, with its SHA-256.
  public struct Icon: Codable, Equatable, Sendable {
    public var dx: Int
    public var dy: Int
    public var scale: Double
    public var image: String?
    public var imageSha256: String?

    public init(
      dx: Int = 0, dy: Int = 0, scale: Double = 1, image: String? = nil,
      imageSha256: String? = nil
    ) {
      self.dx = dx
      self.dy = dy
      self.scale = scale
      self.image = image
      self.imageSha256 = imageSha256
    }
  }

  /// An image file beside the plan (the title logo), drawn as it is into `box`
  /// (`[x, y, width, height]`, canvas pixels, origin top left) over the movie.
  public struct Logo: Codable, Equatable, Sendable {
    public var image: String
    public var imageSha256: String
    public var box: [Int]

    public init(image: String, imageSha256: String, box: [Int]) {
      self.image = image
      self.imageSha256 = imageSha256
      self.box = box
    }

    var isValid: Bool {
      box.count == 4 && box[2] >= 1 && box[3] >= 1 && Self.isFile(image)
        && CaptionNameplate.isDigest(imageSha256)
    }

    static func isFile(_ name: String) -> Bool {
      !name.isEmpty && URL(fileURLWithPath: name).lastPathComponent == name
    }
  }

  /// The speakers' names, drawn live under each `iconBox` icon in the captions' own style:
  /// `share` of the icon's width is the font size, so a name grows with its icon. Unset values
  /// keep the plan style's (lengths as at the plan style's size) and the speaker's colours.
  public struct Label: Codable, Equatable, Sendable {
    public var share: Double
    public var fontName: String?
    public var colorTop: String?
    public var colorBottom: String?
    public var keyline: Double?
    public var whiteBorder: Double?
    public var rim: Double?
    public var shadowOpacity: Double?

    public init(
      share: Double = 0.18, fontName: String? = nil, colorTop: String? = nil,
      colorBottom: String? = nil, keyline: Double? = nil, whiteBorder: Double? = nil,
      rim: Double? = nil, shadowOpacity: Double? = nil
    ) {
      self.share = share
      self.fontName = fontName
      self.colorTop = colorTop
      self.colorBottom = colorBottom
      self.keyline = keyline
      self.whiteBorder = whiteBorder
      self.rim = rim
      self.shadowOpacity = shadowOpacity
    }

    var isValid: Bool {
      share > 0 && share <= 1 && fontName.map { !$0.isEmpty } ?? true
        && [colorTop, colorBottom].allSatisfy { $0.map { CaptionRGB(hex: $0) != nil } ?? true }
        && [keyline, whiteBorder, rim].allSatisfy { $0.map { $0 >= 0 && $0 <= 40 } ?? true }
        && shadowOpacity.map { (0...1).contains($0) } ?? true
    }
  }

  /// A text logo shown for the whole movie, drawn by the captions' renderer in `style` (a plan
  /// style): its block centred `x` from the canvas centre, its top at `top`.
  public struct Banner: Codable, Equatable, Sendable {
    public var text: String
    public var x: Double
    public var top: Double
    public var style: MotionCaptionStyle

    public init(text: String, x: Double = 0, top: Double, style: MotionCaptionStyle) {
      self.text = text
      self.x = x
      self.top = top
      self.style = style
    }

    var isValid: Bool {
      !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && x.isFinite && top.isFinite
        && (try? style.validate()) != nil
    }
  }

  /// The widest a left or right safe zone may be, in percent of the width (the native app's).
  public static let safeZoneLimit = 40.0

  public var version: Int
  public var titles: [Title]
  /// Captions inserted where the plan has none, drawn after its titles that start with them.
  public var added: [Piece]?
  /// The whole block of rows (captions and icons) moved.
  public var offsetX: Int
  public var offsetY: Int
  /// Added between one speaker's row and the next, in the plan's speaker order.
  public var spacing: Int
  public var icons: [String: Icon]
  public var logo: Logo?
  public var label: Label?
  public var banner: Banner?
  /// The text's side margins in percent of the width, both or neither, replacing the plan's
  /// `safeLeft`/`safeRight`; left-aligned titles and icon boxes move with the left one.
  public var safeLeftPercent: Double?
  public var safeRightPercent: Double?
  /// The top and bottom guide bands in percent of the height, each on its own (0 to 40); shown
  /// with the side margins but never moving the captions.
  public var safeTopPercent: Double?
  public var safeBottomPercent: Double?
  /// 字幕アニメーション: false shows every caption whole from its start; nil keeps the plan's
  /// own onsets.
  public var typeOn: Bool?

  /// Frames where an image stands in for missing captions (drawn live, never burned).
  public var standIn: [StandIn]? = nil
  /// The countdown drawn live over its frames: images beside the movie, one per equal share.
  public var countdown: Countdown? = nil

  /// A window where the stand-in image may appear, and only while no caption shows.
  public struct StandIn: Codable, Equatable, Sendable {
    public var startFrame: Int
    public var endFrame: Int

    public init(startFrame: Int, endFrame: Int) {
      self.startFrame = startFrame
      self.endFrame = endFrame
    }
  }

  /// Images drawn live over their frames: files beside the movie, one per equal share of the
  /// window. With `box` they are drawn aspect-fit there (`[x, y, width, height]`, canvas pixels,
  /// origin top left) whatever the captions do; without it, centred at a third of the picture.
  public struct Countdown: Codable, Equatable, Sendable {
    public var startFrame: Int
    public var endFrame: Int
    public var images: [String]
    public var box: [Int]?

    public init(startFrame: Int, endFrame: Int, images: [String], box: [Int]? = nil) {
      self.startFrame = startFrame
      self.endFrame = endFrame
      self.images = images
      self.box = box
    }

    var isValid: Bool {
      startFrame < endFrame && !images.isEmpty && images.allSatisfy(Logo.isFile)
        && (box.map { $0.count == 4 && $0[2] >= 1 && $0[3] >= 1 } ?? true)
    }
  }

  public init(
    titles: [Title] = [], added: [Piece]? = nil, offsetX: Int = 0, offsetY: Int = 0,
    spacing: Int = 0,
    icons: [String: Icon] = [:], logo: Logo? = nil, label: Label? = nil, banner: Banner? = nil,
    safeLeftPercent: Double? = nil, safeRightPercent: Double? = nil,
    safeTopPercent: Double? = nil, safeBottomPercent: Double? = nil, typeOn: Bool? = nil
  ) {
    version = 1
    self.titles = titles
    self.added = added
    self.offsetX = offsetX
    self.offsetY = offsetY
    self.spacing = spacing
    self.icons = icons
    self.logo = logo
    self.label = label
    self.banner = banner
    self.safeLeftPercent = safeLeftPercent
    self.safeRightPercent = safeRightPercent
    self.safeTopPercent = safeTopPercent
    self.safeBottomPercent = safeBottomPercent
    self.typeOn = typeOn
  }

  public var isEmpty: Bool { self == CaptionEdits() }

  public static func decode(_ data: Data) throws -> CaptionEdits {
    let edits: CaptionEdits
    do {
      edits = try JSONDecoder().decode(CaptionEdits.self, from: data)
    } catch {
      throw CaptionRenderError.invalid("Unreadable caption edits: \(error)")
    }
    guard edits.version == 1,
      (edits.added ?? []).allSatisfy(\.isValid),
      edits.titles.allSatisfy({ ($0.parts ?? []).allSatisfy(\.isValid) }),
      edits.icons.values.allSatisfy(\.isValid),
      edits.logo?.isValid ?? true, edits.label?.isValid ?? true, edits.banner?.isValid ?? true,
      edits.countdown?.isValid ?? true,
      (edits.safeLeftPercent == nil) == (edits.safeRightPercent == nil),
      [
        edits.safeLeftPercent, edits.safeRightPercent, edits.safeTopPercent,
        edits.safeBottomPercent,
      ].allSatisfy({
        $0.map { (0...safeZoneLimit).contains($0) } ?? true
      })
    else {
      throw CaptionRenderError.invalid(
        "Caption edits are version 1, captions with text and a start before their end, icon scales 0...4, images plain files with a SHA-256,"
          + " a text logo with text and a valid style, safe zones both or neither in 0...40 %")
    }
    return edits
  }

  /// `plan` (read from `planURL`) with the edits saved beside it, if there are any.
  /// A newer flushed recovery file replaces a missing or older edits file.
  public static func applying(beside planURL: URL, to plan: CaptionPlan) throws -> CaptionPlan {
    let name = URL(fileURLWithPath: plan.movie).lastPathComponent
    let movie = planURL.deletingLastPathComponent().appending(path: name)
    guard let edits = try restored(beside: movie) else { return plan }
    return try edits.applied(to: plan)
  }

  /// The edits beside `movie`, or empty when neither file is there.
  public static func load(beside movie: URL) throws -> CaptionEdits {
    try restored(beside: movie) ?? CaptionEdits()
  }

  /// Flushes a recovery copy, then the edits file. A panic after the recovery flush is restored
  /// by the next `applying` or `load`.
  public func store(beside movie: URL) throws {
    let data = try encoded()
    try Self.writeDurable(data, to: Self.fileURL(beside: movie, Self.recoverySuffix))
    try Self.writeDurable(data, to: Self.fileURL(beside: movie, Self.suffix))
  }

  /// Removes the edits and the recovery copy, then flushes the directory.
  public static func remove(beside movie: URL) throws {
    for suffix in [suffix, recoverySuffix] {
      let url = fileURL(beside: movie, suffix)
      if FileManager.default.fileExists(atPath: url.path) {
        try FileManager.default.removeItem(at: url)
      }
    }
    try synchronize(movie.deletingLastPathComponent())
  }

  static func fileURL(beside movie: URL, _ suffix: String) -> URL {
    movie.deletingLastPathComponent().appending(
      path: movie.deletingPathExtension().lastPathComponent + suffix)
  }

  private struct Copy {
    var edits: CaptionEdits
    var modified: Date
  }

  private static func restored(beside movie: URL) throws -> CaptionEdits? {
    let mainURL = fileURL(beside: movie, suffix)
    let recoveryURL = fileURL(beside: movie, recoverySuffix)
    return try choose(
      main: readOutcome(mainURL), recovery: readOutcome(recoveryURL), mainURL: mainURL,
      recoveryURL: recoveryURL)
  }

  private static func choose(
    main: Result<Copy?, Error>, recovery: Result<Copy?, Error>, mainURL: URL, recoveryURL: URL
  ) throws -> CaptionEdits? {
    switch (main, recovery) {
    case (.success(nil), .success(nil)):
      return nil
    case (.success(let saved?), .success(nil)):
      try writeDurable(try saved.edits.encoded(), to: recoveryURL)
      return saved.edits
    case (.success(nil), .success(let kept?)):
      try writeDurable(try kept.edits.encoded(), to: mainURL)
      return kept.edits
    case (.success(let saved?), .success(let kept?)):
      if kept.modified > saved.modified {
        try writeDurable(try kept.edits.encoded(), to: mainURL)
        return kept.edits
      }
      return saved.edits
    case (.failure, .success(let kept?)):
      try writeDurable(try kept.edits.encoded(), to: mainURL)
      return kept.edits
    case (.success(let saved?), .failure):
      return saved.edits
    case (.success(nil), .failure(let error)), (.failure(let error), .success(nil)),
      (.failure(let error), .failure):
      throw error
    }
  }

  private static func readOutcome(_ url: URL) -> Result<Copy?, Error> {
    Result { try readCopy(url) }
  }

  private static func readCopy(_ url: URL) throws -> Copy? {
    guard FileManager.default.fileExists(atPath: url.path) else { return nil }
    let data = try Data(contentsOf: url)
    let values = try url.resourceValues(forKeys: [.contentModificationDateKey])
    guard let modified = values.contentModificationDate else {
      throw CaptionRenderError.invalid("\(url.lastPathComponent) has no modification date")
    }
    return Copy(edits: try decode(data), modified: modified)
  }

  /// Replaces `url` only after the bytes are on the device. The temporary file stays on the same
  /// volume, so a panic cannot leave the new name pointing at data the drive never stored.
  private static func writeDurable(_ data: Data, to url: URL) throws {
    let directory = url.deletingLastPathComponent()
    let temporary = directory.appending(
      path: ".partial-\(UUID().uuidString)-\(url.lastPathComponent)")
    do {
      try data.write(to: temporary, options: .withoutOverwriting)
      let written = try FileHandle(forWritingTo: temporary)
      try flushToDevice(written)
      if FileManager.default.fileExists(atPath: url.path) {
        _ = try FileManager.default.replaceItemAt(url, withItemAt: temporary)
      } else {
        try FileManager.default.moveItem(at: temporary, to: url)
      }
      try synchronize(directory)
    } catch {
      if FileManager.default.fileExists(atPath: temporary.path) {
        try FileManager.default.removeItem(at: temporary)
      }
      throw error
    }
  }

  private static func synchronize(_ directory: URL) throws {
    let descriptor = open(directory.path, O_RDONLY)
    if descriptor < 0 {
      throw CaptionRenderError.invalid("Could not open \(directory.lastPathComponent) to flush it")
    }
    defer { close(descriptor) }
    if fcntl(descriptor, F_FULLFSYNC) == -1 {
      throw CaptionRenderError.invalid("Could not flush \(directory.lastPathComponent)")
    }
  }

  /// `F_FULLFSYNC`, not `fsync`: a panic can drop an external drive's cache after `fsync` returns.
  private static func flushToDevice(_ handle: FileHandle) throws {
    if fcntl(handle.fileDescriptor, F_FULLFSYNC) == -1 {
      throw CaptionRenderError.invalid("Could not flush caption edits to the device")
    }
    try handle.close()
  }

  public func encoded() throws -> Data {
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
    return try encoder.encode(self)
  }

  /// The earlier caption of one speaker ends where a later one starts, so assigning a speaker
  /// does not fail just because that speaker already has a caption there. A caption that would
  /// have no frames left is dropped. Unassigned captions may still overlap.
  static func yieldSameSpeaker(
    _ titles: [MotionCaptionTitle], stackingUnassigned: Bool = true
  ) -> [MotionCaptionTitle] {
    // A plan that stacks unassigned captions (version 2) may hold two at once; a version-1 plan
    // holds one, so an edit that retimes a caption over its neighbour (a split part from an
    // older plan) is trimmed to the neighbour's start instead of failing the whole plan.
    let key = { (title: MotionCaptionTitle) -> String? in
      title.speaker ?? (stackingUnassigned ? nil : "")
    }
    var result: [MotionCaptionTitle] = []
    var ends: [String: Int] = [:]
    for title in titles {
      guard let speaker = key(title) else {
        result.append(title)
        continue
      }
      if let end = ends[speaker], title.startFrame < end,
        let index = result.lastIndex(where: { key($0) == speaker })
      {
        let previous = result[index]
        if title.startFrame > previous.startFrame {
          result[index] = previous.ending(at: title.startFrame)
          ends[speaker] = title.startFrame
        } else {
          result.remove(at: index)
        }
      }
      result.append(title)
      ends[speaker] = max(ends[speaker] ?? 0, title.endFrame)
    }
    return result
  }

  /// `plan` with these edits; titles the edits name but the plan lacks are left as they are.
  public func applied(to plan: CaptionPlan) throws -> CaptionPlan {
    guard !isEmpty else { return plan }
    let speakers = plan.speakers ?? []
    let (safeLeft, safeRight, shift) = safeZone(plan)
    let order = Dictionary(uniqueKeysWithValues: speakers.enumerated().map { ($1.id, $0) })
    let lanes = Dictionary(uniqueKeysWithValues: speakers.map { ($0.id, $0.laneX) })
    let rows = Self.rowYs(plan.titles)
    let place = {
      (
        text: String, x: Double, y: Double, frames: [Int], start: Int, end: Int,
        source: MotionCaptionTitle, speaker: String?
      ) in
      // A caption drawn for another speaker than its source's takes that speaker's look (its
      // keyline), never the other's; one with no titles of its own takes the plan's.
      let look =
        speaker == source.speaker
        ? source.style
        : Self.nearest(plan.titles, speaker: speaker, frame: start).flatMap {
          $0.speaker == speaker ? $0.style : nil
        }
      return MotionCaptionTitle(
        text: text, startFrame: start, endFrame: end,
        x: x + Double(offsetX + (source.alignment == .left ? shift : 0)),
        y: y - Double(offsetY + (speaker.flatMap { order[$0] } ?? 0) * spacing),
        graphemeFrames: typeOn == false ? Array(repeating: start, count: frames.count) : frames,
        style: look, alignment: source.alignment,
        speaker: speaker)
    }
    // A piece keeps its title's place when its speaker stays, else takes the row of that
    // speaker's title nearest in time.
    let piece = { (piece: Piece, title: MotionCaptionTitle?) throws -> MotionCaptionTitle in
      guard
        let source = title.flatMap({ $0.speaker == piece.speaker ? $0 : nil })
          ?? Self.nearest(plan.titles, speaker: piece.speaker, frame: piece.startFrame)
      else { throw CaptionRenderError.invalid("No caption to place \(piece.text) by") }
      let text = Self.wrapped(piece.text, title: source, plan: plan)
      return place(
        text, source.x + Double(piece.dx), source.y - Double(piece.dy),
        Self.retimed(
          text, from: piece.startFrame, to: piece.endFrame, keeping: title,
          pace: Self.pace(plan.titles, own: title, speaker: piece.speaker, frame: piece.startFrame)),
        piece.startFrame, piece.endFrame, source, piece.speaker)
    }
    var keyed: [(key: [Int], title: MotionCaptionTitle)] = []
    for (index, title) in plan.titles.enumerated() {
      let edit = titles.first { $0.matches(title) }
      if edit?.removed == true { continue }
      if let parts = edit?.parts {
        for (part, item) in parts.enumerated() {
          let placed = try piece(item, title)
          keyed.append(([item.startFrame, index, part], placed))
        }
        continue
      }
      var text = title.text
      var speaker = title.speaker
      var x = title.x
      var y = title.y
      if let edit {
        if let newText = edit.newText, !newText.isEmpty {
          text = Self.wrapped(newText, title: title, plan: plan)
        }
        if let newSpeaker = edit.newSpeaker, newSpeaker != speaker, let lane = lanes[newSpeaker] {
          speaker = newSpeaker
          x = lane
          y = rows[newSpeaker] ?? y
        }
        x += Double(edit.dx ?? 0)
        y -= Double(edit.dy ?? 0)
      }
      let frames =
        text == title.text
        ? title.graphemeFrames
        : Self.retimed(
          text, from: title.startFrame, to: title.endFrame, keeping: title,
          pace: Self.pace(plan.titles, own: title, speaker: title.speaker, frame: title.startFrame))
      let placed = place(text, x, y, frames, title.startFrame, title.endFrame, title, speaker)
      keyed.append(([title.startFrame, index, 0], placed))
    }
    for (number, item) in (added ?? []).enumerated() {
      let placed = try piece(item, nil)
      keyed.append(([item.startFrame, plan.titles.count, number], placed))
    }
    let retitled = Self.yieldSameSpeaker(
      keyed.sorted { $0.key.lexicographicallyPrecedes($1.key) }.map(\.title),
      stackingUnassigned: plan.version > 1)
    let moved = plan.speakers?.enumerated().map { index, item in
      CaptionSpeaker(
        id: item.id, name: item.name, colorTop: item.colorTop, colorBottom: item.colorBottom,
        laneX: item.laneX, icon: icons[item.id]?.image ?? item.icon,
        iconSha256: icons[item.id]?.imageSha256 ?? item.iconSha256,
        iconBox: item.iconBox.map { box in
          let icon = icons[item.id] ?? Icon()
          return [
            max(0, box[0] + icon.dx + offsetX + shift),
            max(0, box[1] + icon.dy + offsetY + index * spacing),
            max(1, Int((Double(box[2]) * icon.scale).rounded())),
            max(1, Int((Double(box[3]) * icon.scale).rounded())),
          ]
        }, faceLaneX: item.faceLaneX)
    }
    let edited = CaptionPlan(
      version: plan.version, clock: plan.clock, movie: plan.movie, burned: plan.burned,
      width: plan.width, height: plan.height, rate: plan.rate, frames: plan.frames,
      style: plan.style, titles: retitled, nameplate: plan.nameplate, speakers: moved,
      safeLeft: safeLeft, safeRight: safeRight,
      safeTop: safeTopPercent.map { Int(($0 * Double(plan.height) / 100).rounded()) },
      safeBottom: safeBottomPercent.map { Int(($0 * Double(plan.height) / 100).rounded()) },
      captionRevision: plan.captionRevision,
      logo: logo, label: label, banner: banner, iconsHidden: plan.iconsHidden,
      iconSpans: plan.iconSpans.map { spans in
        Self.spans(
          for: retitled, boxes: Self.boxes(plan: plan, spans: spans),
          rows: CaptionIconSpan.following(spans, from: plan.titles, to: retitled), icons: icons)
      })
    try edited.validate()
    return edited
  }

  /// Each speaker's icon box: the box its plan spans use, else its own `iconBox`.
  static func boxes(plan: CaptionPlan, spans: [CaptionIconSpan]) -> [String: [Int]] {
    var found: [String: [Int]] = [:]
    for speaker in plan.speakers ?? [] {
      if let box = speaker.iconBox { found[speaker.id] = box }
    }
    for span in spans where found[span.speaker] == nil {
      found[span.speaker] = span.box
    }
    return found
  }

  /// One span per run of a speaker's titles that follow on without a gap in the same box, each
  /// in the box that held its title (a speaker's caption rows keep their own icons), else the
  /// speaker's box moved by its icon's edit: an icon shows only while its speaker's captions do,
  /// so an inserted caption gets one and a removed title leaves none behind.
  static func spans(
    for titles: [MotionCaptionTitle], boxes: [String: [Int]], rows: [CaptionIconSpan] = [],
    icons: [String: Icon]
  ) -> [CaptionIconSpan] {
    var result: [CaptionIconSpan] = []
    var open: [String: Int] = [:]
    for title in titles {
      guard
        let speaker = title.speaker,
        let box = rows.first(where: {
          $0.speaker == speaker && ($0.startFrame..<$0.endFrame).contains(title.startFrame)
        })?.box ?? boxes[speaker]
      else { continue }
      let icon = icons[speaker] ?? Icon()
      let placed = [
        max(0, box[0] + icon.dx), max(0, box[1] + icon.dy),
        max(1, Int((Double(box[2]) * icon.scale).rounded())),
        max(1, Int((Double(box[3]) * icon.scale).rounded())),
      ]
      if let index = open[speaker], result[index].endFrame == title.startFrame,
        result[index].box == placed
      {
        result[index] = CaptionIconSpan(
          speaker: speaker, box: placed, startFrame: result[index].startFrame,
          endFrame: title.endFrame)
        continue
      }
      result.append(
        CaptionIconSpan(
          speaker: speaker, box: placed, startFrame: title.startFrame, endFrame: title.endFrame))
      open[speaker] = result.count - 1
    }
    return result
  }

  /// An edited caption broken to the room beside its icon. An edit replaces the plan's wrapped
  /// lines with one string, and drawn as it is that line runs past the safe edge (user,
  /// 2026-12-01). Em advances are counted like `CaptionPlacement.estimatedBlockWidth`, so the
  /// break agrees with the placement arithmetic; a title without an icon keeps its text.
  static func wrapped(_ text: String, title: MotionCaptionTitle, plan: CaptionPlan) -> String {
    guard !text.contains("\n"), let icon = CaptionPlacement.iconBox(of: title, plan: plan)
    else { return text }
    let size = (title.style ?? plan.style).fontSize
    let room =
      Double(plan.width) - Double(plan.safeRight ?? 0)
      - (CaptionPlacement.iconColumn(plan) + Double(icon[2]) + CaptionPlacement.iconGap)
    let columns = max(1, Int(room / (CaptionPlacement.emAdvance * size)))
    guard text.count > columns else { return text }
    return lines(of: text, columns: columns).joined(separator: "\n")
  }

  /// `text` broken into lines of at most `columns` characters, each break at a word boundary
  /// the language's own segmentation gives (morphological analysis), so a break never splits a
  /// word; only a word wider than a whole line is broken by characters (user, 2026-12-01).
  static func lines(of text: String, columns: Int) -> [String] {
    broken(Array(text), columns: columns).map { String($0) }
  }

  /// `characters` grouped into lines of at most `columns`, each break at a word boundary. Every
  /// character is kept exactly once, so a caller can carry a per-character frame along.
  static func broken(_ characters: [Character], columns: Int) -> [[Character]] {
    broken(characters) { $0.count <= columns }
  }

  /// `characters` grouped into lines whose width `fits`, each break at a word boundary; a word
  /// that does not fit a line of its own is broken by characters. Every character is kept once,
  /// and a last line shorter than half a full one borrows the previous line's last word so a
  /// particle does not end up alone (user, 2026-12-01).
  static func broken(_ characters: [Character], fits: ([Character]) -> Bool) -> [[Character]] {
    var lines: [[Character]] = []
    var line: [Character] = []
    for word in words(of: String(characters)).map(Array.init) {
      if fits(line + word) {
        line += word
        continue
      }
      if !line.isEmpty {
        lines.append(line)
        line = []
      }
      if fits(word) {
        line = word
        continue
      }
      var rest = word
      while !rest.isEmpty {
        var take = rest.count
        while take > 1 && !fits(Array(rest.prefix(take))) { take -= 1 }
        lines.append(Array(rest.prefix(take)))
        rest = Array(rest.dropFirst(take))
      }
    }
    if !line.isEmpty { lines.append(line) }
    guard let target = lines.map(\.count).max(), lines.count >= 2 else { return lines }
    while lines.count >= 2, lines[lines.count - 1].count * 2 < target {
      let previous = words(of: String(lines[lines.count - 2])).map(Array.init)
      guard previous.count >= 2, fits(previous[previous.count - 1] + lines[lines.count - 1])
      else { break }
      lines[lines.count - 1] = previous[previous.count - 1] + lines[lines.count - 1]
      lines[lines.count - 2] = previous.dropLast().flatMap { $0 }
    }
    return lines
  }

  /// The words of `text` as the platform segments them, each with the characters before it, so
  /// the words concatenate back to the text.
  static func words(of text: String) -> [String] {
    // A plan of thousands of titles is resolved once per layout, so the tokenizer's answer is
    // kept: rebuilding it every time stalled the viewer's main thread (user, 2026-12-01).
    wordCacheLock.lock()
    let cached = wordCache[text]
    wordCacheLock.unlock()
    if let cached { return cached }
    let found = tokenizedWords(of: text)
    wordCacheLock.lock()
    if wordCache.count >= wordCacheLimit { wordCache.removeAll(keepingCapacity: true) }
    wordCache[text] = found
    wordCacheLock.unlock()
    return found
  }

  private static let wordCacheLock = NSLock()
  nonisolated(unsafe) private static var wordCache: [String: [String]] = [:]
  private static let wordCacheLimit = 8192

  /// Characters a line must not end on: the tokenizer splits `迷っ|て`, and a line that ends
  /// there separates a small kana from the kana it belongs to (user, 2026-12-01).
  private static let unbreakable: Set<Character> = [
    "ぁ", "ぃ", "ぅ", "ぇ", "ぉ", "っ", "ゃ", "ゅ", "ょ", "ゎ", "ゕ", "ゖ", "ー",
    "ァ", "ィ", "ゥ", "ェ", "ォ", "ッ", "ャ", "ュ", "ョ", "ヮ", "ヵ", "ヶ", "〜",
  ]

  private static func tokenizedWords(of text: String) -> [String] {
    let tokenizer = NLTokenizer(unit: .word)
    tokenizer.string = text
    var found: [String] = []
    var index = text.startIndex
    tokenizer.enumerateTokens(in: text.startIndex..<text.endIndex) { range, _ in
      // A token that starts before the text already taken would repeat it, so the words would no
      // longer add up to the text a caller carries frames along with.
      guard range.lowerBound >= index else { return true }
      if index < range.lowerBound { found.append(String(text[index..<range.lowerBound])) }
      found.append(String(text[range]))
      index = range.upperBound
      return true
    }
    if index < text.endIndex { found.append(String(text[index...])) }
    var joined: [String] = []
    for word in found {
      if let last = joined.last, let end = last.last, unbreakable.contains(end) {
        joined[joined.count - 1] = last + word
      } else {
        joined.append(word)
      }
    }
    return joined
  }

  /// The plan's margins in pixels with the edits' percents, and how far the left one moved.
  func safeZone(_ plan: CaptionPlan) -> (left: Int?, right: Int?, shift: Int) {
    guard let leftPercent = safeLeftPercent, let rightPercent = safeRightPercent else {
      return (plan.safeLeft, plan.safeRight, 0)
    }
    let pixels = { (percent: Double) in Int((percent * Double(plan.width) / 100).rounded()) }
    let left = pixels(leftPercent)
    return (left, pixels(rightPercent), plan.safeLeft.map { left - $0 } ?? 0)
  }

  /// The image files these edits draw (replaced icons by speaker id, the logo by
  /// `CaptionSpeakerIcons.logoKey`), read from `folder` by a caller that draws them.
  public var images: [String: String] {
    var found = icons.compactMapValues(\.image)
    if let logo { found[CaptionSpeakerIcons.logoKey] = logo.image }
    return found
  }

  /// Each speaker's usual title y: the one most of their titles have.
  static func rowYs(_ titles: [MotionCaptionTitle]) -> [String: Double] {
    var counts: [String: [Double: Int]] = [:]
    for title in titles {
      guard let speaker = title.speaker else { continue }
      counts[speaker, default: [:]][title.y, default: 0] += 1
    }
    return counts.compactMapValues { $0.max { $0.value < $1.value }?.key }
  }

  /// The title of `speaker` starting nearest `frame` (any title when the speaker has none).
  static func nearest(_ titles: [MotionCaptionTitle], speaker: String?, frame: Int)
    -> MotionCaptionTitle?
  {
    let own = titles.filter { $0.speaker == speaker }
    return (own.isEmpty ? titles : own).min {
      abs($0.startFrame - frame) < abs($1.startFrame - frame)
    }
  }

  /// Frames per grapheme, as a fraction: `own`'s pace (0 when it shows whole at once), else, for
  /// a caption without one, that of the speaker's typing title nearest `frame`, else 0.
  static func pace(
    _ titles: [MotionCaptionTitle], own: MotionCaptionTitle?, speaker: String?, frame: Int
  ) -> (frames: Int, graphemes: Int) {
    let typing = { (title: MotionCaptionTitle) in
      title.graphemeFrames.count >= 2 && title.graphemeFrames.last! > title.graphemeFrames[0]
    }
    let source =
      own.flatMap { $0.graphemeFrames.count >= 2 ? $0 : nil }
      ?? titles.filter { $0.speaker == speaker && typing($0) }
      .min { abs($0.startFrame - frame) < abs($1.startFrame - frame) }
    guard let frames = source?.graphemeFrames else { return (0, 1) }
    return (frames.last! - frames[0], frames.count - 1)
  }

  /// Onsets for `text` shown `start..<end`, kept from `title`'s: a run of its text keeps its
  /// onsets, else its unchanged first and last graphemes do; any other grapheme follows the one
  /// before at `pace` (never past the next kept one). The whole is moved so the first grapheme
  /// shows at `start`, and none after `end`; never spread evenly over the caption.
  static func retimed(
    _ text: String, from start: Int, to end: Int, keeping title: MotionCaptionTitle?,
    pace: (frames: Int, graphemes: Int)
  ) -> [Int] {
    let new = Array(text)
    let old = Array(title?.text ?? "")
    let frames = title?.graphemeFrames ?? []
    var kept = [Int?](repeating: nil, count: new.count)
    if !new.isEmpty, frames.count == old.count {
      if let at = old.count >= new.count
        ? (0...(old.count - new.count)).first(where: { Array(old[$0..<$0 + new.count]) == new })
        : nil
      {
        for index in new.indices { kept[index] = frames[at + index] }
      } else {
        let shorter = min(new.count, old.count)
        var head = 0
        while head < shorter, new[head] == old[head] {
          kept[head] = frames[head]
          head += 1
        }
        var tail = 0
        while tail < shorter - head, new[new.count - 1 - tail] == old[old.count - 1 - tail] {
          kept[new.count - 1 - tail] = frames[old.count - 1 - tail]
          tail += 1
        }
      }
    }
    var onsets: [Int] = []
    var anchor = (index: 0, frame: start)
    for index in new.indices {
      var onset: Int
      if let frame = kept[index] {
        onset = frame
        anchor = (index, frame)
      } else {
        onset = anchor.frame + (index - anchor.index) * pace.frames / pace.graphemes
        if let next = kept[index...].compactMap({ $0 }).first { onset = min(onset, next) }
      }
      onsets.append(max(onset, onsets.last ?? onset))
    }
    let shift = start - (onsets.first ?? start)
    let shifted = onsets.map { $0 + shift }
    // An edit longer than its window at the title's own pace would pile its tail onto the last
    // frame (a second line that never shows); compress the whole run into the window instead.
    guard let first = shifted.first, let last = shifted.last, last > end - 1, end - 1 > first
    else { return shifted.map { min($0, end - 1) } }
    let span = end - 1 - first
    return shifted.map { first + ($0 - first) * span / (last - first) }
  }
}

extension CaptionEdits.Icon {
  var isValid: Bool {
    scale > 0 && scale <= 4 && (image == nil) == (imageSha256 == nil)
      && image.map(CaptionEdits.Logo.isFile) ?? true
      && imageSha256.map(CaptionNameplate.isDigest) ?? true
  }
}
