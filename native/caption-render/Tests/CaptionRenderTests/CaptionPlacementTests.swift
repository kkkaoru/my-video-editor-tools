import CoreGraphics
import Foundation
import Testing

@testable import CaptionRender

/// The shared expected results of `docs/caption-plan.md` "Caption position".
struct PlacementFixture: Decodable {
  struct Title: Decodable {
    let x: Double
    let y: Double
    let basis: CaptionPlacement.Basis
  }

  struct Case: Decodable {
    let name: String
    let layout: CaptionLayout
    let titles: [Title]
  }

  let tolerance: Double
  let cases: [Case]

  static let directory = CaptionPlanTests.fixture.deletingLastPathComponent()

  static func load() throws -> PlacementFixture {
    try JSONDecoder().decode(
      PlacementFixture.self,
      from: Data(contentsOf: directory.appendingPathComponent("caption-layout-expected-v1.json")))
  }

  static func plan() throws -> CaptionPlan {
    try CaptionPlan.decode(Data(contentsOf: CaptionPlanTests.fixture))
  }

  static func faces() throws -> CaptionFaces {
    try CaptionFaces.decode(
      Data(contentsOf: directory.appendingPathComponent("caption-faces-v1.json")))
  }
}

struct CaptionPlacementTests {
  @Test(arguments: [
    "absent", "plan-offset", "above-face", "above-face-no-drift", "above-face-one-sided",
    "above-face-high", "top", "bottom", "bottom-offset-clamped", "center",
  ])
  func matchesTheSharedExpectedPlacements(_ name: String) throws {
    let fixture = try PlacementFixture.load()
    let expected = try #require(fixture.cases.first { $0.name == name })
    let placed = try CaptionPlacement.placements(
      plan: PlacementFixture.plan(), layout: expected.layout, faces: PlacementFixture.faces())
    #expect(placed.map(\.basis) == expected.titles.map(\.basis))
    let worst = zip(placed, expected.titles).map { max(abs($0.x - $1.x), abs($0.y - $1.y)) }
      .max()
    #expect(try #require(worst) <= fixture.tolerance)
  }

  @Test func refusesKeysOutsideTheContractNamingThem() {
    #expect(
      throws: CaptionRenderError.invalid(
        #"A caption layout has keys ["mode", "offsetZ", "version"], not ["faceGap", "margin", "maxDrift", "minScore", "mode", "offsetX", "offsetY", "speakers", "version"]"#
      )
    ) {
      try CaptionLayout.decode(Data(#"{"version": 1, "mode": "plan", "offsetZ": 1}"#.utf8))
    }
  }

  @Test func readsTheShapeOfArraysAndScalars() throws {
    #expect(try JSONShape.of(Data("[1, {}]".utf8)) == .array([.value, .object([:])]))
    #expect(try JSONShape.of(Data("3".utf8)) == .value)
    #expect(try JSONShape.of(Data("3".utf8))["a"] == .value)
    #expect(try JSONShape.of(Data("{}".utf8)).items.isEmpty)
    // Object keys are names only.
    #expect(JSONShape.Key(intValue: 0) == nil)
    #expect(JSONShape.Key(stringValue: "a").intValue == nil)
  }

  @Test func coversEveryExpectedCase() throws {
    #expect(try PlacementFixture.load().cases.count == 10)
  }

  @Test func resolvesAPlanWithMovedTitles() throws {
    let plan = try PlacementFixture.plan()
    let resolved = try CaptionPlacement.resolve(
      plan: plan, layout: CaptionLayout(mode: .top, margin: 40), faces: nil)
    #expect(resolved.titles.map(\.y) == [311.771270718232, 311.771270718232, 311.771270718232])
    #expect(resolved.titles.map(\.text) == plan.titles.map(\.text))
    #expect(resolved.nameplate == plan.nameplate)
  }

  @Test func readsTheSharedLayoutFile() throws {
    let layout = try CaptionLayout.decode(
      Data(contentsOf: PlacementFixture.directory.appendingPathComponent("caption-layout-v1.json")))
    #expect(layout == CaptionLayout(mode: .aboveFace, offsetY: -40))
    #expect(
      layout.overriding(mode: .bottom, offsetX: 5)
        == CaptionLayout(mode: .bottom, offsetX: 5, offsetY: -40))
    #expect(layout.overriding() == layout)
  }

