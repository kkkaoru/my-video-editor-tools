import CryptoKit
import Foundation
import Testing

@testable import CaptionRender

struct CaptionEditsTests {
  private static func workDirectory() throws -> URL {
    let root = URL(fileURLWithPath: #filePath)
      .deletingLastPathComponent()
      .deletingLastPathComponent()
      .deletingLastPathComponent()
      .deletingLastPathComponent()
      .deletingLastPathComponent()
    let parent = root.appending(path: "edits/work/transcriptviewer-icon-align")
    guard parent.resolvingSymlinksInPath().path == parent.standardizedFileURL.path else {
      throw CocoaError(.fileWriteInvalidFileName)
    }
    let directory = parent.appending(path: "caption-edits-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    return directory
  }

  private static func removeWorkDirectory(_ directory: URL) {
    do {
      try FileManager.default.removeItem(at: directory)
    } catch {
      Issue.record(error)
    }
  }

  @Test func retypesAndReassignsATitleAndMovesTheRows() throws {
    let plan = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    let edits = CaptionEdits(
      titles: [
        .init(startFrame: 10, speaker: "left", text: "こんにちは", newText: "やあ"),
        .init(startFrame: 140, speaker: nil, text: "おわり", newSpeaker: "middle"),
        .init(startFrame: 999, speaker: nil, text: "ない", newText: "x"),
      ],
      offsetX: 5, offsetY: 10, spacing: 100,
      icons: ["left": .init(dx: 1, dy: 2, scale: 0.5)])
    let edited = try edits.applied(to: plan)
    #expect(edited.titles[0].text == "やあ")
    #expect(edited.titles[0].graphemeFrames == [10, 13])  // the title's own pace, not spread
    #expect((edited.titles[0].x, edited.titles[0].y) == (-305, -440))
    #expect(edited.titles[5].speaker == "middle")
    #expect((edited.titles[5].x, edited.titles[5].y) == (185, -540))  // middle is row 1
    #expect(edited.titles[5].graphemeFrames == plan.titles[5].graphemeFrames)
    #expect(edited.titles[2].y == -640)  // right is row 2
    #expect(edited.speakers?[0].iconBox == [16, 32, 50, 60])
    #expect(try CaptionEdits().applied(to: plan) == plan)
  }

  @Test func wrapsAnEditedCaptionToTheRoomBesideItsIcon() throws {
    let plan = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    let long = String(repeating: "あ", count: 40)
    let edits = CaptionEdits(titles: [.init(startFrame: 10, speaker: "left", text: "こんにちは", newText: long)])
    let edited = try edits.applied(to: plan)
    let title = edited.titles[0]
    // The edit's one string would run past the safe edge, so it breaks where the icon leaves room.
    #expect(title.text.contains("\n"))
    #expect(title.text.replacingOccurrences(of: "\n", with: "") == long)
    #expect(title.text.split(separator: "\n").allSatisfy { $0.count < long.count })
    #expect(title.graphemeFrames.count == title.text.count)
    try title.validate()
    // A speaker without an icon has no icon room to clear, so its edit stays one line.
    let solo = MotionCaptionTitle(
      text: "こんにちは", startFrame: 10, endFrame: 20, x: 0, y: 0,
      graphemeFrames: Array(repeating: 10, count: 5), speaker: nil)
    #expect(CaptionEdits.wrapped(long, title: solo, plan: plan) == long)
  }

  @Test func breaksOverflowingTextAtWordBoundaries() {
    // Morphological analysis puts the break between words, not mid-word.
    #expect(CaptionEdits.lines(of: "こんにちは、せかい", columns: 6) == ["こんにちは、", "せかい"])
    // The tokenizer splits 迷っ|て; a line never ends on the small kana that opens the next word.
    #expect(CaptionEdits.words(of: "迷ってしまった").contains("迷っ") == false)
    for line in CaptionEdits.lines(of: "おやおや?道に迷ってしまったようです", columns: 6).dropLast() {
      #expect("っゃゅょー".contains(line.last ?? " ") == false)
    }
    // A word wider than a whole line still breaks by characters and loses nothing.
    let long = String(repeating: "あ", count: 7)
    let broken = CaptionEdits.lines(of: long, columns: 3)
    #expect(broken.joined() == long)
    #expect(broken.allSatisfy { $0.count <= 3 })
  }

  @Test func rewordsAMidWordBreakAtWordBoundaries() throws {
    let plan = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    let joined = "おやおや?道に迷ってしまったようです"
    // What the plan's character wrap produced: words split across lines.
    let midWord = "おやおや?道\nに\n迷ってしま\nったようで\nす"
    var frames: [Int] = []
    for index in 0..<midWord.count { frames.append(100 + index) }
    let title = MotionCaptionTitle(
      text: midWord, startFrame: 10, endFrame: 90, x: 0, y: 0,
      graphemeFrames: frames, speaker: "left")
    let reworded = try #require(CaptionPlacement.reworded([title], plan: plan).first)
    #expect(reworded.text.replacingOccurrences(of: "\n", with: "") == joined)
    #expect(reworded.graphemeFrames.count == reworded.text.count)
    // Every break falls between words, and no character lost its own onset frame.
    var boundaries: Set<Int> = []
    var total = 0
    for word in CaptionEdits.words(of: joined) { total += word.count; boundaries.insert(total) }
    var offset = 0
    for line in reworded.text.split(separator: "\n", omittingEmptySubsequences: false).dropLast() {
      offset += line.count
      #expect(boundaries.contains(offset))
    }
    let onsets = { (text: String, frames: [Int]) in
      zip(Array(text), frames).filter { $0.0 != "\n" }.map { $0.1 }
    }
    #expect(onsets(reworded.text, reworded.graphemeFrames) == onsets(midWord, frames))
  }

  @Test func roundTripsAndRefusesBadEdits() throws {
    let edits = CaptionEdits(spacing: 3, icons: ["left": .init(scale: 2)])
    #expect(try CaptionEdits.decode(try edits.encoded()) == edits)
    #expect(throws: CaptionRenderError.self) {
      try CaptionEdits.decode(Data(#"{"version": 2}"#.utf8))
    }
    let tooBig = CaptionEdits(icons: ["left": .init(scale: 9)])
    #expect(throws: CaptionRenderError.self) { try CaptionEdits.decode(try tooBig.encoded()) }
    // A later caption of the same speaker keeps its start; the earlier one ends there.
    let plan = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    let clash = CaptionEdits(titles: [
      .init(startFrame: 30, speaker: "middle", text: "やっほー", newSpeaker: "left")
    ])
    let yielded = try clash.applied(to: plan)
    #expect(yielded.titles[0].endFrame == 30)
    #expect(yielded.titles[1].speaker == "left")
  }

  @Test func movesOneTitleByItsOwnOffset() throws {
    let plan = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    let edits = CaptionEdits(titles: [
      .init(startFrame: 10, speaker: "left", text: "こんにちは", dx: 12, dy: -8)
    ])
    #expect(try CaptionEdits.decode(try edits.encoded()) == edits)
    let edited = try edits.applied(to: plan)
    #expect(edited.titles[0].x == plan.titles[0].x + 12)
    #expect(edited.titles[0].y == plan.titles[0].y + 8)
    #expect(edited.titles[1] == plan.titles[1])
  }

  @Test func aCaptionVerticalEditMovesItsIconAndSplitPartsIndependently() throws {
    let plan = try CaptionPlan.decode(
      CaptionSpeakerIconsTests.spannedPlan(CaptionSpeakerIconsTests.spans))
    let source = try #require(plan.titles.first { $0.speaker == "left" })
    let original = try #require(
      plan.iconSpans?.first {
        $0.speaker == "left" && $0.startFrame <= source.startFrame
          && source.startFrame < $0.endFrame
      })
    let whole = try CaptionEdits(titles: [
      .init(startFrame: source.startFrame, speaker: source.speaker, text: source.text, dy: 12)
    ]).applied(to: plan)
    let moved = try #require(
      whole.iconSpans?.first { $0.speaker == "left" && $0.startFrame == source.startFrame })
    #expect(moved.box[1] == original.box[1] + 12)

    let offsetRows = CaptionSpeakerIconsTests.spans.replacingOccurrences(
      of: "[200, 20, 100, 120]", with: "[200, 320, 100, 120]")
    let separated = try CaptionPlan.decode(CaptionSpeakerIconsTests.spannedPlan(offsetRows))
    let oldTitle = try #require(separated.titles.first { $0.speaker == "left" })
    let oldIcon = try #require(
      separated.iconSpans?.first {
        $0.speaker == "left" && $0.startFrame <= oldTitle.startFrame
          && oldTitle.startFrame < $0.endFrame
      })
    let reassigned = try CaptionEdits(titles: [
      .init(
        startFrame: oldTitle.startFrame, speaker: oldTitle.speaker, text: oldTitle.text,
        newSpeaker: "right", dy: 12)
    ]).applied(to: separated)
    let newTitle = try #require(
      reassigned.titles.first { $0.startFrame == oldTitle.startFrame && $0.speaker == "right" })
    let newIcon = try #require(
      reassigned.iconSpans?.first {
        $0.speaker == "right" && $0.startFrame == oldTitle.startFrame
      })
    #expect(newIcon.box[1] == oldIcon.box[1] + Int((oldTitle.y - newTitle.y).rounded()))

    let splitAt = source.startFrame + (source.endFrame - source.startFrame) / 2
    let split = try CaptionEdits(titles: [
      .init(
        startFrame: source.startFrame, speaker: source.speaker, text: source.text,
        parts: [
          .init(text: "前", speaker: "left", startFrame: source.startFrame, endFrame: splitAt),
          .init(text: "後", speaker: "left", startFrame: splitAt, endFrame: source.endFrame, dy: 9),
        ])
    ]).applied(to: plan)
    let shiftedPart = try #require(
      split.iconSpans?.first { $0.speaker == "left" && $0.startFrame == splitAt })
    #expect(shiftedPart.box[1] == original.box[1] + 9)
  }

  @Test func splitsATitleBetweenSpeakersAndInsertsOne() throws {
    let plan = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    let edits = CaptionEdits(
      titles: [
        .init(
          startFrame: 10, speaker: "left", text: "こんにちは", newText: "無視",
          parts: [
            .init(text: "こん", speaker: "left", startFrame: 10, endFrame: 15),
            .init(text: "にちは", speaker: "right", startFrame: 15, endFrame: 45, dx: 2, dy: 3),
          ])
      ],
      added: [.init(text: "ここ", speaker: "middle", startFrame: 95, endFrame: 120, dy: 10)])
    #expect(try CaptionEdits.decode(try edits.encoded()) == edits)
    let edited = try edits.applied(to: plan)
    #expect(
      edited.titles.map(\.text) == [
        "こん", "にちは", "やっほー", "よろしく\nね", "わいわい", "がやがや", "ここ", "おわり", "またね",
      ])
    #expect(
      edited.titles[0]
        == MotionCaptionTitle(
          text: "こん", startFrame: 10, endFrame: 15, x: -310, y: -430, graphemeFrames: [10, 13],
          speaker: "left"))
    // The right speaker's row, moved; the title's own onsets moved to the part's start.
    #expect(
      edited.titles[1]
        == MotionCaptionTitle(
          text: "にちは", startFrame: 15, endFrame: 45, x: 692, y: -433, graphemeFrames: [15, 18, 21],
          speaker: "right"))
    #expect(
      edited.titles[6]
        == MotionCaptionTitle(
          text: "ここ", startFrame: 95, endFrame: 120, x: 180, y: -440, graphemeFrames: [95, 98],
          speaker: "middle"))
    // A part running into its speaker's next title ends where that title starts.
    var clash = edits
    clash.titles[0].parts?[1].endFrame = 60
    #expect(try clash.applied(to: plan).titles[1].endFrame == 50)
  }

  @Test func aCaptionGivenToAnotherSpeakerTakesThatSpeakersLook() throws {
    var json = try #require(
      JSONSerialization.jsonObject(with: try CaptionSpeakerIconsTests.boxedPlan()) as? [String: Any]
    )
    var style = try #require(json["style"] as? [String: Any])
    style["keyline"] = 2.0
    var titles = try #require(json["titles"] as? [[String: Any]])
    titles[2]["style"] = style  // only the right speaker's titles draw a keyline of their own
    json["titles"] = titles
    let plan = try CaptionPlan.decode(try JSONSerialization.data(withJSONObject: json))
    let edits = CaptionEdits(titles: [
      .init(
        startFrame: 10, speaker: "left", text: "こんにちは",
        parts: [
          .init(text: "こん", speaker: "left", startFrame: 10, endFrame: 15),
          .init(text: "にちは", speaker: "right", startFrame: 15, endFrame: 45),
        ]),
      .init(startFrame: 50, speaker: "right", text: "よろしく\nね", newSpeaker: "left"),
      .init(startFrame: 160, speaker: "left", text: "またね", newSpeaker: "right"),
    ])
    let looks = try edits.applied(to: plan).titles.map {
      "\($0.text)|\($0.speaker ?? "-")|\($0.style?.keyline ?? 0)"
    }
    #expect(
      looks == [
        "こん|left|0.0", "にちは|right|2.0", "やっほー|middle|0.0", "よろしく\nね|left|0.0",
        "わいわい|-|0.0", "がやがや|-|0.0", "おわり|-|0.0", "またね|right|2.0",
      ])
  }

  @Test func editedTextKeepsTheTitlesOwnOnsets() {
    let title = MotionCaptionTitle(
      text: "すかあります", startFrame: 100, endFrame: 200, x: 0, y: 0,
      graphemeFrames: [100, 104, 110, 111, 120, 121])
    let pace = (frames: 21, graphemes: 5)
    // Graphemes typed before the kept ones follow the title's pace up to the first kept one.
    #expect(
      CaptionEdits.retimed("どうすかあります", from: 100, to: 200, keeping: title, pace: pace)
        == [100, 100, 100, 104, 110, 111, 120, 121])
    // A changed middle keeps both ends' onsets; new graphemes follow at the pace.
    #expect(
      CaptionEdits.retimed("すかないます", from: 100, to: 200, keeping: title, pace: pace)
        == [100, 104, 108, 112, 120, 121])
    // A run moved to a later start is moved whole, and stops before the end.
    #expect(
      CaptionEdits.retimed("あります", from: 150, to: 162, keeping: title, pace: pace)
        == [150, 151, 160, 161])
    // Without any typing nearby every grapheme shows at once.
    #expect(
      CaptionEdits.retimed("ここ", from: 5, to: 50, keeping: nil, pace: (0, 1)) == [5, 5])
  }

  /// 2026-11-28: an edited title longer than its window at the title's pace piled its tail onto
  /// the last frame, so a short second line never showed in the Viewer or the export.
  @Test func anEditTooLongForItsWindowShowsEveryGraphemeBeforeTheEnd() {
    let title = MotionCaptionTitle(
      text: "告白ではなくホートユー行ってから", startFrame: 100, endFrame: 142, x: 0, y: 0,
      graphemeFrames: (0..<17).map { 100 + $0 * 41 / 16 })
    let pace = (frames: 41, graphemes: 16)
    let onsets = CaptionEdits.retimed(
      "告白ではなくfor Two 行ってから", from: 100, to: 126, keeping: title, pace: pace)
    #expect(onsets.count == 19)
    #expect(onsets.allSatisfy { $0 < 126 })
    // The last grapheme lands on the last frame, and the one before it on an earlier one, so the
    // closing line is not squeezed into a single frame.
    #expect(onsets.last == 125)
    #expect(onsets[onsets.count - 2] < 125)
    #expect(onsets == onsets.sorted())
  }

  @Test func shownWholeWhenTypingIsOffAndEditsOfAWholeTitleStayWhole() throws {
    let plan = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    let off = try CaptionEdits(typeOn: false).applied(to: plan)
    #expect(off.titles[0].graphemeFrames == [10, 10, 10, 10, 10])
    #expect(try CaptionEdits.decode(try CaptionEdits(typeOn: false).encoded()).typeOn == false)
    // A title shown whole keeps whole when edited, though the speaker's later title types on.
    let first = plan.titles[0]
    let whole = try plan.replacing(
      titles: [
        MotionCaptionTitle(
          text: first.text, startFrame: first.startFrame, endFrame: first.endFrame, x: first.x,
          y: first.y, graphemeFrames: [10, 10, 10, 10, 10], speaker: first.speaker)
      ] + plan.titles.dropFirst())
    let edited = try CaptionEdits(titles: [
      .init(startFrame: 10, speaker: "left", text: "こんにちは", newText: "どうもこんにちは")
    ]).applied(to: whole)
    #expect(edited.titles[0].graphemeFrames == Array(repeating: 10, count: 8))
  }

  /// 2026-11-12: a plan paged again at a larger size moved its line breaks, and every edit
  /// keyed by the old text stopped applying. An edit matches its title line breaks aside.
  @Test func anEditStillAppliesWhenThePlanIsPagedAgain() throws {
    let plan = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    let edits = CaptionEdits(titles: [
      .init(startFrame: 10, speaker: "left", text: "こん\nにちは", newText: "どうも")
    ])
    #expect(try edits.applied(to: plan).titles[0].text == "どうも")
    let first = plan.titles[0]
    let rewrapped = try plan.replacing(
      titles: [
        MotionCaptionTitle(
          text: "こんに\nちは", startFrame: first.startFrame, endFrame: first.endFrame, x: first.x,
          y: first.y, graphemeFrames: [10, 13, 16, 19, 19, 22], speaker: first.speaker)
      ] + plan.titles.dropFirst())
    #expect(try edits.applied(to: rewrapped).titles[0].text == "どうも")
    let other = CaptionEdits.Title(startFrame: 10, speaker: "left", text: "こんばんは")
    #expect(!other.matches(first))
    #expect(!CaptionEdits.Title(startFrame: 10, speaker: "right", text: "こんにちは").matches(first))
    #expect(!CaptionEdits.Title(startFrame: 11, speaker: "left", text: "こんにちは").matches(first))
  }

  @Test func trimsASplitThatWouldCoverTheCaptionBeforeIt() throws {
    // A part retimed against an older plan can start before its neighbour ends; a version-1 plan
    // holds one caption at a time, so the neighbour is trimmed instead of the plan failing.
    let plan = try CaptionPlan.decode(
      Data(contentsOf: CaptionPlanTests.fixture.deletingLastPathComponent()
        .appendingPathComponent("caption-plan-v1.json")))
    let split = try #require(plan.titles.first { $0.startFrame == 40 })
    let before = try #require(plan.titles.first { $0.startFrame == 14 })
    let edited = try CaptionEdits(titles: [
      .init(
        startFrame: split.startFrame, speaker: split.speaker, text: split.text,
        parts: [.init(text: "なんか", speaker: nil, startFrame: 30, endFrame: 100)])
    ]).applied(to: plan)
    let trimmed = try #require(edited.titles.first { $0.text == before.text })
    #expect(trimmed.startFrame == before.startFrame)
    #expect(trimmed.endFrame == 30)
    #expect(edited.titles.first { $0.text == "なんか" }?.endFrame == 100)
    #expect(
      zip(edited.titles, edited.titles.dropFirst()).allSatisfy {
        $0.endFrame <= $1.startFrame
      })
  }

  @Test func refusesEmptyOrBackwardCaptions() throws {
    let empty = CaptionEdits(added: [.init(text: " ", speaker: nil, startFrame: 1, endFrame: 5)])
    #expect(throws: CaptionRenderError.self) { try CaptionEdits.decode(try empty.encoded()) }
    let backward = CaptionEdits(titles: [
      .init(
        startFrame: 10, speaker: "left", text: "こんにちは",
        parts: [.init(text: "こ", speaker: "left", startFrame: 9, endFrame: 9)])
    ])
    #expect(throws: CaptionRenderError.self) { try CaptionEdits.decode(try backward.encoded()) }
    // Edits saved before splits and insertions existed still read.
    #expect(
      try CaptionEdits.decode(
        Data(#"{"version":1,"titles":[],"offsetX":0,"offsetY":0,"spacing":0,"icons":{}}"#.utf8))
        == CaptionEdits())
  }

  static func digest(_ data: Data) -> String {
    SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
  }

  @Test func drawsTheLogoAReplacedIconAndTheNameUnderIt() throws {
    let plan = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    let icons = try CaptionSpeakerIconsTests.icons()
    let right = try #require(icons["right"])
    let left = try #require(icons["left"])
    let edits = CaptionEdits(
      icons: [
        "left": .init(image: "synthetic-multi.speaker-right.png", imageSha256: Self.digest(right))
      ],
      logo: .init(
        image: "synthetic-multi.speaker-left.png", imageSha256: Self.digest(left),
        box: [500, 10, 40, 30]),
      label: .init(share: 0.3))
    #expect(try CaptionEdits.decode(try edits.encoded()) == edits)
    #expect(
      edits.images == [
        "left": "synthetic-multi.speaker-right.png",
        CaptionSpeakerIcons.logoKey: "synthetic-multi.speaker-left.png",
      ])
    let edited = try edits.applied(to: plan)
    #expect(edited.speakers?[0].icon == "synthetic-multi.speaker-right.png")
    #expect(try edited.replacing(titles: edited.titles).logo == edits.logo)
    #expect(
      CaptionSpeakerIcons.placements(edited).last
        == .init(id: CaptionSpeakerIcons.logoKey, x: 500, y: 10, size: 40, ring: 0, height: 30))
    var files = ["left": right, "right": right]
    files[CaptionSpeakerIcons.logoKey] = left
    let all = try #require(try CaptionSpeakerIcons.bitmap(edited, icons: files))
    let pixel = CaptionSpeakerIconsTests.pixel
    #expect(pixel(all, 510, 20) == [220, 60, 60, 255])  // the logo
    #expect(pixel(all, 60, 70) == [60, 90, 220, 255])  // the replaced icon, in its top square
    let name = (121..<140).flatMap { y in (10..<110).map { pixel(all, $0, y)[3] } }
    #expect(name.contains { $0 > 200 })  // the name drawn below it
    // The logo shows whichever speakers do; without its file it is left out.
    let hidden = try #require(try CaptionSpeakerIcons.bitmap(edited, icons: files, showing: []))
    #expect(pixel(hidden, 510, 20) == [220, 60, 60, 255])
    #expect(pixel(hidden, 60, 70) == [0, 0, 0, 0])
    #expect(try CaptionSpeakerIcons.bitmap(edited, icons: [:], showing: []) == nil)
  }

  @Test func refusesBadImagesAndLabels() throws {
    let bad = [
      CaptionEdits(icons: ["left": .init(image: "a.png")]),
      CaptionEdits(icons: [
        "left": .init(image: "../a.png", imageSha256: String(repeating: "a", count: 64))
      ]),
      CaptionEdits(logo: .init(image: "a.png", imageSha256: "x", box: [0, 0, 1, 1])),
      CaptionEdits(
        logo: .init(
          image: "a.png", imageSha256: String(repeating: "a", count: 64), box: [0, 0, 0, 1])),
      CaptionEdits(label: .init(share: 0)),
      CaptionEdits(label: .init(colorTop: "red")),
      CaptionEdits(label: .init(rim: 99)),
      CaptionEdits(label: .init(shadowOpacity: 2)),
      CaptionEdits(label: .init(fontName: "")),
    ]
    for edits in bad {
      #expect(throws: CaptionRenderError.self) { try CaptionEdits.decode(try edits.encoded()) }
    }
  }

  static func banner(_ plan: CaptionPlan, text: String = "お泊り") -> CaptionEdits.Banner {
    .init(text: text, x: 0, top: 30, style: plan.style)
  }

  @Test func appliesToAPlanWithoutSpeakers() throws {
    let plan = try CaptionPlan.decode(try Data(contentsOf: CaptionPlanTests.fixture))
    let edits = CaptionEdits(
      titles: [.init(startFrame: 14, speaker: nil, text: "ふぅ", newText: "ふう")],
      banner: Self.banner(plan), safeLeftPercent: 5, safeRightPercent: 10)
    let edited = try edits.applied(to: plan)
    #expect(edited.speakers == nil)
    #expect(edited.titles[0].text == "ふう")
    #expect(edited.titles[0].x == -460)  // the plan had no margins to move from
    #expect((edited.safeLeft, edited.safeRight) == (96, 192))
    #expect(edited.banner == Self.banner(plan))
    #expect(try CaptionEdits.decode(try edits.encoded()) == edits)
    // Only the text logo is drawn, no speaker having an icon.
    let layer = try #require(try CaptionSpeakerIcons.bitmap(edited, icons: [:]))
    let inked = stride(from: 3, to: layer.rgba.count, by: 4).filter { layer.rgba[$0] > 0 }
    let rows = inked.map { ($0 / 4) / layer.width }
    #expect(try #require(rows.min()) >= 30)
    #expect(try #require(rows.max()) < 30 + 2 * Int(plan.style.fontSize))
  }

  @Test func theLeftSafeZoneMovesLeftAlignedTitlesAndIconBoxes() throws {
    let plan = try CaptionSafeZoneTests.plan(left: 50, right: 50)
    let edited = try CaptionEdits(safeLeftPercent: 10, safeRightPercent: 2).applied(to: plan)
    #expect((edited.safeLeft, edited.safeRight) == (100, 20))
    #expect(edited.titles.map(\.x) == plan.titles.map { $0.alignment == .left ? $0.x + 50 : $0.x })
    #expect(try CaptionEdits(safeLeftPercent: 5, safeRightPercent: 5).applied(to: plan) == plan)
    // Top and bottom are guides in percent of the height, each on its own; titles stay put.
    let guided = try CaptionEdits(safeTopPercent: 10, safeBottomPercent: 2.5).applied(to: plan)
    #expect((guided.safeTop, guided.safeBottom) == (plan.height / 10, plan.height / 40))
    #expect(guided.titles == plan.titles)
    #expect(try guided.replacing(titles: guided.titles).safeTop == guided.safeTop)
    let edits = CaptionEdits(safeTopPercent: 10)
    #expect(try CaptionEdits.decode(try edits.encoded()) == edits)
    let boxed = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    #expect(
      try CaptionEdits(safeLeftPercent: 5, safeRightPercent: 5).applied(to: boxed).speakers?[0]
        .iconBox == boxed.speakers?[0].iconBox)
  }

  @Test func aCountedImageTakesItsOwnBoxAndMustBeAFrameWindow() throws {
    let directory = try Self.workDirectory()
    defer { Self.removeWorkDirectory(directory) }
    let movie = directory.appending(path: "synthetic.mp4")
    var edits = CaptionEdits()
    edits.countdown = .init(
      startFrame: 1195, endFrame: 1361, images: ["dengakukun.png"], box: [395, 1152, 300, 394])
    try edits.store(beside: movie)
    #expect(try CaptionEdits.load(beside: movie).countdown?.box == [395, 1152, 300, 394])
    // A box of four pixels, a window with frames, and plain image names, or nothing loads.
    edits.countdown = .init(startFrame: 10, endFrame: 10, images: ["a.png"])
    try edits.store(beside: movie)
    #expect(throws: (any Error).self) { _ = try CaptionEdits.load(beside: movie) }
    edits.countdown = .init(
      startFrame: 10, endFrame: 20, images: ["a.png"], box: [1, 2, 0, 4])
    try edits.store(beside: movie)
    #expect(throws: (any Error).self) { _ = try CaptionEdits.load(beside: movie) }
    edits.countdown = .init(startFrame: 10, endFrame: 20, images: ["../a.png"])
    try edits.store(beside: movie)
    #expect(throws: (any Error).self) { _ = try CaptionEdits.load(beside: movie) }
  }

  @Test func loadsStandInAndCountdownEditsFromRepositoryWork() throws {
    let directory = try Self.workDirectory()
    defer { Self.removeWorkDirectory(directory) }
    let movie = directory.appending(path: "synthetic.mp4")
    var edits = CaptionEdits()
    edits.standIn = [.init(startFrame: 4, endFrame: 10)]
    edits.countdown = .init(startFrame: 10, endFrame: 25, images: ["3.png", "2.png", "1.png"])
    #expect(try CaptionEdits.load(beside: movie) == CaptionEdits())
    try edits.store(beside: movie)
    #expect(try CaptionEdits.load(beside: movie) == edits)
    try CaptionEdits.remove(beside: movie)
    #expect(try CaptionEdits.load(beside: movie) == CaptionEdits())
  }

  @Test func aFlushedRecoveryRestoresEditsTheVisibleFileLost() throws {
    let plan = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    let directory = try Self.workDirectory()
    defer { Self.removeWorkDirectory(directory) }
    let movie = directory.appending(path: plan.movie)
    let planURL = directory.appending(path: "plan.captions.json")
    let saved = CaptionEdits(titles: [
      .init(startFrame: 10, speaker: "left", text: "こんにちは", newText: "やあ")
    ])
    try saved.store(beside: movie)
    let main = CaptionEdits.fileURL(beside: movie, CaptionEdits.suffix)
    let recovery = CaptionEdits.fileURL(beside: movie, CaptionEdits.recoverySuffix)
    try FileManager.default.removeItem(at: recovery)
    #expect(try CaptionEdits.applying(beside: planURL, to: plan).titles[0].text == "やあ")
    #expect(FileManager.default.fileExists(atPath: recovery.path))
    try FileManager.default.removeItem(at: main)
    #expect(try CaptionEdits.applying(beside: planURL, to: plan).titles[0].text == "やあ")
    #expect(FileManager.default.fileExists(atPath: main.path))
    let later = CaptionEdits(titles: [
      .init(startFrame: 10, speaker: "left", text: "こんにちは", newText: "あと")
    ])
    try later.encoded().write(to: recovery)
    #expect(try CaptionEdits.applying(beside: planURL, to: plan).titles[0].text == "あと")
    try Data("no".utf8).write(to: main)
    #expect(try CaptionEdits.applying(beside: planURL, to: plan).titles[0].text == "あと")
    try CaptionEdits.remove(beside: movie)
    #expect(try CaptionEdits.applying(beside: planURL, to: plan).titles[0].text == "こんにちは")
    #expect(!FileManager.default.fileExists(atPath: main.path))
    #expect(!FileManager.default.fileExists(atPath: recovery.path))
  }

  @Test func aRemovedTitleStaysHiddenAndALaterSpeakerWinsTheOverlap() throws {
    let plan = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    let removed = CaptionEdits(titles: [
      .init(startFrame: 10, speaker: "left", text: "こんにちは", removed: true)
    ])
    let hidden = try removed.applied(to: plan)
    #expect(hidden.titles.allSatisfy { $0.text != "こんにちは" })
    let taken = CaptionEdits(titles: [
      .init(startFrame: 30, speaker: "middle", text: "やっほー", newSpeaker: "left")
    ])
    let yielded = try taken.applied(to: plan)
    #expect(yielded.titles[0].endFrame == 30)
    #expect(yielded.titles[1].speaker == "left")
    #expect(yielded.titles[1].startFrame == 30)
  }

  @Test func unreadableEditsWithoutARecoveryStayAnError() throws {
    let plan = try CaptionPlan.decode(try CaptionSpeakerIconsTests.boxedPlan())
    let directory = try Self.workDirectory()
    defer { Self.removeWorkDirectory(directory) }
    let movie = directory.appending(path: plan.movie)
    let planURL = directory.appending(path: "plan.captions.json")
    let main = CaptionEdits.fileURL(beside: movie, CaptionEdits.suffix)
    try Data("no".utf8).write(to: main)
    #expect(throws: CaptionRenderError.self) {
      try CaptionEdits.applying(beside: planURL, to: plan)
    }
  }

  @Test func refusesBadTextLogosAndSafeZones() throws {
    let plan = try CaptionPlan.decode(try Data(contentsOf: CaptionPlanTests.fixture))
    let bad = [
      CaptionEdits(banner: Self.banner(plan, text: " ")),
      CaptionEdits(safeLeftPercent: 5),
      CaptionEdits(safeLeftPercent: 41, safeRightPercent: 0),
      CaptionEdits(safeLeftPercent: -1, safeRightPercent: 0),
      CaptionEdits(safeTopPercent: 41),
      CaptionEdits(safeBottomPercent: -1),
    ]
    for edits in bad {
      #expect(throws: CaptionRenderError.self) { try CaptionEdits.decode(try edits.encoded()) }
    }
  }
}

