import Foundation
import Testing

@testable import CaptionRender

/// The shared version-2 (multiple speakers) fixtures of `docs/caption-plan.md`.
struct SpeakerFixture: Decodable {
  struct Case: Decodable {
    let name: String
    let layout: CaptionLayout
    let faces: String
    let titles: [PlacementFixture.Title]
  }

  let tolerance: Double
  let cases: [Case]

  static func data(_ name: String) throws -> Data {
    try Data(contentsOf: PlacementFixture.directory.appendingPathComponent(name))
  }

  static func plan() throws -> CaptionPlan {
    try CaptionPlan.decode(data("caption-plan-v2.json"))
  }
}

struct CaptionSpeakersTests {
  @Test(arguments: [
    "absent", "fixture-layout", "bottom-all", "above-face-all", "above-face-v1-faces",
    "per-speaker-offsets",
  ])
  func matchesTheSharedExpectedPlacements(_ name: String) throws {
    let fixture = try JSONDecoder().decode(
      SpeakerFixture.self, from: SpeakerFixture.data("caption-layout-expected-v2.json"))
    let expected = try #require(fixture.cases.first { $0.name == name })
    let placed = try CaptionPlacement.placements(
      plan: SpeakerFixture.plan(), layout: expected.layout,
      faces: CaptionFaces.decode(SpeakerFixture.data(expected.faces)))
    #expect(placed.map(\.basis) == expected.titles.map(\.basis))
    let worst = zip(placed, expected.titles).map { max(abs($0.x - $1.x), abs($0.y - $1.y)) }
      .max()
    #expect(try #require(worst) <= fixture.tolerance)
  }

  @Test func coversEveryExpectedCase() throws {
    let fixture = try JSONDecoder().decode(
      SpeakerFixture.self, from: SpeakerFixture.data("caption-layout-expected-v2.json"))
    #expect(fixture.cases.count == 6)
  }

  @Test func readsTheSharedVersion2Files() throws {
    let plan = try SpeakerFixture.plan()
    #expect(plan.version == 2 && plan.speakers?.map(\.id) == ["left", "middle", "right"])
    #expect(plan.speakers?.map(\.colorTop) == ["#E2C6FF", "#BEEEC6", "#B6EAFF"])
    #expect(plan.titles.map(\.speaker) == ["left", "middle", "right", nil, nil, nil, "left"])
    let layout = try CaptionLayout.decode(SpeakerFixture.data("caption-layout-v2.json"))
    #expect(layout.version == 2 && layout.speakers?["right"]?.offsetY == -30)
    let faces = try CaptionFaces.decode(SpeakerFixture.data("caption-faces-v2.json"))
    #expect(faces.version == 2 && faces.samples.map { $0.boxes?.count } == [0, 3, 3, 1, 1, 1, 0])
  }

