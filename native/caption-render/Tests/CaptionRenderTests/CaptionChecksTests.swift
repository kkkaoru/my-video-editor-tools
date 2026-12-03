import Foundation
import Testing

@testable import CaptionRender

/// The safe-zone gate: a caption whose block leaves the plan's margins on any side is found by
/// arithmetic, so the export names the frames instead of shipping a clipped row (user, 2026-12-01).
struct CaptionChecksTests {
  private func title(_ text: String, x: Double, y: Double) -> MotionCaptionTitle {
    MotionCaptionTitle(
      text: text, startFrame: 0, endFrame: 60, x: x, y: y,
      graphemeFrames: Array(repeating: 0, count: text.count), speaker: nil)
  }

  private func placed(_ title: MotionCaptionTitle, in plan: CaptionPlan) throws -> CaptionPlan {
    try plan.replacing(titles: [title])
  }

  @Test func aTitleInsideTheMarginsIsNotReported() throws {
    let plan = try SpeakerFixture.plan()
    #expect(
      CaptionChecks.captionsOutsideSafeZone(
        plan: try placed(title("こんにちは", x: 0, y: 0), in: plan)
      ).isEmpty)
  }

  @Test func aRowAboveTheTopMarginIsReported() throws {
    let plan = try SpeakerFixture.plan()
    // Far enough up that no font size fits it: the same arithmetic the placement clamps with.
    let high = title("こんにちは", x: 0, y: Double(plan.height))
    #expect(CaptionChecks.captionsOutsideSafeZone(plan: try placed(high, in: plan)) == [0])
  }

  @Test func aBlockPastTheRightMarginIsReported() throws {
    let plan = try SpeakerFixture.plan()
    let wide = title(String(repeating: "あ", count: 40), x: Double(plan.width) / 2, y: 0)
    #expect(CaptionChecks.captionsOutsideSafeZone(plan: try placed(wide, in: plan)) == [0])
  }

  @Test func aTitleOutsideTheWrittenFramesIsNotJudged() throws {
    let plan = try SpeakerFixture.plan()
    let high = title("こんにちは", x: 0, y: Double(plan.height))
    #expect(
      CaptionChecks.captionsOutsideSafeZone(
        plan: try placed(high, in: plan), within: [600..<1200]
      ).isEmpty)
  }
}
