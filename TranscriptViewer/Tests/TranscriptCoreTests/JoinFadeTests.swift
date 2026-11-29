import Foundation
import Testing

@testable import TranscriptCore
@testable import TranscriptViewer

/// The transition a join boundary shows in playback: the same two pieces and the same length the
/// written movie's crossfade uses, so 順に再生 and the exported file meet the boundary alike
/// (user, 2026-11-23).
struct JoinFadeTests {
    private func pieces(_ transition: GroupTransition, fade: Double = 0.6) -> [ExportJoin.Piece] {
        [
            ExportJoin.Piece(
                movie: URL(fileURLWithPath: "/movies/a.mp4"),
                ranges: [ExportRange(start: 0, end: 2)], transition: nil, fadeSeconds: fade),
            ExportJoin.Piece(
                movie: URL(fileURLWithPath: "/movies/b.mp4"),
                ranges: [ExportRange(start: 3, end: 5)], transition: transition,
                fadeSeconds: fade),
        ]
    }

    @Test func aFadeShowsOverItsLastSecondsAndOnlyThen() {
        let pieces = pieces(.fade)
        #expect(PlaybackSession.fade(seconds: 1.0, pieces: pieces, index: 0) == nil)
        let half = PlaybackSession.fade(seconds: 1.7, pieces: pieces, index: 0)
        #expect(half?.movie == pieces[1].movie)
        #expect(half?.start == 3)
        #expect(abs((half?.progress ?? 0) - 0.5) < 0.001)
        // The piece switches at its end, where the transition is over.
        #expect(PlaybackSession.fade(seconds: 2.0, pieces: pieces, index: 0) == nil)
    }

    @Test func aCutAndTheLastPieceShowNoFade() {
        #expect(PlaybackSession.fade(seconds: 1.7, pieces: pieces(.cut), index: 0) == nil)
        #expect(PlaybackSession.fade(seconds: 1.7, pieces: pieces(.fade), index: 1) == nil)
    }

    @Test func aDipThroughBlackIsToldApartFromADissolve() {
        #expect(
            PlaybackSession.fade(seconds: 1.7, pieces: pieces(.fade), index: 0)?.throughBlack
                == false)
        #expect(
            PlaybackSession.fade(seconds: 1.7, pieces: pieces(.fadeThroughBlack), index: 0)?
                .throughBlack == true)
    }

    /// A piece shorter than the fade length cannot crossfade for longer than it plays: playback
    /// shortens it exactly as the export does.
    @Test func aShortPieceShortensTheFadeLikeTheExport() {
        let long = pieces(.fade)
        let short = [
            long[0],
            ExportJoin.Piece(
                movie: long[1].movie, ranges: [ExportRange(start: 3, end: 3.3)],
                transition: .fade, fadeSeconds: 0.6),
        ]
        let exportFade = ExportJoin.fade(1, pieces: short, durations: short.map(\.seconds))
        #expect(abs(exportFade - 0.3) < 0.001)
        let shown = PlaybackSession.fade(seconds: 1.85, pieces: short, index: 0)
        #expect(abs((shown?.seconds ?? 0) - exportFade) < 0.001)
    }
}