struct CaptionSafeBandsTests {
  @Test func drawsEachMarginAsABandWithItsInnerEdge() throws {
    let plan = try CaptionSafeZoneTests.plan(left: 50, right: 20)
    let bands = CaptionUnderlay.safeBands(plan)
    #expect(
      bands.map(\.rect) == [
        CGRect(x: 0, y: 0, width: 50, height: plan.height),
        CGRect(x: 980, y: 0, width: 20, height: plan.height),
      ])
    #expect(Array(bands[0].rgba[0..<4]) == [255, 80, 80, 64])
    #expect(Array(bands[0].rgba[49 * 4..<50 * 4]) == [255, 80, 80, 220])
    #expect(Array(bands[1].rgba[0..<4]) == [255, 80, 80, 220])
    #expect(CaptionUnderlay.safeBands(try CaptionSafeZoneTests.plan(left: nil, right: nil)).isEmpty)
    var guided = plan
    (guided.safeTop, guided.safeBottom) = (30, 10)
    let all = CaptionUnderlay.safeBands(guided)
    #expect(
      all.dropFirst(2).map(\.rect) == [
        CGRect(x: 50, y: 0, width: 930, height: 30),
        CGRect(x: 50, y: plan.height - 10, width: 930, height: 10),
      ])
    #expect(Array(all[2].rgba[0..<4]) == [255, 80, 80, 64])
    #expect(Array(all[2].rgba[29 * 930 * 4..<29 * 930 * 4 + 4]) == [255, 80, 80, 220])
    #expect(Array(all[3].rgba[0..<4]) == [255, 80, 80, 220])
    var topOnly = try CaptionSafeZoneTests.plan(left: nil, right: nil)
    topOnly.safeTop = 5
    #expect(
      CaptionUnderlay.safeBands(topOnly).map(\.rect) == [CGRect(x: 0, y: 0, width: 1000, height: 5)]
    )
    let layer = try #require(
      CaptionUnderlay.bitmap(
        nameplate: nil, icons: nil, width: 1000, height: plan.height, extra: bands))
    #expect(layer.width == 1000)
  }
}