  @Test(arguments: [
    #"{"version": 3, "mode": "plan"}"#, #"{"version": 1, "mode": "left"}"#,
    #"{"version": 1, "mode": "plan", "speakers": {}}"#,
    #"{"version": 2, "mode": "plan", "speakers": {"a": {"color": 1}}}"#,
    #"{"version": 2, "mode": "plan", "speakers": {"a": {"margin": -1}}}"#,
    #"{"version": 1, "mode": "plan", "margin": -1}"#,
    #"{"version": 1, "mode": "plan", "minScore": 1.5}"#, #"{"mode": "plan"}"#,
    #"{"version": 1, "mode": "plan", "offsetZ": 1}"#, "[]",
  ])
  func refusesInvalidLayouts(_ text: String) {
    #expect(throws: CaptionRenderError.self) { try CaptionLayout.decode(Data(text.utf8)) }
  }

  @Test(arguments: [
    #"{"version": 1, "clock": "source", "rate": 30, "width": 1, "height": 1, "samples": []}"#,
    #"{"version": 1, "clock": "delivery", "rate": 30, "width": 1, "height": 1, "samples": [{"frame": 2, "faceCount": 0, "box": null}, {"frame": 2, "faceCount": 0, "box": null}]}"#,
    #"{"version": 1, "clock": "delivery", "rate": 30, "width": 1, "height": 1, "samples": [{"frame": 2, "faceCount": 1, "box": null}]}"#,
    #"{"version": 1}"#,
    #"{"version": 1, "clock": "delivery", "rate": 30, "width": 1, "height": 1, "source": {"model": "m", "modelSha256": "a", "file": "f", "sha256": "b"}, "samples": [], "extra": 1}"#,
    #"{"version": 1, "clock": "delivery", "rate": 30, "width": 1, "height": 1, "source": {"model": "m", "modelSha256": "a", "file": "f"}, "samples": []}"#,
    #"{"version": 1, "clock": "delivery", "rate": 30, "width": 1, "height": 1, "source": {"model": "m", "modelSha256": "a", "file": "f", "sha256": "b"}, "samples": [{"frame": 2, "faceCount": 0, "box": null, "note": 1}]}"#,
    #"{"version": 1, "clock": "delivery", "rate": 30, "width": 1, "height": 1, "source": {"model": "m", "modelSha256": "a", "file": "f", "sha256": "b"}, "samples": [{"frame": 2, "faceCount": 1, "box": {"x": 1, "y": 1, "w": 1, "h": 1}}]}"#,
    #"{"version": 1, "clock": "delivery", "rate": 30, "width": 1, "height": 1, "source": {"model": "m", "modelSha256": "a", "file": "f", "sha256": "b"}, "samples": [{"frame": 2, "faceCount": 1, "box": {"x": 1, "y": 1, "w": 0, "h": 1, "score": 0.9}}]}"#,
    "not json",
  ])
  func refusesInvalidFaceTracks(_ text: String) {
    #expect(throws: CaptionRenderError.self) { try CaptionFaces.decode(Data(text.utf8)) }
  }

  @Test func aboveFaceNeedsAFaceTrackOnThePlansCanvas() throws {
    let plan = try PlacementFixture.plan()
    #expect(
      throws: CaptionRenderError.invalid("Caption mode aboveFace needs the delivery's face track")
    ) {
      try CaptionPlacement.placements(
        plan: plan, layout: CaptionLayout(mode: .aboveFace), faces: nil)
    }
    let small = try CaptionFaces.decode(
      Data(
        #"{"version": 1, "clock": "delivery", "rate": 30, "width": 2, "height": 2, "source": {"model": "m", "modelSha256": "a", "file": "f", "sha256": "b"}, "samples": []}"#
          .utf8))
    #expect(throws: CaptionRenderError.invalid("The face track is not on the plan's canvas")) {
      try CaptionPlacement.placements(
        plan: plan, layout: CaptionLayout(mode: .aboveFace), faces: small)
    }
    // Faces are not read for other modes.
    #expect(try CaptionPlacement.placements(plan: plan, layout: .plan, faces: small).count == 3)
  }

  @Test func overlaysDrawTheResolvedPositions() throws {
    let plan = try PlacementFixture.plan()
    var planned = try CaptionOverlay(plan: plan)
    var moved = try CaptionOverlay(plan: plan, layout: CaptionLayout(mode: .plan, offsetY: -40))
    let before = try #require(try planned.layers(at: 30).first).rect
    let after = try #require(try moved.layers(at: 30).first).rect
    #expect(after.origin.y == before.origin.y - 40 && after.origin.x == before.origin.x)
  }
}

