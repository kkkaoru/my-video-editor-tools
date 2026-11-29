import Foundation
import SwiftUI
import Testing
import ViewInspector

@testable import TranscriptViewer

/// A group's switching effect, fade length and linked group: set from the panel, kept in the
/// movie's `.export-groups.json`, and read back when the movie is opened again.
@MainActor
struct GroupEffectTests {
    /// A scratch folder inside the repository's ignored work area, holding a stand-in movie.
    struct Fixture {
        let root: URL
        let movie: URL
        let other: URL

        init() throws {
            root = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
                .appending(path: "edits/work/tv-state/group-effect-\(UUID().uuidString)")
            try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
            movie = root.appending(path: "a-review.mp4")
            other = root.appending(path: "b-review.mp4")
            for url in [movie, other] { try Data().write(to: url) }
        }

        func remove() throws { try FileManager.default.removeItem(at: root) }
    }

    @Test func theEffectFadeAndLinkSurviveReopeningTheMovie() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 1, end: 2)]
        model.addGroup()
        #expect(model.groups.count == 2)
        model.setTransition(.fadeThroughBlack)
        // Longer than the encoder joins cleanly: kept at its maximum, not silently accepted.
        model.setFadeSeconds(9)
        model.setLinked(.movie(fixture.other, group: "1"))
        model.saveGroups()

        let reopened = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        reopened.open(fixture.movie)
        #expect(reopened.groups.count == 2)
        #expect(reopened.groups[1].transition == .fadeThroughBlack)
        #expect(reopened.groups[1].fadeSeconds == 3)
        #expect(reopened.groups[1].links == [.movie(fixture.other, group: "1")])
        // The group before it keeps its own plain cut.
        #expect(reopened.groups[0].transition == .cut)
        reopened.selectGroup(at: 1)
        reopened.setLinked(nil)
        #expect(
            LoopClipFiles.savedGroups(of: fixture.movie)[1].links.isEmpty)
    }

    @Test func linksKeepTheirPlaceBetweenRangesAndSurviveReopening() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let third = fixture.root.appending(path: "c-review.mp4")
        try Data().write(to: third)
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 1, end: 2), ExportRange(start: 5, end: 6)]
        model.addLink(.movie(fixture.other, group: "1"))
        // Dragged between the two ranges, then a second link after them.
        model.move(from: IndexSet(integer: 2), to: 1)
        model.addLink(.movie(third, group: "1"))
        #expect(model.ranges.map(\.start) == [1, 5])
        model.saveGroups()

        let reopened = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        reopened.open(fixture.movie)
        #expect(reopened.ranges.map(\.start) == [1, 5])
        #expect(
            reopened.items.map { $0.link == nil ? "range" : $0.link!.movie.lastPathComponent }
                == ["range", "b-review.mp4", "range", "c-review.mp4"])
    }

    /// A link's own animation survives reopening, and an older file without one keeps following
    /// its group (user, 2026-11-23).
    @Test func aLinksOwnTransitionSurvivesReopeningTheMovie() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 1, end: 2)]
        model.setTransition(.fade)
        model.addLink(.movie(fixture.other, group: "1"))
        let link = try #require(model.items.compactMap(\.link).first)
        // The link has no choice of its own yet: its group's fade applies.
        #expect(link.transition == nil)
        model.setTransition(.jingle, forLink: link.id)
        model.setFadeSeconds(0.8, forLink: link.id)
        model.saveGroups()

        let reopened = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        reopened.open(fixture.movie)
        let saved = try #require(reopened.items.compactMap(\.link).first)
        #expect(saved.transition == .jingle)
        #expect(saved.fadeSeconds == 0.8)
        // Back to following the group: the choice is cleared, the group's fade is not copied in.
        reopened.setTransition(nil, forLink: saved.id)
        reopened.saveGroups()
        let cleared = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        cleared.open(fixture.movie)
        #expect(cleared.items.compactMap(\.link).first?.transition == nil)
        #expect(cleared.groups[0].transition == .fade)
    }

    @Test func theLinkRowShowsTheOtherMoviesDateAndTheGroupsOwnTimes() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let other = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        other.open(fixture.other)
        other.ranges = [ExportRange(start: 4, end: 6)]
        other.saveGroups()

        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 1, end: 2), ExportRange(start: 8, end: 9)]
        model.addLink(.movie(fixture.other, group: "1"))
        let view = ExportPanel(session: PlaybackSession(export: model))
        // The row names the other movie and that group's times on the original video.
        #expect(throws: Never.self) { try view.inspect().find(text: "b-review") }
        #expect(throws: Never.self) {
            try view.inspect().find(text: "グループ 1・00:04.000 – 00:06.000")
        }
        // A link is dragged like a range: here it goes to the top of the group.
        try view.inspect().find(ViewType.ForEach.self).callOnMove(IndexSet(integer: 2), 0)
        #expect(model.items.first?.link == .movie(fixture.other, group: "1"))
    }

    @Test func aMissingLinkedGroupIsNamedBeforeAnyRendering() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 1, end: 2)]
        // The other movie has no saved group called "9".
        model.setLinked(.movie(fixture.other, group: "9"))
        #expect(model.linkedProblem()?.contains("9") == true)
        model.setLinked(.movie(fixture.other, group: ""))
        #expect(model.linkedProblem()?.contains("b-review") == true)
        model.setLinked(nil)
        #expect(model.linkedProblem() == nil)
    }

    @Test func theJoinedPiecesCoverEveryGroupAndItsLink() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let other = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        other.open(fixture.other)
        other.ranges = [ExportRange(start: 4, end: 6)]
        other.saveGroups()

        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 1, end: 2)]
        model.setTransition(.fade)
        model.setLinked(.movie(fixture.other, group: other.groups[0].name))
        let pieces = model.pieces()
        #expect(pieces.map(\.movie) == [fixture.movie, fixture.other])
        #expect(pieces.map(\.transition) == [nil, .fade])
        #expect(pieces.map(\.seconds) == [1, 2])
        #expect(ExportJoin.joins(pieces, movie: fixture.movie))
    }

    /// The picture a group was exported with is kept with the group: selecting it again restores
    /// the choice instead of the app's default (user, 2026-11-30).
    @Test func theGroupsExportPictureSurvivesReopeningTheMovie() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(fixture.movie)
        model.ranges = [ExportRange(start: 1, end: 2)]
        model.highQuality = false
        model.outputs720p = false
        model.saveGroups()

        let reopened = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        reopened.open(fixture.movie)
        reopened.selectGroup(at: 0)
        #expect(!reopened.highQuality)
        #expect(!reopened.outputs720p)
        // A group saved without a choice keeps the app's default, both on.
        let plain = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        plain.open(fixture.other)
        #expect(plain.highQuality)
        #expect(plain.outputs720p)
    }
}
