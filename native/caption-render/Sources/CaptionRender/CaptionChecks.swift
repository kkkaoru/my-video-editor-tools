import Foundation

/// The caption defects the viewer reports, found by arithmetic on a plan and its face track
/// rather than by looking at a frame (user, 2026-12-01): an icon drawn where its speaker has no
/// caption, a caption drawn over a face instead of above it, and a caption whose block leaves the
/// plan's safe zone on any side.
public enum CaptionChecks {
  /// The frames where an icon shows while its speaker has no caption on screen, up to `limit`.
  /// A span whose speaker the plan does not name counts as a violation. `within` holds the frames
  /// the delivery writes: a title outside them is not on screen, so it cannot stand for a span.
  public static func iconsWithoutCaptions(
    _ spans: [CaptionSpanIcon], plan: CaptionPlan, within frames: [Range<Int>] = [],
    limit: Int = 5
  ) -> [Int] {
    let onScreen = frames.isEmpty
      ? plan.titles : plan.titles.filter { title in frames.contains { $0.contains(title.startFrame) } }
    // Each speaker's titles in frame order, so a span reads only that speaker's own titles: the
    // per-span scan of the whole plan stalled the main thread for seconds (user, 2026-12-01).
    var bySpeaker: [String: [MotionCaptionTitle]] = [:]
    for title in onScreen where title.speaker != nil {
      bySpeaker[title.speaker ?? "", default: []].append(title)
    }
    for key in bySpeaker.keys {
      bySpeaker[key]?.sort { $0.startFrame < $1.startFrame }
    }
    var found: [Int] = []
    for span in spans {
      // A span outside the delivery's frames is not drawn, so it cannot be an orphan either.
      if !frames.isEmpty, !frames.contains(where: { $0.contains(span.startFrame) }) { continue }
      guard let speaker = span.speaker else {
        found.append(span.startFrame)
        continue
      }
      let said = (bySpeaker[speaker] ?? []).contains {
        $0.startFrame < span.endFrame && $0.endFrame > span.startFrame
      }
      if !said { found.append(span.startFrame) }
      if found.count >= limit { break }
    }
    return found
  }

  /// The start frames of the titles whose block covers a face that is on screen during the
  /// title's own frames, up to `limit`: a caption placed below the face, not above it. `within`
  /// holds the frames the delivery writes, so a title the export leaves out is not judged.
  public static func captionsOverFaces(
    plan: CaptionPlan, faces: CaptionFaces?, within frames: [Range<Int>] = [],
    minScore: Double = 0.5, limit: Int = 8
  ) -> [Int] {
    guard let faces else { return [] }
    var found: [Int] = []
    // The track is in frame order, so each title reads only the samples inside its own frames:
    // scanning the whole track per title stalled the main thread for seconds (2026-12-01).
    let sampleFrames = faces.samples.map(\.frame)
    let onScreen = frames.isEmpty
      ? plan.titles
      : plan.titles.filter { title in frames.contains { $0.contains(title.startFrame) } }
    for title in onScreen {
      let style = title.style ?? plan.style
      let lines = Double(title.text.count { $0 == "\n" } + 1)
      let top = Double(plan.height) / 2 - title.y - CaptionPlacement.padding
        - CaptionPlacement.emAscent * style.fontSize
      let height = CaptionPlacement.emLineHeight * style.fontSize
        + (lines - 1) * CaptionPlacement.emAdvance * style.fontSize
      let width = CaptionPlacement.estimatedBlockWidth(title, style: style)
      let centre = Double(plan.width) / 2 + title.x
      let left = title.alignment == .left ? centre : centre - width / 2
      let box = (left: left, right: left + width, top: top, bottom: top + height)
      var low = 0, high = sampleFrames.count
      while low < high {
        let middle = (low + high) / 2
        if sampleFrames[middle] < title.startFrame { low = middle + 1 } else { high = middle }
      }
      var covered = false
      while !covered, low < sampleFrames.count, sampleFrames[low] < title.endFrame {
        covered = (faces.samples[low].boxes ?? []).contains { face in
          face.score >= minScore
            && box.left < Double(face.x) + Double(face.w) && box.right > Double(face.x)
            && box.top < Double(face.y) + Double(face.h) && box.bottom > Double(face.y)
        }
        low += 1
      }
      if covered { found.append(title.startFrame) }
      if found.count >= limit { break }
    }
    return found
  }

  /// One title whose block is drawn over a face, with the boxes that do it.
  public struct FaceMiss: Sendable, Equatable {
    public let frame: Int
    public let faceFrame: Int
    public let top: Double
    public let bottom: Double
    public let left: Double
    public let right: Double
    public let faceX: Double
    public let faceY: Double
    public let faceWidth: Double
    public let faceHeight: Double
  }

