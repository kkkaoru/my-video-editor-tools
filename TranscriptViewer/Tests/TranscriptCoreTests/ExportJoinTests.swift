import Foundation
import Testing

@testable import TranscriptViewer

/// The order an export joins its groups in, and the ffmpeg arguments that join them.
struct ExportJoinTests {
    let open = URL(fileURLWithPath: "/movies/open-review.mp4")
    let other = URL(fileURLWithPath: "/movies/other-review.mp4")

    func group(
        _ name: String, _ ranges: [(Double, Double)], transition: GroupTransition = .cut,
        fade: Double = 0.5, linked: LinkedGroup? = nil
    ) -> ExportGroup {
        ExportGroup(
            name: name, ranges: ranges.map { ExportRange(start: $0.0, end: $0.1) },
            transition: transition, fadeSeconds: fade, links: linked.map { [$0] } ?? [])
    }

    @Test func aLinkCanSitBetweenTwoRangesOfOneGroup() {
        let mixed = ExportGroup(
            name: "1",
            items: [
                .range(ExportRange(start: 0, end: 2)),
                .link(.movie(other, group: "1")),
                .range(ExportRange(start: 8, end: 9)),
            ])
        let pieces = ExportJoin.pieces(
            groups: [mixed], movie: open,
            linkedRanges: { _, _ in [ExportRange(start: 3, end: 9)] })
        #expect(pieces.map(\.movie) == [open, other, open])
        #expect(pieces.map(\.seconds) == [2, 6, 1])
    }

    /// The bed mixed under a piece starts where that piece's sound starts in the joined movie:
    /// a crossfade overlaps it with the piece before, so a bed started at the sum of the pieces'
    /// lengths would skip by the fade at every switch (user, 2026-11-21).
    @Test func theBedsOffsetIsTheJoinedAudioStartOfEachPiece() {
        let pieces = [
            ExportJoin.Piece(
                movie: open, ranges: [ExportRange(start: 0, end: 2)], transition: nil,
                fadeSeconds: 0.5),
            ExportJoin.Piece(
                movie: other, ranges: [ExportRange(start: 3, end: 5)], transition: .fade,
                fadeSeconds: 0.5),
            ExportJoin.Piece(
                movie: open, ranges: [ExportRange(start: 8, end: 9)], transition: .fade,
                fadeSeconds: 0.5),
        ]
        #expect(ExportJoin.bedStarts(pieces) == [0, 1.5, 3])
    }

