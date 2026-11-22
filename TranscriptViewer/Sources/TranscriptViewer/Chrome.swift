import CoreGraphics

enum Chrome {
    static let hit: CGFloat = 44
    static let playerHeight: CGFloat = 320
    /// The video list's column: narrow enough to leave the detail its room in a small window
    /// (420 pushed the playback controls past the edge), never wider than a title needs.
    static let sidebarWidths: (min: CGFloat, ideal: CGFloat, max: CGFloat) = (260, 340, 480)
    /// The widest list plus the detail's narrowest rows (the BGM row, the playback buttons):
    /// below this the split view grows past the window and slides the list off its left edge.
    static let windowMinWidth: CGFloat = 1200
    /// The user drags the player between these heights; a stored height outside is clamped.
    static let playerHeightRange: ClosedRange<Double> = 180...900
    static let playerHeightStep = 40.0
    /// With the clips or export tab open the timeline is at most this tall (its heading and the
    /// excitement chart; the rest scrolls), so the list gets the rest.
    static let clipsTimelineHeight: CGFloat = 123
    static let clipsMinHeight: CGFloat = 240
    /// What the pinned export bar takes from the detail's height, so the player leaves it room.
    static let exportFooterHeight: CGFloat = 56
    /// What the detail must keep below the player: the speaker chips, the timeline, the BGM row,
    /// the tab picker and a usable first row of its panel.
    static let detailReservedHeight: CGFloat = 320

    static func clampedPlayerHeight(_ height: Double) -> Double {
        height.isFinite
            ? min(max(height, playerHeightRange.lowerBound), playerHeightRange.upperBound)
            : Double(playerHeight)
    }

    /// The timeline's height bounds for `content` points of it: never taller, so no blank space
    /// opens above the BGM controls (2026-11-09); with the clips or export tab open, fixed at that
    /// or `clipsTimelineHeight`, whichever is less, so the list neither squeezes it away (10-30)
    /// nor loses its room.
    static func timelineHeights(content: CGFloat, clipsOpen: Bool) -> (min: CGFloat?, max: CGFloat)
    {
        guard clipsOpen else { return (nil, content) }
        let height = min(content, clipsTimelineHeight)
        return (height, height)
    }
}
