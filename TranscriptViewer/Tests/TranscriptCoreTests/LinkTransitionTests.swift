import Foundation
import Testing

@testable import TranscriptCore
@testable import TranscriptViewer

/// A linked other-movie group's own transition: the panel sets it, and both the playback order
/// and the written movie meet that group with it, whatever the group it sits in says
/// (user, 2026-11-23).
@MainActor
struct LinkTransitionTests {
    struct Fixture {
        let root: URL
        let open: URL
        let other: URL

        @MainActor
        init() throws {
            root = try transcriptTestWorkRoot().appending(
                path: "link-transition-\(UUID().uuidString)")
            try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
            open = root.appending(path: "a-review.mp4")
            other = root.appending(path: "b-review.mp4")
            for url in [open, other] { try Data().write(to: url) }
            // The other movie's group 1: 3–5 s.
            let writer = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
            writer.open(other)
            writer.ranges = [ExportRange(start: 3, end: 5)]
            writer.saveGroups()
        }

        func remove() throws { try FileManager.default.removeItem(at: root) }
    }

    /// The model the user edits: the open movie's group 1 is 0–2 s, then the other movie's group.
    private func model(_ fixture: Fixture) -> (ExportModel, UUID) {
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(fixture.open)
        model.ranges = [ExportRange(start: 0, end: 2)]
        model.addLink(.movie(fixture.other, group: "1"))
        let link = model.items.compactMap(\.link).first
        return (model, link?.id ?? UUID())
    }

    @Test func theLinksOwnTransitionReachesThePlaybackOrder() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let (model, id) = self.model(fixture)
        model.setTransition(.fadeThroughBlack, forLink: id)
        model.setFadeSeconds(0.8, forLink: id)

        let pieces = model.joinPieces
        #expect(pieces.map(\.movie) == [fixture.open, fixture.other])
        #expect(pieces.map(\.transition) == [nil, .fadeThroughBlack])
        #expect(pieces.map(\.fadeSeconds) == [0.5, 0.8])
    }

    @Test func theLinksOwnTransitionReachesTheWrittenMovie() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let (model, id) = self.model(fixture)
        model.setTransition(.fade, forLink: id)
        model.setFadeSeconds(0.6, forLink: id)

        let pieces = model.pieces()
        #expect(ExportJoin.joins(pieces, movie: fixture.open))
        let arguments = ExportJoin.arguments(
            pieces: pieces,
            rendered: pieces.indices.map { _ in URL(fileURLWithPath: "/dev/null") },
            durations: pieces.map(\.seconds), canvas: (1920, 1080), rate: 30,
            jingle: nil, output: URL(fileURLWithPath: "/dev/null"))
        let filters = arguments.joined(separator: " ")
        #expect(filters.contains("xfade=transition=fade:duration=0.600:offset=1.400"))
    }

    /// A link with no say of its own still follows the group it sits in, and the group's fade
    /// length with it.
    @Test func aLinkWithoutItsOwnTransitionFollowsItsGroup() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let (model, _) = self.model(fixture)
        model.setTransition(.jingle)
        model.setFadeSeconds(1.2)

        let pieces = model.joinPieces
        #expect(pieces.map(\.transition) == [nil, .jingle])
        // The first piece has no boundary, but it still carries the group's length.
        #expect(pieces.map(\.fadeSeconds) == [1.2, 1.2])
    }

    /// The setting is kept in the movie's own sidecar, so reopening the movie shows it again.
    @Test func theLinksOwnTransitionSurvivesReopeningTheMovie() throws {
        let fixture = try Fixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let (model, id) = self.model(fixture)
        model.setTransition(.jingle, forLink: id)
        model.setFadeSeconds(0.9, forLink: id)

        let reopened = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        reopened.open(fixture.open)
        let link = reopened.items.compactMap(\.link).first
        #expect(link?.transition == .jingle)
        #expect(link?.fadeSeconds == 0.9)
        #expect(reopened.joinPieces.map(\.transition) == [nil, .jingle])
    }
}