@Suite struct CaptionRevisionTests {
  static func plan(_ revision: Int?) throws -> CaptionPlan {
    var object = try #require(
      JSONSerialization.jsonObject(with: Data(contentsOf: CaptionPlanTests.fixture))
        as? [String: Any])
    if let revision { object["captionRevision"] = revision }
    return try CaptionPlan.decode(JSONSerialization.data(withJSONObject: object))
  }

  @Test func theRevisionIsOptionalAndSurvivesReplacingTitles() throws {
    #expect(try Self.plan(nil).captionRevision == nil)
    let plan = try Self.plan(1)
    #expect(plan.captionRevision == 1)
    #expect(try plan.replacing(titles: plan.titles).captionRevision == 1)
  }

  @Test func aNegativeRevisionIsRefused() {
    #expect(throws: CaptionRenderError.self) { try Self.plan(-1) }
  }
}

@Suite struct CaptionSafeZoneTests {
  /// The shared plan with a 1000 px width, font size 100, rim 13, and these margins.
  static func plan(left: Int?, right: Int?) throws -> CaptionPlan {
    var object = try #require(
      JSONSerialization.jsonObject(with: Data(contentsOf: CaptionPlanTests.fixture)) as? [String: Any])
    object["width"] = 1000
    var style = try #require(object["style"] as? [String: Any])
    style["fontSize"] = 100
    style["rim"] = 13
    object["style"] = style
    if let left { object["safeLeft"] = left }
    if let right { object["safeRight"] = right }
    return try CaptionPlan.decode(JSONSerialization.data(withJSONObject: object))
  }

  static func title(_ text: String) -> MotionCaptionTitle {
    MotionCaptionTitle(
      text: text, startFrame: 0, endFrame: 1, x: 0, y: 0,
      graphemeFrames: Array(repeating: 0, count: text.count))
  }

  @Test func everyIconCaptionStartsAGapRightOfTheIconColumn() throws {
    let plan = try Self.iconPlan()
    let title = MotionCaptionTitle(
      text: "足かたいの", startFrame: 0, endFrame: 30, x: -900, y: -230,
      graphemeFrames: Array(repeating: 0, count: 5), speaker: "left")
    // Whatever x the plan stores, the block starts one gap right of the icon column.
    #expect(CaptionPlacement.clearOfIcon(-900, title: title, plan: plan) > -900)
    let placed = try CaptionPlacement.placements(
      plan: plan, layout: CaptionLayout(mode: .plan), faces: nil)
    let width = CaptionPlacement.estimatedBlockWidth(title, style: plan.style)
    let left = Double(plan.width) / 2 + placed[0].x - width / 2
    #expect(
      abs(left - (CaptionPlacement.iconColumn(plan) + 160 + CaptionPlacement.iconGap)) < 0.001)
  }

  @Test func aCaptionWithoutAnIconKeepsItsPlace() throws {
    let plan = try Self.iconPlan()
    let clear = MotionCaptionTitle(
      text: "あ", startFrame: 0, endFrame: 30, x: 300, y: -230,
      graphemeFrames: [0])
    #expect(CaptionPlacement.clearOfIcon(300, title: clear, plan: plan) == 300)
  }

  /// A plan whose one speaker's icon span sits left of the caption row (a 160 x 224 icon).
  static func iconPlan() throws -> CaptionPlan {
    var plan = try SpeakerFixture.plan()
    plan.iconSpans = [
      CaptionIconSpan(speaker: "left", box: [92, 652, 160, 224], startFrame: 0, endFrame: 300)
    ]
    return try plan.replacing(titles: [
      MotionCaptionTitle(
        text: "足かたいの", startFrame: 0, endFrame: 30, x: -900, y: -230,
        graphemeFrames: Array(repeating: 0, count: 5), speaker: "left")
    ])
  }

  @Test func aBlockIsItsWidestLineWithTheRimOnBothSides() throws {
    let plan = try Self.plan(left: 50, right: 150)
    #expect(
      CaptionPlacement.estimatedBlockWidth(Self.title("あい\nab"), style: plan.style)
        == 230)
    #expect(
      CaptionPlacement.estimatedBlockWidth(Self.title("ｱa"), style: plan.style)
        == 140)
  }

  @Test func aBlockStaysBetweenUnequalMargins() throws {
    let plan = try Self.plan(left: 50, right: 150)
    #expect(
      CaptionPlacement.insideSafeZone(100, title: Self.title("ああああああ"), plan: plan)
        == 35)
    #expect(
      CaptionPlacement.insideSafeZone(-300, title: Self.title("ああ"), plan: plan)
        == -300)
    #expect(
      CaptionPlacement.insideSafeZone(-500, title: Self.title("ああ"), plan: plan)
        == -335)
    #expect(
      CaptionPlacement.insideSafeZone(500, title: Self.title("ああ"), plan: plan)
        == 235)
  }

  @Test func aBlockWiderThanTheMarginsLeaveSitsInTheirMiddle() throws {
    let plan = try Self.plan(left: 50, right: 150)
    let wide = Self.title(String(repeating: "あ", count: 20))
    #expect(CaptionPlacement.insideSafeZone(100, title: wide, plan: plan) == -50)
  }

  @Test func aPlanWithoutMarginsLeavesTheTitleAlone() throws {
    let plan = try Self.plan(left: nil, right: nil)
    #expect(
      CaptionPlacement.insideSafeZone(490, title: Self.title("あ"), plan: plan)
        == 490)
  }

  @Test func marginsAloneOrLeavingNoWidthAreRefused() throws {
    #expect(throws: CaptionRenderError.self) { try Self.plan(left: 5, right: nil) }
    #expect(throws: CaptionRenderError.self) { try Self.plan(left: 1000, right: 0) }
    #expect(throws: CaptionRenderError.self) { try Self.plan(left: -1, right: 2) }
  }
}

