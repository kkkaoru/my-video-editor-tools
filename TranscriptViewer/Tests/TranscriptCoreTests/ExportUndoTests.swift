import Foundation
import Testing
import TranscriptCore

@testable import TranscriptViewer

/// ⌘Z takes a clip edit back and ⇧⌘Z puts it back: the group list on screen and the sidecar
/// beside the movie follow both (user, 2026-12-02).
@MainActor
struct ExportUndoTests {

    /// A model on a throwaway movie, with the undo manager a window would hand it.
    private func fixture() throws -> (model: ExportModel, root: URL, undo: UndoManager) {
        let root = try transcriptTestWorkRoot()
            .appending(path: "export-undo-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let movie = root.appending(path: "movie.mp4")
        try Data("movie".utf8).write(to: movie)
        let model = ExportModel(exporter: { _, _ in }, space: ExportModelTests.roomy)
        model.open(movie)
        // A window groups by event; here each edit closes its own group.
        let undo = UndoManager()
        undo.groupsByEvent = false
        model.undoManager = undo
        return (model, root, undo)
    }

    private func edit(_ undo: UndoManager, _ change: () -> Void) {
        undo.beginUndoGrouping()
        change()
        undo.endUndoGrouping()
    }

    /// What the sidecar beside the model's movie holds now.
    private func saved(_ model: ExportModel) throws -> [ExportGroup] {
        LoopClipFiles.savedGroups(of: try #require(model.movie))
    }

    private func starts(_ model: ExportModel) throws -> [[Double]] {
        try saved(model).map { $0.ranges.map(\.start) }
    }

    @Test func undoRemovesAnAddedRangeAndRedoPutsItBack() throws {
        let (model, root, undo) = try fixture()
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        model.markStart(at: 1)
        edit(undo) { model.markEnd(at: 3) }
        #expect(try starts(model) == [[1]])
        #expect(undo.undoActionName == "区間を追加")

        undo.undo()
        #expect(model.ranges.isEmpty)
        #expect(try starts(model) == [[]])

        undo.redo()
        #expect(model.ranges.map(\.start) == [1])
        #expect(model.ranges.map(\.end) == [3])
        #expect(try starts(model) == [[1]])
    }

    @Test func undoRestoresARemovedRange() throws {
        let (model, root, undo) = try fixture()
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        model.markStart(at: 1)
        edit(undo) { model.markEnd(at: 3) }
        model.markStart(at: 5)
        edit(undo) { model.markEnd(at: 7) }
        let second = try #require(model.ranges.last)
        edit(undo) { model.remove(second) }
        #expect(model.ranges.map(\.start) == [1])
        #expect(undo.undoActionName == "区間を削除")

        undo.undo()
        #expect(model.ranges.map(\.start) == [1, 5])
        #expect(try starts(model) == [[1, 5]])

        undo.redo()
        #expect(model.ranges.map(\.start) == [1])
        #expect(try starts(model) == [[1]])
    }

    @Test func undoReversesAReorder() throws {
        let (model, root, undo) = try fixture()
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        model.markStart(at: 1)
        edit(undo) { model.markEnd(at: 3) }
        model.markStart(at: 5)
        edit(undo) { model.markEnd(at: 7) }
        edit(undo) { model.move(from: IndexSet(integer: 0), to: 2) }
        #expect(model.ranges.map(\.start) == [5, 1])
        #expect(undo.undoActionName == "並べ替え")

        undo.undo()
        #expect(model.ranges.map(\.start) == [1, 5])
        #expect(try starts(model) == [[1, 5]])

        undo.redo()
        #expect(model.ranges.map(\.start) == [5, 1])
        #expect(try starts(model) == [[5, 1]])
    }

    @Test func undoRestoresARemovedGroupAndUndoWalksBackThroughEdits() throws {
        let (model, root, undo) = try fixture()
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        edit(undo) { model.addGroup() }
        #expect(model.groups.map(\.name) == ["1", "2"])
        #expect(model.selectedGroupIndex == 1)
        edit(undo) { model.removeGroup(at: 1) }
        #expect(model.groups.map(\.name) == ["1"])
        #expect(undo.undoActionName == "グループを削除")

        undo.undo()
        #expect(model.groups.map(\.name) == ["1", "2"])
        #expect(try saved(model).map(\.name) == ["1", "2"])

        undo.undo()
        #expect(model.groups.map(\.name) == ["1"])
        #expect(model.selectedGroupIndex == 0)
        #expect(try saved(model).map(\.name) == ["1"])

        undo.redo()
        undo.redo()
        #expect(model.groups.map(\.name) == ["1"])
        #expect(try saved(model).map(\.name) == ["1"])
        #expect(undo.canUndo)
    }
}
