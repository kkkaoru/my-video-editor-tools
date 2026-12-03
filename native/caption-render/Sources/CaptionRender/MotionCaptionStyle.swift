import Foundation

/// Why a caption could not be drawn.
public enum CaptionRenderError: Error, Equatable, Sendable, CustomStringConvertible {
  /// The input breaks its contract (style, title, plan or nameplate).
  case invalid(String)
  /// A system resource (font, bitmap context, file) could not be provided.
  case unavailable(String)

  /// Worded as ProAppsCore's errors, so `caption-alpha-render` reports read the same.
  public var description: String {
    switch self {
    case .invalid(let reason): "Invalid request: \(reason)"
    case .unavailable(let reason): "Unavailable: \(reason)"
    }
  }
}

/// An sRGB-intent colour parsed from `#RRGGBB`, components in [0, 1].
struct CaptionRGB: Equatable, Sendable {
  let red: Double
  let green: Double
  let blue: Double

  init?(hex: String) {
    let digits = Array(hex.utf8)
    guard digits.count == 7, digits[0] == UInt8(ascii: "#"),
      let value = UInt32(String(hex.dropFirst()), radix: 16)
    else { return nil }
    red = Double((value >> 16) & 0xFF) / 255
    green = Double((value >> 8) & 0xFF) / 255
    blue = Double(value & 0xFF) / 255
  }
}

/// Caption style 20 as Motion renders its finished three-object titles, in output pixels.
/// Motion grows an outline by an axis-aligned square of the outline's width, not a disc: the
/// band is that wide beside horizontal and vertical edges and √2 times as wide across
/// diagonal ones, convex corners stay square and holes shrink into diamonds (measured on
/// Motion renders of 〇, 口, ◆, ＼ and ／).
public struct MotionCaptionStyle: Codable, Equatable, Sendable {
  public let fontName: String
  public let fontSize: Double
  /// Growth of the face beyond CoreText's outline.
  public let faceGrow: Double
  /// Black keyline, white band and outer black rim growth beyond the outline.
  public let keyline: Double
  public let whiteBorder: Double
  public let rim: Double
  /// The rim object's shadow is cast by the glyphs alone: Gaussian, then moved down.
  public let shadowOpacity: Double
  public let shadowOffsetY: Double
  public let shadowSigma: Double
  /// sRGB intent of the gradient's two colours (#RRGGBB).
  public let gradientTop: String
  public let gradientBottom: String
  /// Gradient stops as fractions of each line's text box (ascent + descent), from its top.
  public let topLocation: Double
  public let bottomLocation: Double
  /// Motion writes linear light with this pure power law into its BT.709-tagged output.
  public let outputGamma: Double
  /// `#RRGGBB` of the inner outline (the white band) and the outer one (the rim); nil is style
  /// 20's white and black. Optional plan keys, written only when set (a text logo's own).
  public let whiteBorderColor: String?
  public let rimColor: String?
  /// How far the gradient eases between its stops: 1 is Motion's smootherstep, 0 a straight
  /// blend. Not a plan key: only the Viewer's fill changes it (`CaptionFill.smoothness`).
  public private(set) var smoothness = 1.0

  enum CodingKeys: String, CodingKey {
    case fontName, fontSize, faceGrow, keyline, whiteBorder, rim, shadowOpacity, shadowOffsetY,
      shadowSigma, gradientTop, gradientBottom, topLocation, bottomLocation, outputGamma,
      whiteBorderColor, rimColor
  }

  public init(
    fontName: String, fontSize: Double, faceGrow: Double, keyline: Double, whiteBorder: Double,
    rim: Double, shadowOpacity: Double, shadowOffsetY: Double, shadowSigma: Double,
    gradientTop: String, gradientBottom: String, topLocation: Double, bottomLocation: Double,
    outputGamma: Double, whiteBorderColor: String? = nil, rimColor: String? = nil
  ) {
    self.fontName = fontName
    self.fontSize = fontSize
    self.faceGrow = faceGrow
    self.keyline = keyline
    self.whiteBorder = whiteBorder
    self.rim = rim
    self.shadowOpacity = shadowOpacity
    self.shadowOffsetY = shadowOffsetY
    self.shadowSigma = shadowSigma
    self.gradientTop = gradientTop
    self.gradientBottom = gradientBottom
    self.topLocation = topLocation
    self.bottomLocation = bottomLocation
    self.outputGamma = outputGamma
    self.whiteBorderColor = whiteBorderColor
    self.rimColor = rimColor
  }