    @Test func aLinkedGroupFollowsTheGroupThatNamesIt() {
        let groups = [
            group("1", [(0, 5)]),
            group("2", [(10, 12)], transition: .fade, linked: .movie(other, group: "1")),
        ]
        let pieces = ExportJoin.pieces(
            groups: groups, movie: open,
            linkedRanges: { movie, name in
                movie == self.other && name == "1" ? [ExportRange(start: 3, end: 9)] : nil
            })
        #expect(pieces.map(\.movie) == [open, open, other])
        #expect(pieces.map(\.transition) == [nil, .fade, .fade])
        #expect(pieces.map(\.seconds) == [5, 2, 6])
        // An empty group adds nothing, and a link that is gone is skipped, not guessed.
        let sparse = [
            group("1", []),
            group("2", [(1, 2)], linked: .movie(other, group: "gone")),
        ]
        #expect(
            ExportJoin.pieces(groups: sparse, movie: open, linkedRanges: { _, _ in nil })
                .map(\.movie) == [open])
        // A link on the first group is still the first piece: nothing comes before it.
        let first = ExportJoin.pieces(
            groups: [group("1", [], transition: .fade, linked: .movie(other, group: "1"))],
            movie: open, linkedRanges: { _, _ in [ExportRange(start: 0, end: 4)] })
        #expect(first.map(\.movie) == [other])
        #expect(first.map(\.transition) == [nil])
    }

    @Test func onlyAnotherMovieOrAnEffectNeedsTheJoiningPass() {
        let cut = [group("1", [(0, 1)]), group("2", [(2, 3)])]
        let fading = [group("1", [(0, 1)]), group("2", [(2, 3)], transition: .fade)]
        #expect(
            !ExportJoin.joins(ExportJoin.pieces(groups: cut, movie: open), movie: open))
        #expect(ExportJoin.joins(ExportJoin.pieces(groups: fading, movie: open), movie: open))
        let linked = [group("1", [(0, 1)], linked: .movie(other, group: "1"))]
        #expect(
            ExportJoin.joins(
                ExportJoin.pieces(
                    groups: linked, movie: open,
                    linkedRanges: { _, _ in [ExportRange(start: 0, end: 4)] }), movie: open))
        // One piece is the single pass, whatever its transition says.
        #expect(
            !ExportJoin.joins(
                ExportJoin.pieces(groups: cut, movie: open).prefix(1).map { $0 }, movie: open))
        // Unless that piece is another movie: the single pass writes the open movie's seconds.
        #expect(
            ExportJoin.joins(
                [
                    ExportJoin.Piece(
                        movie: other, ranges: [ExportRange(start: 0, end: 4)], transition: nil,
                        fadeSeconds: 0.5)
                ], movie: open))
    }

    @Test func aCutConcatenatesAndTheOthersCrossfadeWithTheirOwnLength() {
        let pieces = [
            group("1", [(0, 4)]), group("2", [(0, 3)]),
            group("3", [(0, 2)], transition: .fade, fade: 0.8),
            group("4", [(0, 2)], transition: .fadeThroughBlack, fade: 1.0),
        ]
        let joined = ExportJoin.pieces(groups: pieces, movie: open)
        let files = joined.indices.map { URL(fileURLWithPath: "/w/piece-\($0).mp4") }
        let arguments = ExportJoin.arguments(
            pieces: joined, rendered: files, durations: joined.map(\.seconds),
            canvas: (1920, 1080), rate: 30, jingle: nil,
            output: URL(fileURLWithPath: "/w/out.mp4"))
        let filters = arguments[arguments.firstIndex(of: "-filter_complex")! + 1]
        // A cut concatenates, then lands on the same timebase as the crossfades after it.
        #expect(filters.contains("concat=n=2:v=1:a=1[vxt1][ax1];[vxt1]settb=1/30[vx1]"))
        // 4 + 3 = 7 s in, a 0.8 s fade starts at 6.2 s.
        #expect(filters.contains("xfade=transition=fade:duration=0.800:offset=6.200"))
        // The sound of the section being left keeps its level: the next piece's head is dropped
        // instead of fading the outgoing tail out (user, 2026-12-03).
        #expect(!filters.contains("acrossfade"))
        #expect(filters.contains("[a2]atrim=start=0.800,asetpts=PTS-STARTPTS[at2]"))
        #expect(filters.contains("concat=n=2:v=0:a=1[ax2]"))
        // 6.2 + 2 = 8.2 s in, a one-second fade through black starts at 7.2 s.
        #expect(filters.contains("xfade=transition=fadeblack:duration=1.000:offset=7.200"))
        #expect(filters.contains("scale=1920:1080:force_original_aspect_ratio=decrease"))
        #expect(arguments.last == "/w/out.mp4")
        #expect(ExportJoin.crossfade(.cut) == nil)
        #expect(ExportJoin.crossfade(.jingle) == "fade")
    }

    @Test func aJingleIsMixedUnderItsOwnBoundaryOnly() throws {
        let pieces = [
            group("1", [(0, 4)]),
            group("2", [(0, 4)], transition: .jingle, fade: 0.5),
            group("3", [(0, 4)], transition: .fade, fade: 0.5),
        ]
        let joined = ExportJoin.pieces(groups: pieces, movie: open)
        let files = joined.indices.map { URL(fileURLWithPath: "/w/piece-\($0).mp4") }
        let jingle = URL(fileURLWithPath: "/jingles/a.mp4")
        let with = ExportJoin.arguments(
            pieces: joined, rendered: files, durations: joined.map(\.seconds),
            canvas: (1920, 1080), rate: 30, jingle: jingle,
            output: URL(fileURLWithPath: "/w/out.mp4"))
        #expect(with.filter { $0 == jingle.path(percentEncoded: false) }.count == 1)
        let filters = with[with.firstIndex(of: "-filter_complex")! + 1]
        // The jingle lands where the crossfade starts (3.5 s) and mixes into that boundary.
        #expect(filters.contains("adelay=3500|3500[j0]"))
        #expect(filters.contains("amix=inputs=2:duration=first:normalize=0[aj0]"))
        // Without a jingle file the boundary still fades, and no input is added.
        let without = ExportJoin.arguments(
            pieces: joined, rendered: files, durations: joined.map(\.seconds),
            canvas: (1920, 1080), rate: 30, jingle: nil,
            output: URL(fileURLWithPath: "/w/out.mp4"))
        #expect(!without.contains("/jingles/a.mp4"))
        #expect(
            without[without.firstIndex(of: "-filter_complex")! + 1].contains(
                "xfade=transition=fade"))
    }

    /// A link carries its own animation for the boundary in front of it, and follows the group it
    /// sits in when it makes none (user, 2026-11-23).
    @Test func aLinkChoosesItsOwnTransition() {
        var fading = LinkedGroup.movie(other, group: "1")
        fading.transition = .fadeThroughBlack
        fading.fadeSeconds = 1.1
        let groups = [
            group("1", [(0, 5)]),
            ExportGroup(
                name: "2", items: [.range(ExportRange(start: 10, end: 12)), .link(fading)],
                transition: .cut),
        ]
        let pieces = ExportJoin.pieces(
            groups: groups, movie: open,
            linkedRanges: { _, _ in [ExportRange(start: 3, end: 9)] })
        #expect(pieces.map(\.transition) == [nil, .cut, .fadeThroughBlack])
        #expect(pieces.map(\.fadeSeconds) == [0.5, 0.5, 1.1])
        // With no choice of its own, the link follows its group's animation and length.
        let plain = ExportGroup(
            name: "2",
            items: [
                .range(ExportRange(start: 10, end: 12)), .link(.movie(other, group: "1")),
            ], transition: .fade, fadeSeconds: 0.9)
        let following = ExportJoin.pieces(
            groups: [group("1", [(0, 5)]), plain], movie: open,
            linkedRanges: { _, _ in [ExportRange(start: 3, end: 9)] })
        #expect(following.map(\.transition) == [nil, .fade, .fade])
        #expect(following.map(\.fadeSeconds) == [0.5, 0.9, 0.9])
    }

    /// Each interval carries its own animation, not the group (user, 2026-11-20, goal 7): the
    /// range after a fade fades even when its group cuts, and a range with no choice follows
    /// the group.
    @Test func eachRangeChoosesItsOwnTransition() {
        var fading = ExportRange(start: 10, end: 12, transition: .fade, fadeSeconds: 0.8)
        let plain = ExportRange(start: 20, end: 22)
        let group = ExportGroup(
            name: "1",
            items: [.range(ExportRange(start: 0, end: 2)), .range(fading), .range(plain)])
        let pieces = ExportJoin.pieces(groups: [group], movie: open)
        #expect(pieces.count == 3)
        #expect(pieces.map(\.transition) == [nil, .fade, .cut])
        #expect(pieces.map(\.fadeSeconds) == [0.5, 0.8, 0.5])
        // The group's own choice still applies where a range makes none.
        let faded = ExportGroup(
            name: "1",
            items: [.range(ExportRange(start: 0, end: 2)), .range(plain)],
            transition: .fadeThroughBlack, fadeSeconds: 1.2)
        #expect(
            ExportJoin.pieces(groups: [faded], movie: open).map(\.transition)
                == [nil, .fadeThroughBlack])
        // A group that cuts everywhere still skips the join pass.
        fading.transition = nil
        let cutting = ExportGroup(
            name: "1", items: [.range(ExportRange(start: 0, end: 2)), .range(fading)])
        #expect(!ExportJoin.joins(ExportJoin.pieces(groups: [cutting], movie: open), movie: open))
        fading.transition = .fade
        let fadingAgain = ExportGroup(
            name: "1",
            items: [.range(ExportRange(start: 0, end: 2)), .range(fading)])
        #expect(
            ExportJoin.joins(ExportJoin.pieces(groups: [fadingAgain], movie: open), movie: open))
    }

    /// A movie dropped between the ranges plays whole where it lands (user, 2026-11-20, goal 6).
    @Test func aDroppedMoviePlaysBetweenTheRanges() {
        let dropped = URL(fileURLWithPath: "/movies/dropped.mp4")
        let group = ExportGroup(
            name: "1",
            items: [
                .range(ExportRange(start: 0, end: 2)),
                .movie(InsertedMovie(url: dropped, duration: 7.5)),
                .range(ExportRange(start: 20, end: 22)),
            ])
        let pieces = ExportJoin.pieces(groups: [group], movie: open)
        #expect(pieces.map(\.movie) == [open, dropped, open])
        #expect(pieces.map(\.seconds) == [2, 7.5, 2])
        #expect(pieces[1].ranges.map(\.start) == [0])
        #expect(pieces[1].ranges.map(\.end) == [7.5])
        // Another movie in the group asks for the joining pass.
        #expect(ExportJoin.joins(pieces, movie: open))
        // A dropped movie with no length adds nothing.
        let unreadable = ExportGroup(
            name: "1",
            items: [
                .range(ExportRange(start: 0, end: 2)),
                .movie(InsertedMovie(url: dropped, duration: 0)),
            ])
        #expect(ExportJoin.pieces(groups: [unreadable], movie: open).count == 1)
    }

    /// The dropped movie and each range's own animation survive a save and read back, in order.
    @Test func groupsSaveTheirRangesTransitionsAndDroppedMovies() throws {
        let folder = try transcriptTestWorkRoot().appending(path: "groups-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: folder) } }
        let movie = folder.appending(path: "2026-01-01_00-00-00_JST_own-review.mp4")
        try Data("movie".utf8).write(to: movie)
        let dropped = folder.appending(path: "dropped.mp4")
        let group = ExportGroup(
            name: "1",
            items: [
                .range(ExportRange(start: 0, end: 2, transition: .fade, fadeSeconds: 0.9)),
                .movie(InsertedMovie(url: dropped, duration: 7.5)),
                .range(ExportRange(start: 20, end: 22)),
            ])
        LoopClipFiles.saveGroups([group], for: movie)
        let saved = LoopClipFiles.savedGroups(of: movie)
        #expect(saved.count == 1)
        #expect(saved[0].items.map(\.range?.start) == [0, nil, 20])
        #expect(saved[0].items[0].range?.transition == .fade)
        #expect(saved[0].items[0].range?.fadeSeconds == 0.9)
        #expect(saved[0].items[1].inserted?.url == dropped)
        #expect(saved[0].items[1].inserted?.duration == 7.5)
        #expect(saved[0].items[2].range?.transition == nil)
    }
}