  /// `captionsOverFaces` with the block and the face that overlap, so a failing export names
  /// where the caption went as well as which frame starts it.
  public static func faceMisses(
    plan: CaptionPlan, faces: CaptionFaces?, within frames: [Range<Int>] = [],
    minScore: Double = 0.5, limit: Int = 8
  ) -> [FaceMiss] {
    guard let faces else { return [] }
    var found: [FaceMiss] = []
    let sampleFrames = faces.samples.map(\.frame)
    let onScreen = frames.isEmpty
      ? plan.titles
      : plan.titles.filter { title in frames.contains { $0.contains(title.startFrame) } }
    for title in onScreen {
      let style = title.style ?? plan.style
      let lines = Double(title.text.count { $0 == "\n" } + 1)
      let top = Double(plan.height) / 2 - title.y - CaptionPlacement.padding
        - CaptionPlacement.emAscent * style.fontSize
      let height = CaptionPlacement.emLineHeight * style.fontSize
        + (lines - 1) * CaptionPlacement.emAdvance * style.fontSize
      let width = CaptionPlacement.estimatedBlockWidth(title, style: style)
      let centre = Double(plan.width) / 2 + title.x
      let left = title.alignment == .left ? centre : centre - width / 2
      let box = (top: top, bottom: top + height, left: left, right: left + width)
      var low = 0, high = sampleFrames.count
      while low < high {
        let middle = (low + high) / 2
        if sampleFrames[middle] < title.startFrame { low = middle + 1 } else { high = middle }
      }
      var hit: (Int, (x: Double, y: Double, w: Double, h: Double))?
      while hit == nil, low < sampleFrames.count, sampleFrames[low] < title.endFrame {
        let sample = faces.samples[low]
        if let face = (sample.boxes ?? []).first(where: { face in
          face.score >= minScore
            && box.left < Double(face.x) + Double(face.w) && box.right > Double(face.x)
            && box.top < Double(face.y) + Double(face.h) && box.bottom > Double(face.y)
        }) {
          hit = (sample.frame, (Double(face.x), Double(face.y), Double(face.w), Double(face.h)))
        }
        low += 1
      }
      if let hit {
        found.append(
          FaceMiss(
            frame: title.startFrame, faceFrame: hit.0, top: box.top, bottom: box.bottom,
            left: box.left, right: box.right, faceX: hit.1.x, faceY: hit.1.y,
            faceWidth: hit.1.w, faceHeight: hit.1.h))
      }
      if found.count >= limit { break }
    }
    return found
  }

  /// One title whose block leaves the plan's safe zone, with the box that does it.
  public struct SafeZoneMiss: Sendable, Equatable {
    public let frame: Int
    public let top: Double
    public let bottom: Double
    public let left: Double
    public let right: Double
    /// Which row left the band and at what size, so the report names the caption to fix.
    public let speaker: String?
    public let size: Double
    public let text: String
  }

  /// The start frames of the titles whose block leaves the plan's safe zone on any side, up to
  /// `limit`: a row packed past the top margin, a line wider than the band. `within` holds the
  /// frames the delivery writes, so a title the export leaves out is not judged. The block is the
  /// same geometry `captionsOverFaces` measures, against the same margins the placement clamps to,
  /// so a stack that fits reads as none here and a stack that does not cannot pass silently.
  public static func captionsOutsideSafeZone(
    plan: CaptionPlan, within frames: [Range<Int>] = [], tolerance: Double = 0.5, limit: Int = 8
  ) -> [Int] {
    safeZoneMisses(plan: plan, within: frames, tolerance: tolerance, limit: limit).map(\.frame)
  }

  /// `captionsOutsideSafeZone` with each offending title's block, so a failing export names where
  /// the block went as well as which frame it starts at.
  public static func safeZoneMisses(
    plan: CaptionPlan, within frames: [Range<Int>] = [], tolerance: Double = 0.5, limit: Int = 8
  ) -> [SafeZoneMiss] {
    let canvas = (width: Double(plan.width), height: Double(plan.height))
    let margins = CaptionPlacement.verticalMargins(plan)
    let (left, right) = (Double(plan.safeLeft ?? 0), Double(plan.safeRight ?? 0))
    let onScreen = frames.isEmpty
      ? plan.titles
      : plan.titles.filter { title in frames.contains { $0.contains(title.startFrame) } }
    var found: [SafeZoneMiss] = []
    for title in onScreen {
      let style = title.style ?? plan.style
      let lines = Double(title.text.count { $0 == "\n" } + 1)
      let top =
        canvas.height / 2 - title.y - CaptionPlacement.padding
        - CaptionPlacement.emAscent * style.fontSize
      let height =
        CaptionPlacement.emLineHeight * style.fontSize
        + (lines - 1) * CaptionPlacement.emAdvance * style.fontSize
      let width = CaptionPlacement.estimatedBlockWidth(title, style: style)
      let centre = canvas.width / 2 + title.x
      let boxLeft = title.alignment == .left ? centre : centre - width / 2
      let outside =
        top < margins.top - tolerance || top + height > canvas.height - margins.bottom + tolerance
        || boxLeft < left - tolerance || boxLeft + width > canvas.width - right + tolerance
      if outside {
        found.append(
          SafeZoneMiss(
            frame: title.startFrame, top: top, bottom: top + height, left: boxLeft,
            right: boxLeft + width, speaker: title.speaker, size: style.fontSize,
            text: title.text.replacingOccurrences(of: "\n", with: " / ")))
      }
      if found.count >= limit { break }
    }
    return found
  }
}