  /// Throws `CaptionRenderError.invalid` unless the lengths are finite and non-negative, the
  /// outlines nest (face ≤ keyline ≤ white band ≤ rim), the stops are ordered fractions, the
  /// smoothness is a fraction and both colours are `#RRGGBB`. The message names the rule that
  /// broke: one opaque message hid a placement failure that left every caption at its raw
  /// plan coordinate (measured 2026-12-01).
  public func validate() throws {
    let lengths = [
      fontSize, faceGrow, keyline, whiteBorder, rim, shadowOffsetY, shadowSigma, outputGamma,
    ]
    func reject(_ reason: String) -> CaptionRenderError {
      .invalid("Invalid Motion caption style: \(reason)")
    }
    guard lengths.allSatisfy({ $0.isFinite && $0 >= 0 })
    else { throw reject("a length is not a finite non-negative number") }
    guard fontSize > 0 else { throw reject("fontSize is not positive") }
    guard outputGamma > 0 else { throw reject("outputGamma is not positive") }
    guard faceGrow <= keyline else { throw reject("the face grows past its keyline") }
    guard keyline <= whiteBorder else { throw reject("the keyline is wider than the white band") }
    guard whiteBorder <= rim else { throw reject("the white band is wider than the rim") }
    guard (0...1).contains(shadowOpacity) else { throw reject("shadowOpacity is not a fraction") }
    guard (0...1).contains(topLocation) else { throw reject("the top stop is not a fraction") }
    guard (topLocation...1).contains(bottomLocation)
    else { throw reject("the gradient's stops are out of order") }
    guard (0...1).contains(smoothness) else { throw reject("the smoothness is not a fraction") }
    guard CaptionRGB(hex: gradientTop) != nil, CaptionRGB(hex: gradientBottom) != nil,
      [whiteBorderColor, rimColor].allSatisfy({ $0.map { CaptionRGB(hex: $0) != nil } ?? true })
    else { throw reject("a colour is not #RRGGBB") }
  }

  /// This style with one plan key (`CodingKeys`) set to `value`; nil unless that is a valid style.
  public func replacing(_ key: String, with value: Any) -> MotionCaptionStyle? {
    replacing([key: value])
  }

  /// This style with several plan keys set at once (outlines that must stay nested move
  /// together); nil unless every key is a plan key and the result is a valid style.
  public func replacing(_ changes: [String: Any]) -> MotionCaptionStyle? {
    guard
      var object = (try? JSONSerialization.jsonObject(with: JSONEncoder().encode(self)))
        as? [String: Any], changes.keys.allSatisfy({ CodingKeys(rawValue: $0) != nil })
    else { return nil }
    object.merge(changes) { $1 }
    guard let data = try? JSONSerialization.data(withJSONObject: object),
      var style = try? JSONDecoder().decode(MotionCaptionStyle.self, from: data)
    else { return nil }
    style.smoothness = smoothness
    return (try? style.validate()) == nil ? nil : style
  }

  /// This style with the face grown to `weight` (pixels beyond the glyph outline), every outline
  /// beyond it moved by the same amount so their widths stay; nil when `weight` is negative.
  public func weighted(_ weight: Double) -> MotionCaptionStyle? {
    let change = weight - faceGrow
    return replacing([
      "faceGrow": weight, "keyline": keyline + change, "whiteBorder": whiteBorder + change,
      "rim": rim + change,
    ])
  }

  /// This style with the Viewer's fill colours, stops and smoothness; validated like any style.
  public func applying(_ fill: CaptionFill) throws -> MotionCaptionStyle {
    var style = MotionCaptionStyle(
      fontName: fontName, fontSize: fontSize, faceGrow: faceGrow, keyline: keyline,
      whiteBorder: whiteBorder, rim: rim, shadowOpacity: shadowOpacity,
      shadowOffsetY: shadowOffsetY, shadowSigma: shadowSigma, gradientTop: fill.top,
      // A gradient between two equal stops is the single fill, drawn by the same code path.
      gradientBottom: fill.gradient ? fill.bottom : fill.top,
      topLocation: fill.topLocation ?? topLocation,
      bottomLocation: fill.bottomLocation ?? bottomLocation, outputGamma: outputGamma,
      whiteBorderColor: fill.border ?? whiteBorderColor, rimColor: rimColor)
    style.smoothness = fill.smoothness ?? smoothness
    try style.validate()
    return style
  }

