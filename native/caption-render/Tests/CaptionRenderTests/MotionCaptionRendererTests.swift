import CoreGraphics
import Foundation
import Testing

@testable import CaptionRender

struct MotionCaptionRendererTests {
  static let style = MotionCaptionStyle(
    fontName: "HiraginoSans-W6", fontSize: 60, faceGrow: 0.3, keyline: 1.4, whiteBorder: 6,
    rim: 8, shadowOpacity: 0.7, shadowOffsetY: 6, shadowSigma: 2, gradientTop: "#97D8F7",
    gradientBottom: "#2FB0EE", topLocation: 0.27, bottomLocation: 0.39, outputGamma: 1.961)
  static let title = MotionCaptionTitle(
    text: "口I\n日", startFrame: 2, endFrame: 10, x: 0, y: 0, graphemeFrames: [2, 4, 4, 6])

  static func renderer(
    _ title: MotionCaptionTitle = title, style: MotionCaptionStyle = style,
    shadow: CaptionShadow? = nil
  ) throws -> MotionCaptionRenderer {
    try MotionCaptionRenderer(
      title, style: style, canvasWidth: 320, canvasHeight: 320, shadow: shadow)
  }

  static func opaque(_ bitmap: MotionCaptionBitmap) -> Int {
    stride(from: 3, to: bitmap.rgba.count, by: 4).count { bitmap.rgba[$0] == 255 }
  }

  static func pixels(_ bitmap: MotionCaptionBitmap) -> [[UInt8]] {
    stride(from: 0, to: bitmap.rgba.count, by: 4).map { Array(bitmap.rgba[$0..<($0 + 4)]) }
  }

  @Test func typeOnShowsEachGraphemeFromItsOnsetFrame() {
    #expect((0..<12).map(Self.title.visible(at:)) == [0, 0, 1, 1, 3, 3, 4, 4, 4, 4, 0, 0])
  }

  @Test func theMoviesFirstFrameShowsATitleWhole() {
    let title = MotionCaptionTitle(
      text: "あいう", startFrame: 0, endFrame: 9, x: 0, y: 0, graphemeFrames: [0, 3, 6])
    #expect((0..<4).map(title.visible(at:)) == [3, 1, 1, 2])
  }

  @Test func aShortTitleIsWholeBeforeItGoes() {
    // 2026-11-28's plan typed a 1.1 s title in on its last frames, so the Viewer showed only its
    // head and the burned export its whole line for a single frame (user, 2026-12-02).
    let title = MotionCaptionTitle(
      text: "あいうえお", startFrame: 100, endFrame: 134, x: 0, y: 0,
      graphemeFrames: [100, 114, 116, 117, 133])
    let wholeFrom = 134 - max(4, 34 / 3)
    #expect(title.visible(at: wholeFrom) == 5)
    #expect(title.visible(at: wholeFrom - 1) == 4)
    #expect(title.visible(at: 133) == 5)
  }

