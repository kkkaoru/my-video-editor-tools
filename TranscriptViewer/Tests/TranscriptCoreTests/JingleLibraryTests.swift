import AppKit
import Foundation
import SwiftUI
import Testing
import ViewInspector

@testable import TranscriptCore
@testable import TranscriptViewer

/// A synthetic jingle library; never an imported movie.
struct JingleFixture {
    let root: URL

    init() throws {
        root = try transcriptTestWorkRoot().appending(
            path: "jingle-\(UUID().uuidString)/edits/jingle-library", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }

    @discardableResult
    func add(
        id: String = "e3af4e3b77c7", title: String = "A FEW MOMENTS LATER",
        record: ((inout [String: Any]) -> Void)? = nil
    ) throws -> URL {
        let folder = root.appending(path: id, directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try Data("movie".utf8).write(to: folder.appending(path: "\(id).mp4"))
        try BGMFixture.png().write(to: folder.appending(path: "\(id).jpg"))
        var value: [String: Any] = [
            "version": 1, "id": id, "title": title, "duration": 1.904, "width": 1080,
            "height": 1920, "sha256": id, "source": "/x.mp4", "movie": "\(id).mp4",
            "thumbnail": "\(id).jpg",
        ]
        record?(&value)
        try JSONSerialization.data(withJSONObject: value).write(
            to: folder.appending(path: "jingle.json"))
        return folder
    }

    func remove() throws {
        try FileManager.default.removeItem(
            at: root.deletingLastPathComponent().deletingLastPathComponent())
    }
}

struct JingleLibraryTests {
    @Test func loadsValidJinglesAndReportsEachUnreadableFolder() throws {
        let fixture = try JingleFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        try fixture.add(id: "000000000001", title: "Airhorn")
        try fixture.add(id: "bad-version1") { $0["version"] = 2 }
        try fixture.add(id: "wrong-id-001") { $0["id"] = "other" }
        try fixture.add(id: "no-length-01") { $0["duration"] = 0 }
        try fixture.add(id: "nested-00001") { $0["movie"] = "../x.mp4" }
        let linked = try fixture.add(id: "linked-00001")
        try FileManager.default.removeItem(at: linked.appending(path: "linked-00001.mp4"))
        try FileManager.default.createSymbolicLink(
            at: linked.appending(path: "linked-00001.mp4"),
            withDestinationURL: fixture.root.appending(path: "e3af4e3b77c7/e3af4e3b77c7.mp4"))
        try FileManager.default.createDirectory(
            at: fixture.root.appending(path: ".partial-x"), withIntermediateDirectories: true)

        let loaded = JingleLibrary.load(in: fixture.root)

        #expect(loaded.jingles.map(\.id) == ["e3af4e3b77c7", "000000000001"])
        #expect(loaded.jingles[0].duration == 1.904)
        #expect(loaded.jingles[0].width == 1080)
        #expect(loaded.jingles[0].movieURL.lastPathComponent == "e3af4e3b77c7.mp4")
        #expect(
            loaded.issues == [
                "bad-version1", "linked-00001", "nested-00001", "no-length-01", "wrong-id-001",
            ])
        #expect(JingleLibrary.load(in: fixture.root.appending(path: "missing")).jingles.isEmpty)
        #expect(JingleLibrary.load(in: fixture.root.appending(path: "missing")).issues.isEmpty)
    }

    @Test func rootIsTheCheckoutEditFolderOnlyForADistApp() throws {
        let fixture = try JingleFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let checkout = fixture.root.deletingLastPathComponent().deletingLastPathComponent()
        let app = checkout.appending(path: "TranscriptViewer/dist/TranscriptViewer.app")
        try FileManager.default.createDirectory(at: app, withIntermediateDirectories: true)

        #expect(
            JingleLibrary.root(near: app)?.standardizedFileURL == fixture.root.standardizedFileURL)
        #expect(JingleLibrary.root(near: checkout.appending(path: "Other.app")) == nil)

        // The jingle a jingle transition mixes under the join: the library's first.
        #expect(JingleLibrary.firstMovieURL(near: app) == nil)
        let folder = try fixture.add()
        #expect(
            JingleLibrary.firstMovieURL(near: app)
                == folder.appending(path: "e3af4e3b77c7.mp4"))
        #expect(JingleLibrary.firstMovieURL(near: checkout.appending(path: "Other.app")) == nil)
    }

    @Test func aRecordTooLargeToReadIsAnIssueNotACrash() throws {
        let fixture = try JingleFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let folder = try fixture.add(id: "large-000001")
        try Data(repeating: UInt8(ascii: " "), count: 65_537).write(
            to: folder.appending(path: "jingle.json"))
        let loaded = JingleLibrary.load(in: fixture.root)
        #expect(loaded.jingles.isEmpty)
        #expect(loaded.issues == ["large-000001"])
    }

    @MainActor @Test func theWindowListsPreviewsRevealsAndCopies() throws {
        let fixture = try JingleFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try fixture.add()
        try fixture.add(id: "000000000001", title: "Airhorn") { $0["thumbnail"] = "missing.jpg" }
        var revealed: URL?
        var copied: String?
        let model = JingleLibraryModel(root: fixture.root)
        model.reveal = { revealed = $0 }
        model.copy = { copied = $0 }
        let view = JingleLibraryView(model: model)
        try view.inspect().navigationSplitView().callOnAppear()
        let jingle = try #require(model.jingles.first)

        #expect(model.issues == ["000000000001"])
        #expect(jingle.title == "A FEW MOMENTS LATER")
        #expect(JingleLibraryView.facts(jingle) == "1.9秒 · 1080×1920")
        #expect(
            try view.inspect().find(text: "A FEW MOMENTS LATER").string() == "A FEW MOMENTS LATER")
        #expect(try view.inspect().find(text: "読み込めないジングル 1 件").string() == "読み込めないジングル 1 件")
        model.selectedID = jingle.id
        #expect(model.playingID == jingle.id)
        #expect(throws: Never.self) { try view.inspect().find(AudioControls.self) }
        try view.detail(jingle).inspect().find(button: "一時停止").tap()
        #expect(model.playingID == nil)
        try view.detail(jingle).inspect().find(button: "再生").tap()
        #expect(model.playingID == jingle.id)
        try view.detail(jingle).inspect().find(button: "Reveal Finder").tap()
        #expect(revealed == jingle.movieURL)
        try view.detail(jingle).inspect().find(button: "Copy Path").tap()
        #expect(copied == jingle.movieURL.path(percentEncoded: false))
        model.selectedID = nil
        #expect(try view.inspect().find(text: "ジングルを選択してください").string() == "ジングルを選択してください")
        #expect(
            try JingleLibraryView(model: JingleLibraryModel(root: nil)).inspect()
                .find(text: "ジングルライブラリが見つかりません").string() == "ジングルライブラリが見つかりません")
        #expect(throws: Never.self) {
            try view.thumbnail(jingle).inspect().find(ViewType.Image.self)
        }
        try FileManager.default.removeItem(at: jingle.thumbnailURL)
        #expect(
            try view.thumbnail(jingle).inspect().find(ViewType.Image.self).actualImage().name()
                == "film")
        model.player.replaceCurrentItem(with: nil)
    }
}