  /// Scales font size, outlines, and shadow metrics proportionally for a scaled output canvas.
  public func scaled(by factor: Double) -> MotionCaptionStyle {
    var copy = MotionCaptionStyle(
      fontName: fontName, fontSize: fontSize * factor, faceGrow: faceGrow * factor,
      keyline: keyline * factor, whiteBorder: whiteBorder * factor, rim: rim * factor,
      shadowOpacity: shadowOpacity, shadowOffsetY: shadowOffsetY * factor,
      shadowSigma: shadowSigma * factor, gradientTop: gradientTop,
      gradientBottom: gradientBottom, topLocation: topLocation,
      bottomLocation: bottomLocation, outputGamma: outputGamma,
      whiteBorderColor: whiteBorderColor, rimColor: rimColor)
    copy.smoothness = smoothness
    return copy
  }
}

/// The Viewer's choice of caption face colours (sRGB intent, `#RRGGBB`): the top and bottom
/// gradient stops, or, with `gradient` off, a single fill in the **top** colour (`bottom` is
/// kept but unused, so switching the gradient back on restores it). The stops' places
/// (fractions of each line's box from its top), the smoothness and the border band's colour
/// (`border`, the style's `whiteBorderColor`) replace the style's; nil keeps them.
public struct CaptionFill: Codable, Equatable, Sendable {
  public let top: String
  public let bottom: String
  public let gradient: Bool
  public let topLocation: Double?
  public let bottomLocation: Double?
  public let smoothness: Double?
  public let border: String?

  public init(
    top: String, bottom: String, gradient: Bool, topLocation: Double? = nil,
    bottomLocation: Double? = nil, smoothness: Double? = nil, border: String? = nil
  ) {
    self.top = top
    self.bottom = bottom
    self.gradient = gradient
    self.topLocation = topLocation
    self.bottomLocation = bottomLocation
    self.smoothness = smoothness
    self.border = border
  }
}

/// The Viewer's choice of caption shadow (sRGB intent, `#RRGGBB`): the shadow's colour and,
/// optionally, how far below the glyphs it falls, its Gaussian blur (standard deviation) and
/// its opacity. Omitted values keep the style's; opacity 0 draws no shadow.
public struct CaptionShadow: Codable, Equatable, Sendable {
  public let colour: String
  public let offsetY: Double?
  public let sigma: Double?
  public let opacity: Double?

  public init(
    colour: String = "#000000", offsetY: Double? = nil, sigma: Double? = nil,
    opacity: Double? = nil
  ) {
    self.colour = colour
    self.offsetY = offsetY
    self.sigma = sigma
    self.opacity = opacity
  }

  /// Throws `CaptionRenderError.invalid` unless the colour is `#RRGGBB`, every given length is
  /// finite and non-negative, and the opacity is a fraction.
  public func validate() throws {
    let lengths = [offsetY, sigma].compactMap { $0 }
    guard CaptionRGB(hex: colour) != nil,
      lengths.allSatisfy({ $0.isFinite && $0 >= 0 }),
      opacity.map({ $0.isFinite && (0...1).contains($0) }) ?? true
    else { throw CaptionRenderError.invalid("Invalid caption shadow") }
  }

  /// Scales pixel lengths proportionally for a scaled output canvas.
  public func scaled(by factor: Double) -> CaptionShadow {
    CaptionShadow(
      colour: colour, offsetY: offsetY.map { $0 * factor }, sigma: sigma.map { $0 * factor },
      opacity: opacity)
  }
}

/// Motion's paragraph alignment of a title's lines.
public enum MotionCaptionAlignment: String, Codable, Equatable, Sendable {
  /// Every line starts at the title's position.
  case left
}