  @Test func showsOrHidesSpeakersWithoutMovingTheRest() throws {
    let plan = try SpeakerFixture.plan()
    let placed = try CaptionPlacement.resolve(plan: plan, layout: .plan, faces: nil)
    let left = try placed.showing(only: ["left"])
    #expect(left.titles.map(\.text) == ["こんにちは", "またね"])
    let quiet = try placed.showing(hiding: ["unassigned", "right"])
    #expect(quiet.titles.map(\.speaker) == ["left", "middle", "left"])
    let unassigned = try placed.showing(only: ["unassigned"])
    #expect(
      unassigned.titles.map(\.y) == [placed.titles[3].y, placed.titles[4].y, placed.titles[5].y])
    #expect(try placed.showing().titles == placed.titles)
    #expect(
      throws: CaptionRenderError.invalid(
        "Unknown speaker: the plan has left, middle, right, unassigned")
    ) {
      try placed.showing(hiding: ["nobody"])
    }
    #expect(throws: CaptionRenderError.self) { try placed.showing(only: ["nobody"]) }
  }

  @Test func givesEachSpeakerItsOwnColours() throws {
    let plan = try SpeakerFixture.plan()
    #expect(
      plan.speakerFills()["left"] == CaptionFill(top: "#E2C6FF", bottom: "#C48CFF", gradient: true))
    #expect(plan.speakerFills(gradient: false)["right"]?.gradient == false)
    #expect(
      try CaptionPlan.decode(Data(contentsOf: CaptionPlanTests.fixture)).speakerFills().isEmpty)
    var overlay = try CaptionOverlay(plan: plan, layout: .plan)
    #expect(overlay.speakerFills.keys.sorted() == ["left", "middle", "right"])
    let mine = CaptionFill(top: "#000000", bottom: "#000000", gradient: false)
    let chosen = try CaptionOverlay(plan: plan, layout: .plan, speakerFills: ["left": mine])
    #expect(chosen.speakerFills["left"] == mine && chosen.speakerFills["middle"] != nil)
    #expect(try overlay.layers(at: 100).count == 3)
  }

  @Test func iconsAreHiddenOnlyOverThePlansSpans() throws {
    let plan = try CaptionPlan.decode(
      Self.plan {
        $0.replacingOccurrences(
          of: #""version": 2,"#, with: #""version": 2, "iconsHidden": [[0, 40]],"#)
      })
    #expect([0, 39, 40].map(plan.showsIcons(at:)) == [false, false, true])
    #expect(try plan.showing(hiding: ["left"]).iconsHidden == [[0, 40]])
    #expect(try SpeakerFixture.plan().showsIcons(at: 0))
    for spans in ["[[0, 301]]", "[[0, 40], [30, 50]]", "[[5]]"] {
      #expect(throws: CaptionRenderError.self) {
        try CaptionPlan.decode(
          Self.plan {
            $0.replacingOccurrences(
              of: #""version": 2,"#, with: #""version": 2, "iconsHidden": \#(spans),"#)
          })
      }
    }
  }

  /// The fixture plan with `change` applied to its text.
  static func plan(_ change: (String) -> String) throws -> Data {
    Data(
      change(String(decoding: try SpeakerFixture.data("caption-plan-v2.json"), as: UTF8.self)).utf8)
  }

  @Test(
    arguments: [
      { $0.replacingOccurrences(of: #""version": 2"#, with: #""version": 1"#) },
      { $0.replacingOccurrences(of: #""id": "middle""#, with: #""id": "left""#) },
      { $0.replacingOccurrences(of: #""id": "middle""#, with: #""id": "unassigned""#) },
      { $0.replacingOccurrences(of: ##""colorTop": "#BEEEC6""##, with: #""colorTop": "green""#) },
      { $0.replacingOccurrences(of: #""laneX": 180.0"#, with: #""laneX": 180.0, "lane": 1"#) },
      {
        $0.replacingOccurrences(of: #""laneX": 180.0"#, with: #""laneX": 180.0, "icon": "m.png""#)
      },
      { $0.replacingOccurrences(of: #""speaker": "middle""#, with: #""speaker": "nobody""#) },
      // "こんにちは" running into its speaker's next title.
      { $0.replacingOccurrences(of: #""endFrame": 60"#, with: #""endFrame": 170"#) },
    ] as [@Sendable (String) -> String])
  func refusesVersion2PlansThatBreakTheContract(_ change: @Sendable (String) -> String) throws {
    let data = try Self.plan(change)
    #expect(data != (try SpeakerFixture.data("caption-plan-v2.json")))
    #expect(throws: CaptionRenderError.self) { try CaptionPlan.decode(data) }
  }

  @Test func acceptsASpeakerIcon() throws {
    let data = try Self.plan {
      $0.replacingOccurrences(
        of: #""laneX": 180.0"#,
        with:
          #""laneX": 180.0, "icon": "m.png", "iconSha256": "\#(String(repeating: "0", count: 64))""#
      )
    }
    #expect(try CaptionPlan.decode(data).speakers?[1].icon == "m.png")
  }

  @Test func refusesSpeakersInAVersion1Plan() throws {
    let text = String(decoding: try Data(contentsOf: CaptionPlanTests.fixture), as: UTF8.self)
    let data = Data(
      text.replacingOccurrences(of: #""nameplate": {"#, with: #""speakers": [], "nameplate": {"#)
        .utf8)
    #expect(throws: CaptionRenderError.invalid("Only a version-2 caption plan has speakers")) {
      try CaptionPlan.decode(data)
    }
  }

  @Test func speakersSharingAnXStackInEveryMode() throws {
    let plan = try SpeakerFixture.plan()
    let rows = plan.titles.prefix(3).map {
      MotionCaptionTitle(
        text: $0.text, startFrame: $0.startFrame, endFrame: $0.endFrame, x: 0, y: $0.y,
        graphemeFrames: $0.graphemeFrames, speaker: $0.speaker)
    }
    let shared = try plan.replacing(titles: Array(rows))
    let top = try CaptionPlacement.placements(
      plan: shared, layout: CaptionLayout(mode: .top), faces: nil)
    #expect(top.map { ($0.y * 10).rounded() / 10 } == [349.6, 265.3, 180.9])
    let kept = try CaptionPlacement.placements(
      plan: shared, layout: CaptionLayout(mode: .plan), faces: nil)
    // The plan's own place too: overlapping speakers there show together (user, 2026-11-14),
    // packed from their own heights and kept inside the margins (user, 2026-12-01).
    #expect(kept.map { ($0.y * 10).rounded() / 10 } == [-345.7, -430.1, -203.5])
  }

  @Test func stackedTitlesKeepTheirIconsClear() throws {
    let plan = try SpeakerFixture.plan()
    let rows = [plan.titles[0], plan.titles[2]].map {
      MotionCaptionTitle(
        text: $0.text, startFrame: $0.startFrame, endFrame: $0.endFrame, x: 0, y: $0.y,
        graphemeFrames: $0.graphemeFrames, speaker: $0.speaker)
    }
    var iconic = try plan.replacing(titles: rows)
    let bare = try CaptionPlacement.placements(
      plan: iconic, layout: CaptionLayout(mode: .top), faces: nil)
    #expect(bare.map { ($0.y * 10).rounded() / 10 } == [349.6, 265.3])
    iconic.iconSpans = [
      CaptionIconSpan(speaker: "left", box: [100, 880, 80, 190], startFrame: 10, endFrame: 60)
    ]
    let moved = try CaptionPlacement.placements(
      plan: iconic, layout: CaptionLayout(mode: .top), faces: nil)
    #expect(moved.map { ($0.y * 10).rounded() / 10 } == [342, 159.6])
  }

  @Test func refusesLayoutsNamingUnknownSpeakers() throws {
    let layout = CaptionLayout(mode: .plan, speakers: ["nobody": .init(offsetX: 1)])
    #expect(throws: CaptionRenderError.invalid("The caption layout names a speaker the plan lacks"))
    {
      try CaptionPlacement.placements(plan: SpeakerFixture.plan(), layout: layout, faces: nil)
    }
    #expect(layout.overriding(offsetY: 2).speakers?["nobody"]?.offsetX == 1)
  }

  @Test(arguments: [
    #"{"version": 2, "clock": "delivery", "rate": 30, "width": 1, "height": 1, "source": {"model": "m", "modelSha256": "a", "file": "f", "sha256": "b"}, "samples": [{"frame": 1, "boxes": [], "faceCount": 0}]}"#,
    #"{"version": 1, "clock": "delivery", "rate": 30, "width": 1, "height": 1, "source": {"model": "m", "modelSha256": "a", "file": "f", "sha256": "b"}, "samples": [{"frame": 1, "boxes": []}]}"#,
    #"{"version": 2, "clock": "delivery", "rate": 30, "width": 1, "height": 1, "source": {"model": "m", "modelSha256": "a", "file": "f", "sha256": "b"}, "samples": [{"frame": 1, "faceCount": 0, "box": null}]}"#,
    #"{"version": 2, "clock": "delivery", "rate": 30, "width": 1, "height": 1, "source": {"model": "m", "modelSha256": "a", "file": "f", "sha256": "b"}, "samples": [{"frame": 1, "boxes": [{"x": 0, "y": 0, "w": 1, "h": 1}]}]}"#,
  ])
  func refusesVersion2FaceTracksThatBreakTheContract(_ text: String) {
    #expect(throws: CaptionRenderError.self) { try CaptionFaces.decode(Data(text.utf8)) }
  }

  @Test func bandsSplitTheCanvasAtLaneMidpoints() throws {
    let plan = try SpeakerFixture.plan()
    #expect(CaptionPlacement.band(of: "left", plan: plan) == -Double.infinity..<895)
    #expect(CaptionPlacement.band(of: "middle", plan: plan) == 895..<1395)
    #expect(CaptionPlacement.band(of: "right", plan: plan) == 1395..<Double.infinity)
    #expect(CaptionPlacement.band(of: "nobody", plan: plan).isEmpty)
  }

  @Test func faceCentresSplitTheBandsWhereTheSpeakersGiveThem() throws {
    var plan = try SpeakerFixture.plan()
    let faces: [String: Double] = ["left": -400, "middle": 0, "right": 400]
    plan.speakers = plan.speakers?.map {
      CaptionSpeaker(
        id: $0.id, name: $0.name, colorTop: $0.colorTop, colorBottom: $0.colorBottom, laneX: 0,
        icon: $0.icon, iconSha256: $0.iconSha256, iconBox: $0.iconBox, faceLaneX: faces[$0.id])
    }
    let centre = Double(plan.width) / 2
    #expect(CaptionPlacement.band(of: "left", plan: plan) == -Double.infinity..<centre - 200)
    #expect(CaptionPlacement.band(of: "middle", plan: plan) == centre - 200..<centre + 200)
    #expect(CaptionPlacement.band(of: "right", plan: plan) == centre + 200..<Double.infinity)
  }

  @Test func aSpeakersFaceCentreMustBeFinite() {
    let speaker = CaptionSpeaker(
      id: "left", name: "L", colorTop: "#FFFFFF", colorBottom: "#000000", laneX: 0,
      faceLaneX: .infinity)
    #expect(throws: CaptionRenderError.self) { try speaker.validate() }
  }

  @Test func iconSpansMoveWithTheirSpeakersTitles() {
    let title = { (text: String, start: Int, end: Int, x: Double, y: Double, speaker: String) in
      MotionCaptionTitle(
        text: text, startFrame: start, endFrame: end, x: x, y: y,
        graphemeFrames: Array(repeating: start, count: text.count), speaker: speaker)
    }
    let before = [
      title("あ", 10, 20, -300, -700, "left"), title("い", 25, 40, -300, -700, "left"),
      title("う", 50, 60, -300, -700, "left"), title("え", 10, 30, -300, -500, "right"),
    ]
    let after = [
      title("あ", 10, 20, -300, -500, "left"), title("い", 25, 40, -290, -700, "left"),
      title("え", 10, 30, -300, -500, "right"),
    ]
    let spans = [
      CaptionIconSpan(speaker: "left", box: [80, 1600, 160, 220], startFrame: 10, endFrame: 60),
      CaptionIconSpan(speaker: "right", box: [80, 1400, 160, 220], startFrame: 10, endFrame: 30),
      CaptionIconSpan(speaker: "left", box: [80, 100, 160, 220], startFrame: 70, endFrame: 80),
    ]
    #expect(
      CaptionIconSpan.following(spans, from: before, to: after) == [
        // Lifted 200 px with its title, then 10 px right with the next; the title that is gone
        // leaves its piece where it was.
        CaptionIconSpan(speaker: "left", box: [80, 1400, 160, 220], startFrame: 10, endFrame: 25),
        CaptionIconSpan(speaker: "left", box: [90, 1600, 160, 220], startFrame: 25, endFrame: 50),
        CaptionIconSpan(speaker: "left", box: [80, 1600, 160, 220], startFrame: 50, endFrame: 60),
        CaptionIconSpan(speaker: "right", box: [80, 1400, 160, 220], startFrame: 10, endFrame: 30),
        CaptionIconSpan(speaker: "left", box: [80, 100, 160, 220], startFrame: 70, endFrame: 80),
      ])
  }

  @Test func anIconFollowsATitleAnEditGaveAnotherSpeakerOrSplit() {
    let title = { (text: String, start: Int, end: Int, y: Double, speaker: String) in
      MotionCaptionTitle(
        text: text, startFrame: start, endFrame: end, x: -300, y: y,
        graphemeFrames: Array(repeating: start, count: text.count), speaker: speaker)
    }
    let before = [
      title("あ", 10, 20, -700, "left"), title("い", 30, 40, -700, "left"),
      title("う", 50, 60, -700, "left"), title("え", 32, 45, -500, "right"),
    ]
    // "い" renamed to right and lifted to the top; "う" split into a left and a right part.
    let after = [
      title("あ", 10, 20, -700, "left"), title("い", 30, 40, 700, "right"),
      title("う", 50, 54, -700, "left"), title("お", 54, 60, -700, "right"),
      title("え", 32, 45, -500, "right"),
    ]
    let spans = [
      CaptionIconSpan(speaker: "left", box: [80, 1600, 160, 220], startFrame: 10, endFrame: 70)
    ]
    #expect(
      CaptionIconSpan.following(spans, from: before, to: after) == [
        CaptionIconSpan(speaker: "left", box: [80, 1600, 160, 220], startFrame: 10, endFrame: 30),
        CaptionIconSpan(speaker: "right", box: [80, 200, 160, 220], startFrame: 30, endFrame: 50),
        CaptionIconSpan(speaker: "left", box: [80, 1600, 160, 220], startFrame: 50, endFrame: 54),
        CaptionIconSpan(speaker: "right", box: [80, 1600, 160, 220], startFrame: 54, endFrame: 70),
      ])
  }

  @Test func aSplitTitlesLaterPartKeepsTheOldSpeakersIcon() {
    let title = { (text: String, start: Int, end: Int, speaker: String) in
      MotionCaptionTitle(
        text: text, startFrame: start, endFrame: end, x: -300, y: -700,
        graphemeFrames: Array(repeating: start, count: text.count), speaker: speaker)
    }
    // "かき" split: its first part went to right, the second stayed with left (2026-11-14).
    let after = [title("か", 10, 14, "right"), title("き", 14, 20, "left")]
    let span = CaptionIconSpan(speaker: "left", box: [80, 1600, 160, 220], startFrame: 10, endFrame: 24)
    #expect(
      CaptionIconSpan.following([span], from: [title("かき", 10, 20, "left")], to: after) == [
        CaptionIconSpan(speaker: "right", box: [80, 1600, 160, 220], startFrame: 10, endFrame: 14),
        CaptionIconSpan(speaker: "left", box: [80, 1600, 160, 220], startFrame: 14, endFrame: 24),
      ])
  }

  @Test func aTitleLaidOverAKeptOneShowsItsOwnIconBesideIt() {
    let title = { (text: String, start: Int, end: Int, y: Double, speaker: String) in
      MotionCaptionTitle(
        text: text, startFrame: start, endFrame: end, x: -300, y: y,
        graphemeFrames: Array(repeating: start, count: text.count), speaker: speaker)
    }
    let kept = title("あ", 10, 30, -700, "left")
    let span = CaptionIconSpan(speaker: "left", box: [80, 1600, 160, 220], startFrame: 10, endFrame: 30)
    #expect(
      CaptionIconSpan.following(
        [span], from: [kept], to: [kept, title("い", 15, 40, -500, "right")]) == [
          CaptionIconSpan(speaker: "left", box: [80, 1600, 160, 220], startFrame: 10, endFrame: 30),
          CaptionIconSpan(speaker: "right", box: [80, 1400, 160, 220], startFrame: 15, endFrame: 40),
        ])
  }

  @Test func overlappingSplitPartsEachShowTheirIcon() {
    let title = { (text: String, start: Int, end: Int, speaker: String) in
      MotionCaptionTitle(
        text: text, startFrame: start, endFrame: end, x: -300, y: -700,
        graphemeFrames: Array(repeating: start, count: text.count), speaker: speaker)
    }
    // "そうなんだそう" split: right says そうなんだ, middle answers そう while it shows.
    let after = [title("そうなんだ", 10, 45, "right"), title("そう", 27, 45, "middle")]
    let span = CaptionIconSpan(speaker: "middle", box: [80, 1600, 160, 220], startFrame: 10, endFrame: 45)
    #expect(
      CaptionIconSpan.following([span], from: [title("そうなんだそう", 10, 45, "middle")], to: after) == [
        CaptionIconSpan(speaker: "right", box: [80, 1600, 160, 220], startFrame: 10, endFrame: 45),
        CaptionIconSpan(speaker: "middle", box: [80, 1600, 160, 220], startFrame: 27, endFrame: 45),
      ])
  }

  @Test func anInsertedCaptionAndARemovedTitleEachGetTheRightIcon() {
    let title = { (start: Int, end: Int, speaker: String) in
      MotionCaptionTitle(
        text: "あ", startFrame: start, endFrame: end, x: 0, y: 0,
        graphemeFrames: [start], speaker: speaker)
    }
    let boxes = ["left": [1, 2, 3, 4], "right": [5, 6, 7, 8]]
    let found = CaptionEdits.spans(
      for: [title(0, 10, "left"), title(20, 30, "right"), title(30, 40, "right")],
      boxes: boxes, icons: [:])
    #expect(found == [
      CaptionIconSpan(speaker: "left", box: [1, 2, 3, 4], startFrame: 0, endFrame: 10),
      CaptionIconSpan(speaker: "right", box: [5, 6, 7, 8], startFrame: 20, endFrame: 40),
    ])
    // A speaker with no caption at all gets no span, so no icon shows alone.
    #expect(CaptionEdits.spans(for: [title(0, 10, "left")], boxes: boxes, icons: [:])
      == [CaptionIconSpan(speaker: "left", box: [1, 2, 3, 4], startFrame: 0, endFrame: 10)])
  }

  @Test func eachCaptionRowKeepsItsOwnIconBox() {
    let title = { (start: Int, end: Int, speaker: String) in
      MotionCaptionTitle(
        text: "あ", startFrame: start, endFrame: end, x: 0, y: 0,
        graphemeFrames: [start], speaker: speaker)
    }
    // A speaker whose captions sit in two rows keeps each row's icon in that row.
    let rows = [
      CaptionIconSpan(speaker: "left", box: [1, 500, 10, 10], startFrame: 0, endFrame: 10),
      CaptionIconSpan(speaker: "left", box: [1, 900, 10, 10], startFrame: 20, endFrame: 30),
    ]
    #expect(
      CaptionEdits.spans(
        for: [title(0, 10, "left"), title(20, 30, "left")],
        boxes: ["left": [1, 500, 10, 10]], rows: rows, icons: [:]) == rows)
  }

  @Test func aMovedSpanKeepsInsideTheCanvasAndJoinsEqualPieces() {
    let title = { (start: Int, y: Double) in
      MotionCaptionTitle(
        text: "あ", startFrame: start, endFrame: start + 5, x: 0, y: y, graphemeFrames: [start],
        speaker: "left")
    }
    let span = CaptionIconSpan(speaker: "left", box: [0, 50, 10, 10], startFrame: 0, endFrame: 20)
    #expect(
      CaptionIconSpan.following(
        [span], from: [title(0, 0), title(10, 0)], to: [title(0, 100), title(10, 100)])
        == [CaptionIconSpan(speaker: "left", box: [0, 0, 10, 10], startFrame: 0, endFrame: 20)])
  }
}
