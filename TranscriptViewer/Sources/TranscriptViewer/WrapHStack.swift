import SwiftUI

/// Lays its subviews out left to right and wraps to a new line when the next one no longer fits,
/// so a wide window spends its width instead of its height (user, 2026-12-02). For controls that
/// size themselves: a view that wants the leftover width belongs outside.
struct WrapHStack: Layout {
    var spacing: CGFloat = 8
    var lineSpacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache _: inout Void) -> CGSize {
        let lines = lines(limit: proposal.width ?? .infinity, subviews: subviews)
        // Read back by `--self-check-clip-toolbar`, so a return to the stacked rows fails a check.
        ClipToolbarProbe.rows = lines.count
        let height =
            lines.reduce(0) { $0 + $1.height }
            + lineSpacing * CGFloat(max(lines.count - 1, 0))
        return CGSize(width: proposal.width ?? (lines.map(\.width).max() ?? 0), height: height)
    }

    func placeSubviews(
        in bounds: CGRect, proposal _: ProposedViewSize, subviews: Subviews, cache _: inout Void
    ) {
        var y = bounds.minY
        for line in lines(limit: bounds.width, subviews: subviews) {
            var x = bounds.minX
            for index in line.indices {
                let size = subviews[index].sizeThatFits(.unspecified)
                subviews[index].place(
                    at: CGPoint(x: x, y: y + (line.height - size.height) / 2),
                    proposal: ProposedViewSize(size))
                x += size.width + spacing
            }
            y += line.height + lineSpacing
        }
    }

    private struct Line {
        var indices: [Int] = []
        var width: CGFloat = 0
        var height: CGFloat = 0
    }

    private func lines(limit: CGFloat, subviews: Subviews) -> [Line] {
        var lines: [Line] = []
        var line = Line()
        for index in subviews.indices {
            let size = subviews[index].sizeThatFits(.unspecified)
            let needed = line.indices.isEmpty ? size.width : line.width + spacing + size.width
            if !line.indices.isEmpty, needed > limit {
                lines.append(line)
                line = Line(indices: [index], width: size.width, height: size.height)
            } else {
                line.indices.append(index)
                line.width = needed
                line.height = max(line.height, size.height)
            }
        }
        if !line.indices.isEmpty { lines.append(line) }
        return lines
    }
}

/// What `--self-check-clip-toolbar` reads back from the running window: the clip tab's control
/// block as it was really laid out. Not main-actor isolated because `Layout` measures off it.
enum ClipToolbarProbe {
    nonisolated(unsafe) static var rows = 0
    nonisolated(unsafe) static var height: CGFloat = 0
}
