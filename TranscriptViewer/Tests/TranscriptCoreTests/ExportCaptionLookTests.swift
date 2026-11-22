import CaptionRender
import Foundation
import Testing
import TranscriptCore

@testable import TranscriptViewer

/// The join export draws every piece with its own movie's look: a group cut from another movie
/// exported with the delivery's default style, because the export kept only the open movie's look
/// and passed nothing for the others (user, 2026-11-21).
@MainActor
struct ExportCaptionLookTests {
    private var other: URL { URL(fileURLWithPath: "/x/youtube-b-review.mp4") }

    private func defaults() -> UserDefaults {
        let name = "export-look-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: name)!
        defaults.removePersistentDomain(forName: name)
        return defaults
    }

    /// The look the viewer saved for the other movie is what its piece draws.
    @Test func theOtherMoviesPieceDrawsThatMoviesSavedLook() throws {
        let defaults = defaults()
        defaults.set(
            [
                PlaybackResume.key(for: other): [
                    "gradient": false, "top": "#FF0000", "bottom": "#00FF00",
                    "shadow": false, "shadowOpacity": 0.5,
                ]
            ], forKey: CaptionsModel.looksKey)
        let look = try #require(SavedCaptionLook.saved(for: other, defaults: defaults))
        let open = (
            fill: CaptionFill(top: "#FFFFFF", bottom: "#FFFFFF", gradient: true),
            shadow: CaptionShadow(opacity: 0.8), fills: [String: CaptionFill]()
        )
        let drawn = ExportModel.pieceLook(same: false, open: open, look: look, plan: nil)
        // The delivery's own state is not what another movie's piece draws.
        #expect(drawn.fill != open.fill)
        #expect(drawn.fill?.gradient == false)
        #expect(drawn.fill?.top == "#FF0000")
        #expect(drawn.shadow?.opacity == 0)
        #expect(
            ExportModel.pieceLook(same: true, open: open, look: look, plan: nil).fill == open.fill)
    }

    /// A movie that saved nothing keeps its plan's own style: the export passes no override.
    @Test func aMovieWithoutItsOwnLookKeepsItsPlan() throws {
        let look = SavedCaptionLook.saved(for: other, defaults: defaults())
        #expect(look == nil)
        let drawn = ExportModel.pieceLook(
            same: false, open: (nil, nil, [:]), look: look, plan: nil)
        #expect(drawn.fill == nil)
        #expect(drawn.shadow == nil)
        #expect(drawn.fills.isEmpty)
    }

    /// The viewer's own state and the export's reading of a saved look agree, so the viewer shows
    /// what the export writes.
    @Test func theViewerAndTheExportReadTheSameLook() throws {
        let defaults = defaults()
        defaults.set(
            [
                PlaybackResume.key(for: other): [
                    "gradient": true, "topLocation": 0.25, "bottomLocation": 0.75,
                    "smoothness": 0.5, "border": "#123456", "shadowColour": "#654321",
                ]
            ], forKey: CaptionsModel.looksKey)
        let saved = try #require(SavedCaptionLook.saved(for: other, defaults: defaults))
        let model = CaptionsModel(defaults: defaults)
        model.open(other)
        #expect(model.fill == saved.fill(plan: nil))
        #expect(model.shadow == saved.shadow)
    }

    /// A stored value outside the sliders' range is not the look: it stays the plan's.
    @Test func aStoredValueOutOfRangeIsIgnored() throws {
        let defaults = defaults()
        defaults.set(
            [
                PlaybackResume.key(for: other): [
                    "gradient": true, "top": "not-a-colour", "smoothness": 4.0,
                    "shadowSigma": 500.0, "shadowOpacity": -1.0,
                ]
            ], forKey: CaptionsModel.looksKey)
        let saved = try #require(SavedCaptionLook.saved(for: other, defaults: defaults))
        #expect(saved.top == nil)
        #expect(saved.smoothness == nil)
        #expect(saved.shadowSigma == nil)
        #expect(saved.shadowOpacity == nil)
        #expect(saved.fill(plan: nil) == nil)
    }
}
