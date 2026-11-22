import Foundation
import Testing

@testable import TranscriptViewer

/// The window's height budget: the player gives up height so the export and clip panels keep
/// their controls, at any window size (user, 2026-11-19).
@MainActor
struct ChromeLayoutTests {
    @Test func theDetailKeepsRoomForTheClipAndExportPanels() {
        #expect(Chrome.detailReservedHeight >= Chrome.clipsMinHeight)
        #expect(Chrome.clampedPlayerHeight(10) == Chrome.playerHeightRange.lowerBound)
        #expect(Chrome.clampedPlayerHeight(10_000) == Chrome.playerHeightRange.upperBound)
        #expect(Chrome.clampedPlayerHeight(.nan) == Double(Chrome.playerHeight))
    }
}