struct CaptionPlacementFitTests {
  /// A caption whose block is taller than the room above its face is drawn smaller, so it never
  /// lands on the face and never leaves the safe zone: the defect the viewer reported
  /// (user, 2026-12-01).
  @Test(arguments: [
    "above-face", "above-face-no-drift", "above-face-one-sided", "above-face-high",
  ])
  func keepsEachBlockAboveItsFaceInsideTheMargins(_ name: String) throws {
    let fixture = try PlacementFixture.load()
    let expected = try #require(fixture.cases.first { $0.name == name })
    let plan = try PlacementFixture.plan()
    let faces = try PlacementFixture.faces()
    let placed = try CaptionPlacement.placements(
      plan: plan, layout: expected.layout, faces: faces)
    let height = Double(plan.height)
    let margins = CaptionPlacement.verticalMargins(plan)
    let options = CaptionPlacement.Options(expected.layout, speaker: nil)
    for (title, place) in zip(plan.titles, placed) {
      let style = title.style ?? plan.style
      let size = place.fontSize ?? style.fontSize
      let lines = Double(title.text.count { $0 == "\n" } + 1)
      let box =
        CaptionPlacement.emLineHeight * size + (lines - 1) * CaptionPlacement.emAdvance * size
      let top =
        height / 2 - place.y - CaptionPlacement.padding - CaptionPlacement.emAscent * size
      #expect(
        top >= margins.top - 1e-9,
        Comment(rawValue: "\(name): a block starts inside the top margin"))
      #expect(
        top + box <= height - margins.bottom + 1e-9,
        Comment(rawValue: "\(name): a block ends inside the bottom margin"))
      guard place.basis == .face || place.basis == .held else { continue }
      let tops = try CaptionPlacement.faceTops(
        plan: plan, speaker: title.speaker, minScore: options.minScore, faces: faces)
      guard
        let face = CaptionPlacement.faceTop(tops, title: title, maxDrift: options.maxDrift)
      else { continue }
      // Above the face whenever the room reaches, else as high as the safe zone allows: a block
      // taller than its room is drawn smaller, and one whose room starts above the layout's own
      // margin cannot clear the face at all (the synthetic faceGap 600 case).
      let highest = max(margins.top, options.margin)
      #expect(
        top + box <= face.top - options.faceGap + 1e-9 || top <= highest + 1e-9,
        Comment(
          rawValue: "\(name): a block is drawn over the face with room above it "
            + "(box bottom \(top + box), face top \(face.top), highest \(highest))"))
    }
  }
}
