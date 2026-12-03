import Foundation

/// One written mask. `seconds` is the scheduled slot `index / rate`; the decoded
/// frame used for it has a presentation time at or after that slot.
struct MatteMask: Encodable, Equatable, Sendable {
  let seconds: Double
  let path: String
}

/// The single stdout document. It is printed only after every mask is written.
struct ForegroundMatteReport: Encodable, Equatable, Sendable {
  let masks: [MatteMask]
  let width: Int
  let height: Int
  /// Number of masks written, equal to `masks.count`.
  let frames: Int
  /// Full source duration; an optional `seconds` window only shortens sampling.
  let duration: Double
  /// The union of every written mask, as `[x, y, width, height]` in crop pixels: where the
  /// character is over the whole recording, which is what a caller needs to frame her.
  let bounds: [Int]
}