  @Test func refusesTitlesWhoseOnsetsDoNotMatchTheirGraphemes() {
    let short = MotionCaptionTitle(
      text: "口I", startFrame: 0, endFrame: 4, x: 0, y: 0, graphemeFrames: [0])
    let late = MotionCaptionTitle(
      text: "口", startFrame: 0, endFrame: 4, x: 0, y: 0, graphemeFrames: [4])
    #expect(throws: CaptionRenderError.invalid("Invalid Motion caption title")) {
      try Self.renderer(short)
    }
    #expect(throws: CaptionRenderError.self) { try Self.renderer(late) }
  }

  @Test func refusesOutlinesThatDoNotNest() {
    let style = MotionCaptionStyle(
      fontName: "HiraginoSans-W6", fontSize: 60, faceGrow: 0, keyline: 7, whiteBorder: 6,
      rim: 8, shadowOpacity: 0.7, shadowOffsetY: 6, shadowSigma: 2, gradientTop: "#97D8F7",
      gradientBottom: "#2FB0EE", topLocation: 0.27, bottomLocation: 0.39, outputGamma: 1.961)
    #expect(throws: CaptionRenderError.invalid("Invalid Motion caption style: the keyline is wider than the white band")) {
      try Self.renderer(style: style)
    }
  }

  @Test func drawsTheOutlinesInTheStylesOwnColours() throws {
    let style = try #require(
      Self.style.replacing(["whiteBorderColor": "#FF0000", "rimColor": "#0000FF"]))
    let pixels = Self.pixels(try Self.renderer(style: style).bitmap(visible: 4))
    #expect(pixels.contains([255, 0, 0, 255]))  // the inner outline
    #expect(pixels.contains([0, 0, 255, 255]))  // the outer one
    #expect(!pixels.contains([255, 255, 255, 255]))
    #expect(Self.style.replacing("rimColor", with: "blue") == nil)
    let encoded = String(decoding: try JSONEncoder().encode(Self.style), as: UTF8.self)
    #expect(!encoded.contains("Color"))  // unset, so a plan's style keeps its 14 keys
  }

  @Test func replacesOneKeyOnlyWhenTheStyleStaysValid() throws {
    let white = try #require(Self.style.replacing("whiteBorder", with: 2.0))
    #expect(white.whiteBorder == 2 && white.rim == 8 && white.gradientTop == "#97D8F7")
    #expect(Self.style.replacing("gradientTop", with: "#112233")?.gradientTop == "#112233")
    #expect(Self.style.replacing("whiteBorder", with: 9.0) == nil)  // past the rim
    #expect(Self.style.replacing("gradientTop", with: "blue") == nil)
    #expect(Self.style.replacing("smoothness", with: 0.5) == nil)  // not a plan key
    #expect(Self.style.replacing("rimColor", with: "#00FF00")?.rimColor == "#00FF00")
  }

  @Test func aHeavierFaceMovesEveryOutlineWithIt() throws {
    let heavy = try #require(Self.style.weighted(2.5))
    #expect(
      [heavy.faceGrow, heavy.keyline, heavy.whiteBorder, heavy.rim] == [2.5, 3.6, 8.2, 10.2])
    #expect(Self.style.weighted(-1) == nil)
  }

  @Test func refusesAFontThatIsNotInstalled() {
    let style = MotionCaptionStyle(
      fontName: "NoSuchFont-Synthetic", fontSize: 60, faceGrow: 0, keyline: 1, whiteBorder: 6,
      rim: 8, shadowOpacity: 0.7, shadowOffsetY: 6, shadowSigma: 2, gradientTop: "#97D8F7",
      gradientBottom: "#2FB0EE", topLocation: 0.27, bottomLocation: 0.39, outputGamma: 1.961)
    #expect(
      throws: CaptionRenderError.invalid("Caption font is not installed: NoSuchFont-Synthetic")
    ) {
      try Self.renderer(style: style)
    }
  }

  @Test func refusesATitleThatDrawsNoGlyphs() {
    let blank = MotionCaptionTitle(
      text: " ", startFrame: 0, endFrame: 4, x: 0, y: 0, graphemeFrames: [0])
    #expect(throws: CaptionRenderError.invalid("Caption title draws no glyphs")) {
      try Self.renderer(blank)
    }
  }

  @Test func leftAlignedLinesStartAtThePositionWhereCentredOnesStraddleIt() throws {
    let left = MotionCaptionTitle(
      text: "口I\n日", startFrame: 2, endFrame: 10, x: 0, y: 0, graphemeFrames: [2, 4, 4, 6],
      alignment: .left)
    let started = try Self.renderer(left).bitmap(visible: 4)
    let centred = try Self.renderer().bitmap(visible: 4)
    // The outline and shadow reach a few pixels left of the first glyph's start at x 160.
    #expect((150..<160).contains(started.originX))
    #expect(centred.originX < 150)
    #expect((started.originY, started.height) == (centred.originY, centred.height))
  }

  @Test func revealsGlyphsInTheirFinalLayout() throws {
    let renderer = try Self.renderer()
    let none = try renderer.bitmap(visible: 0)
    let first = try renderer.bitmap(visible: 1)
    let all = try renderer.bitmap(visible: 4)
    #expect(none.rgba.allSatisfy { $0 == 0 })
    #expect(Self.opaque(first) > 0)
    #expect(Self.opaque(all) > Self.opaque(first))
    // Every pixel the first glyph covers is covered once the whole title shows.
    let kept = stride(from: 3, to: first.rgba.count, by: 4).allSatisfy {
      first.rgba[$0] < 255 || all.rgba[$0] == 255
    }
    #expect(kept)
    #expect((all.originX, all.originY) == (first.originX, first.originY))
  }

  @Test func drawsTheWhiteBandBlackOutlinesAndTheEncodedFill() throws {
    let pixels = Self.pixels(try Self.renderer().bitmap(visible: 4))
    #expect(pixels.contains([255, 255, 255, 255]))
    #expect(pixels.contains([0, 0, 0, 255]))
    // #2FB0EE in linear light encoded with gamma 1.961, as Motion writes it.
    #expect(pixels.contains([41, 166, 235, 255]))
    #expect(pixels.contains([140, 210, 246, 255]))
  }

  @Test func drawsTheViewersShadowInItsColourAndLeavesNoneWhenHidden() throws {
    let yellow = try Self.renderer(
      shadow: CaptionShadow(colour: "#FFFF00", offsetY: 24, sigma: 0, opacity: 1)
    ).bitmap(visible: 4)
    #expect(Self.pixels(yellow).contains([255, 255, 0, 255]))
    let hidden = try Self.renderer(shadow: CaptionShadow(opacity: 0)).bitmap(visible: 4)
    #expect(hidden.height < yellow.height)
    #expect(!Self.pixels(hidden).contains([255, 255, 0, 255]))
    // A shadow colour alone keeps the style's offset, blur and opacity.
    let recoloured = try Self.renderer(shadow: CaptionShadow(colour: "#FF0000"))
      .bitmap(visible: 4)
    let plain = try Self.renderer().bitmap(visible: 4)
    #expect((recoloured.width, recoloured.height) == (plain.width, plain.height))
    #expect(Self.pixels(recoloured) != Self.pixels(plain))
    #expect(Self.pixels(recoloured).contains { $0[3] > 0 && $0[0] > $0[1] })
  }

  @Test func theShadowsColourStaysBehindTheBlackRim() throws {
    let style = MotionCaptionStyle(
      fontName: "HiraginoSans-W6", fontSize: 60, faceGrow: 0, keyline: 1, whiteBorder: 4,
      rim: 12, shadowOpacity: 1, shadowOffsetY: 6, shadowSigma: 0, gradientTop: "#97D8F7",
      gradientBottom: "#2FB0EE", topLocation: 0.27, bottomLocation: 0.39, outputGamma: 1.961)
    let renderer = try Self.renderer(
      style: style, shadow: CaptionShadow(colour: "#FF0000", offsetY: 6, sigma: 0, opacity: 1))
    let bitmap = try renderer.bitmap(visible: 4)
    let path = CGMutablePath()
    for glyph in renderer.glyphs where glyph.grapheme < 4 { path.addPath(glyph.path) }
    let coverage = try renderer.coverage(path)
    let rim = renderer.grown(coverage, by: style.rim)
    let white = renderer.grown(coverage, by: style.whiteBorder)
    let shadow = renderer.shadowed(coverage)
    let pixels = Self.pixels(bitmap)
    // A pixel only the rim and the shadow cover: rim's black wins over the shadow's colour.
    let overlapped = try #require(
      (0..<rim.count).first { rim[$0] == 1 && white[$0] == 0 && shadow[$0] == 1 })
    #expect(pixels[overlapped] == [0, 0, 0, 255])
  }

  @Test func refusesInvalidShadowOverrides() throws {
    #expect(throws: Never.self) { try CaptionShadow().validate() }
    for bad in [
      CaptionShadow(colour: "yellow"), CaptionShadow(colour: "#12345"),
      CaptionShadow(offsetY: -1), CaptionShadow(sigma: -1), CaptionShadow(opacity: 1.5),
      CaptionShadow(opacity: .nan),
    ] {
      #expect(throws: CaptionRenderError.invalid("Invalid caption shadow")) {
        try bad.validate()
      }
    }
    #expect(
      throws: CaptionRenderError.invalid("Invalid caption shadow")
    ) {
      try Self.renderer(shadow: CaptionShadow(opacity: 2))
    }
  }

  @Test func growsCoverageByASquare() throws {
    let renderer = try Self.renderer()
    var dot = [Float](repeating: 0, count: renderer.width * renderer.height)
    let centre = (renderer.height / 2) * renderer.width + renderer.width / 2
    dot[centre] = 1
    let grown = renderer.grown(dot, by: 2.5)
    #expect(grown.count { $0 == 1 } == 25)
    #expect(grown.count { $0 == 0.5 } == 20)
    #expect(grown.count { $0 == 0.25 } == 4)
    #expect(renderer.grown(dot, by: 0) == dot)
    #expect(renderer.grown(dot, by: 2).count { $0 == 1 } == 25)
  }

  @Test func easesTheGradientBetweenItsStopsInEachLineBox() throws {
    let renderer = try Self.renderer()
    let top = renderer.gradient(at: renderer.boxTop + 0.1 * renderer.boxHeight)
    let bottom = renderer.gradient(at: renderer.boxTop + 0.9 * renderer.boxHeight)
    let nextLine = renderer.gradient(at: renderer.boxTop + 1.9 * renderer.boxHeight)
    let above = renderer.gradient(at: renderer.boxTop - 0.9 * renderer.boxHeight)
    #expect(bottom == nextLine)
    #expect(top == above)
    #expect(Int((renderer.encode(bottom.0) * 255).rounded()) == 41)
    #expect(Int((renderer.encode(top.0) * 255).rounded()) == 140)
  }

  @Test func holdsTheTopColourWhenTheStopsCoincide() throws {
    let style = MotionCaptionStyle(
      fontName: "HiraginoSans-W6", fontSize: 60, faceGrow: 0.3, keyline: 1.4, whiteBorder: 6,
      rim: 8, shadowOpacity: 0.7, shadowOffsetY: 6, shadowSigma: 2, gradientTop: "#97D8F7",
      gradientBottom: "#2FB0EE", topLocation: 0.5, bottomLocation: 0.5, outputGamma: 1.961)
    let renderer = try Self.renderer(style: style)
    #expect(
      Int((renderer.encode(renderer.gradient(at: renderer.boxTop + 1).0) * 255).rounded()) == 140)
  }

  @Test func bendsTheEasingTowardsAStraightBlendWithTheViewersSmoothness() throws {
    let quarter = { (smoothness: Double?) throws -> Double in
      let style = try Self.style.applying(
        CaptionFill(
          top: "#97D8F7", bottom: "#2FB0EE", gradient: true, topLocation: 0, bottomLocation: 1,
          smoothness: smoothness))
      let renderer = try Self.renderer(style: style)
      return Double(renderer.gradient(at: renderer.boxTop + 0.25 * renderer.boxHeight).0)
    }
    #expect(abs(try quarter(0) - 0.2051) < 0.0001)
    #expect(abs(try quarter(0.5) - 0.2331) < 0.0001)
    #expect(abs(try quarter(nil) - 0.2632) < 0.0001)
  }

  @Test func appliesTheViewersStopsAndRefusesUnorderedOnes() throws {
    let moved = try Self.style.applying(
      CaptionFill(
        top: "#FFFFFF", bottom: "#000000", gradient: true, topLocation: 0.1, bottomLocation: 0.8,
        smoothness: 0.5))
    #expect(moved.topLocation == 0.1)
    #expect(moved.bottomLocation == 0.8)
    #expect(moved.smoothness == 0.5)
    let kept = try Self.style.applying(
      CaptionFill(top: "#FFFFFF", bottom: "#000000", gradient: true))
    #expect(kept.topLocation == 0.27)
    #expect(kept.smoothness == 1)
    #expect(throws: CaptionRenderError.invalid("Invalid Motion caption style: the gradient's stops are out of order")) {
      try Self.style.applying(
        CaptionFill(
          top: "#FFFFFF", bottom: "#000000", gradient: true, topLocation: 0.8, bottomLocation: 0.1))
    }
    #expect(throws: CaptionRenderError.invalid("Invalid Motion caption style: the smoothness is not a fraction")) {
      try Self.style.applying(
        CaptionFill(top: "#FFFFFF", bottom: "#000000", gradient: true, smoothness: 1.5))
    }
  }

  @Test func smoothnessIsNeverWrittenAsAPlanKey() throws {
    let softened = try Self.style.applying(
      CaptionFill(top: "#97D8F7", bottom: "#2FB0EE", gradient: true, smoothness: 0.25))
    let data = try JSONEncoder().encode(softened)
    let object = try #require(try JSONSerialization.jsonObject(with: data) as? [String: Any])
    #expect(
      object.keys.sorted() == [
        "bottomLocation", "faceGrow", "fontName", "fontSize", "gradientBottom", "gradientTop",
        "keyline", "outputGamma", "rim", "shadowOffsetY", "shadowOpacity", "shadowSigma",
        "topLocation", "whiteBorder",
      ])
    #expect(try JSONDecoder().decode(MotionCaptionStyle.self, from: data).smoothness == 1)
  }

  @Test func imagesAreStraightAlphaTaggedBT709WithTheBitmapBytes() throws {
    let bitmap = try Self.renderer().bitmap(visible: 4)
    let image = try bitmap.image()
    #expect((image.width, image.height) == (bitmap.width, bitmap.height))
    #expect(image.alphaInfo == .last)
    #expect(image.colorSpace == MotionCaptionBitmap.videoColorSpace)
    let data = try #require(image.dataProvider?.data as Data?)
    #expect([UInt8](data) == bitmap.rgba)
    #expect(
      bitmap.rect
        == CGRect(x: bitmap.originX, y: bitmap.originY, width: bitmap.width, height: bitmap.height))
  }

  @Test func videoColorSpaceDecodesCodeValuesWithThePowerLawVideoUses() throws {
    let space = try #require(MotionCaptionBitmap.videoColorSpace)
    let linear = try #require(CGColorSpace(name: CGColorSpace.extendedLinearSRGB))
    let grey = try #require(CGColor(colorSpace: space, components: [0.5, 0.5, 0.5, 1]))
    let decoded = try #require(
      grey.converted(to: linear, intent: .relativeColorimetric, options: nil)?.components)
    // 0.5^1.961 = 0.2569; BT.1886 (gamma 2.4, CGColorSpace.itur_709) would give 0.1895.
    #expect(abs(decoded[1] - 0.2569) < 0.001)
  }

  @Test func describesErrorsAsProAppsCoreDoes() {
    #expect("\(CaptionRenderError.invalid("a"))" == "Invalid request: a")
    #expect("\(CaptionRenderError.unavailable("b"))" == "Unavailable: b")
  }

  @Test func refusesAnImageLargerThanItsBytes() {
    #expect(throws: CaptionRenderError.unavailable("Cannot make a caption image")) {
      try MotionCaptionBitmap.image([0, 0, 0, 0], width: 2, height: 2)
    }
  }
}