/// One revealing title: its final text, frames [startFrame, endFrame) and the frame each
/// grapheme (line breaks included) appears on, as `replay.motion_reveal_stages` records them.
/// The position is Motion's: the first line's baseline centre (its start when left-aligned),
/// origin at the canvas centre, y up.
public struct MotionCaptionTitle: Codable, Equatable, Sendable {
  public let text: String
  public let startFrame: Int
  public let endFrame: Int
  public let x: Double
  public let y: Double
  public let graphemeFrames: [Int]
  /// This title's own style when it differs from the part's (a title edited in Motion).
  public let style: MotionCaptionStyle?
  /// Left-aligned lines; nil centres each line on the position (the template's default).
  public let alignment: MotionCaptionAlignment?
  /// Who speaks the title (caption plans only); never affects drawing.
  public let speaker: String?

  public init(
    text: String, startFrame: Int, endFrame: Int, x: Double, y: Double, graphemeFrames: [Int],
    style: MotionCaptionStyle? = nil, alignment: MotionCaptionAlignment? = nil,
    speaker: String? = nil
  ) {
    self.text = text
    self.startFrame = startFrame
    self.endFrame = endFrame
    self.x = x
    self.y = y
    self.graphemeFrames = graphemeFrames
    self.style = style
    self.alignment = alignment
    self.speaker = speaker
  }

  /// This title ending at `end`, its onsets kept inside the shorter span.
  public func ending(at end: Int) -> MotionCaptionTitle {
    let end = max(startFrame + 1, end)
    return MotionCaptionTitle(
      text: text, startFrame: startFrame, endFrame: end, x: x, y: y,
      graphemeFrames: graphemeFrames.map { min(max($0, startFrame), end - 1) },
      style: style, alignment: alignment, speaker: speaker)
  }

  /// This title at another position (Motion's: first baseline, canvas centre origin, y up),
  /// for a placement that overrides the plan's.
  public func moved(x: Double, y: Double) -> MotionCaptionTitle {
    MotionCaptionTitle(
      text: text, startFrame: startFrame, endFrame: endFrame, x: x, y: y,
      graphemeFrames: graphemeFrames, style: style, alignment: alignment, speaker: speaker)
  }

  /// This title drawn in another style: a placement that had to shrink it to fit its room.
  public func styled(_ style: MotionCaptionStyle) -> MotionCaptionTitle {
    MotionCaptionTitle(
      text: text, startFrame: startFrame, endFrame: endFrame, x: x, y: y,
      graphemeFrames: graphemeFrames, style: style, alignment: alignment, speaker: speaker)
  }

  /// Scales coordinates and per-title style proportionally for a scaled output canvas.
  public func scaled(by factor: Double) -> MotionCaptionTitle {
    MotionCaptionTitle(
      text: text, startFrame: startFrame, endFrame: endFrame, x: x * factor, y: y * factor,
      graphemeFrames: graphemeFrames, style: style?.scaled(by: factor), alignment: alignment,
      speaker: speaker)
  }

  /// Graphemes shown on `frame`: Type On End shows each from its onset frame onward; the movie's
  /// first frame (its thumbnail) shows each title on it whole (user, 2026-11-12). The whole line
  /// is up for the title's last third however late its onsets land: a plan that types the tail in
  /// during the final frames shows a short title half-written, or — on a viewer that skips a
  /// frame — never complete (user, 2026-12-02).
  public func visible(at frame: Int) -> Int {
    guard (startFrame..<endFrame).contains(frame) else { return 0 }
    guard frame > 0 else { return graphemeFrames.count }
    let wholeFrom = endFrame - max(4, (endFrame - startFrame) / 3)
    return graphemeFrames.count { min($0, wholeFrom) <= frame }
  }

  /// Throws `CaptionRenderError.invalid` unless the text is non-empty, the frames are ordered
  /// within the title and there is one onset per grapheme.
  public func validate() throws {
    guard !text.isEmpty, startFrame >= 0, startFrame < endFrame,
      graphemeFrames.count == text.count,
      graphemeFrames.allSatisfy({ (startFrame..<endFrame).contains($0) }),
      zip(graphemeFrames, graphemeFrames.dropFirst()).allSatisfy({ $0 <= $1 }),
      x.isFinite, y.isFinite
    else { throw CaptionRenderError.invalid("Invalid Motion caption title") }
  }
}
