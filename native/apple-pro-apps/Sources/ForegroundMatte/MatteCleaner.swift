import Foundation

/// The sliding window that cleans each mask once its neighbours are known.
///
/// A mask's cleanup reads the masks either side of it, so a mask is held until they have arrived
/// and only then written: the first `neighbours` masks are written late and the last ones when the
/// decoder ends, in slot order throughout. Only the window is held (a few hundred kilobytes a
/// mask), so a two-hour recording never keeps more than that in memory.
struct MatteCleaner {
  /// A mask whose neighbours are known, ready to be written.
  struct Ready: Equatable {
    let index: Int
    let seconds: Double
    let plane: MattePlane
  }

  private var buffer: [(index: Int, seconds: Double, plane: MattePlane)] = []
  /// Position in `buffer` of the next mask to write; everything before it is written.
  private var next = 0
  private let neighbours: Int
  private let reach: Int

  init(neighbours: Int = MatteCleanup.neighbours, reach: Int = MatteCleanup.reach) {
    self.neighbours = neighbours
    self.reach = reach
  }

  /// Hold `plane`; a mask comes back once it has `neighbours` masks after it.
  mutating func push(index: Int, seconds: Double, plane: MattePlane) throws -> Ready? {
    buffer.append((index, seconds, plane))
    guard buffer.count - 1 - next >= neighbours else { return nil }
    let ready = try cleaned(at: next)
    next += 1
    forget()
    return ready
  }

  /// The masks still held when the decoder ends, in slot order.
  mutating func flush() throws -> [Ready] {
    var ready: [Ready] = []
    while next < buffer.count {
      ready.append(try cleaned(at: next))
      next += 1
      forget()
    }
    return ready
  }

  /// Drop the masks that can no longer be a predecessor of anything: they are written.
  private mutating func forget() {
    while next - neighbours > 0 {
      buffer.removeFirst()
      next -= 1
    }
  }

  private func cleaned(at position: Int) throws -> Ready {
    let entry = buffer[position]
    let low = max(0, position - neighbours)
    let high = min(buffer.count - 1, position + neighbours)
    let around = (low...high).filter { $0 != position }.map { buffer[$0].plane }
    return Ready(
      index: entry.index, seconds: entry.seconds,
      plane: try MatteCleanup.cleaned(entry.plane, around: around, reach: reach))
  }
}
