import Foundation
import Testing

@testable import TranscriptCore

@Suite("SELibraryTests")
struct SELibraryTests {
    private func makeRoot() throws -> URL {
        let root = try transcriptTestWorkRoot()
            .appending(path: "se-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        return root
    }

    private func write(_ text: String, to url: URL) throws {
        try Data(text.utf8).write(to: url)
    }

    private func index(_ entries: String) -> String {
        "{\"version\":1,\"sounds\":[\(entries)]}"
    }

    private let decision = """
        {"id":"button-decision1","title":"決定ボタンを押す1","description":"ピッ。",
         "category":"button","page":"https://soundeffect-lab.info/sound/button/"}
        """
    private let slash = """
        {"id":"battle2-slash1","title":"斬撃1","description":"鋭い",
         "category":"battle2","page":"https://soundeffect-lab.info/sound/battle/battle2.html"}
        """

    @Test func theIndexListsItsSoundsWithTheirAudio() throws {
        let root = try makeRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        try write(index("\(decision),\(slash)"), to: root.appending(path: "index.json"))
        try write("one", to: root.appending(path: "button-decision1.mp3"))
        try write("two", to: root.appending(path: "battle2-slash1.mp3"))

        let (sounds, issues) = SELibrary.load(in: root)
        #expect(issues.isEmpty)
        #expect(sounds.map(\.id) == ["button-decision1", "battle2-slash1"])
        #expect(sounds[0].title == "決定ボタンを押す1")
        #expect(sounds[0].description == "ピッ。")
        #expect(sounds[0].category == "button")
        #expect(sounds[0].audioURL.lastPathComponent == "button-decision1.mp3")
        #expect(sounds[1].pageURL?.lastPathComponent == "battle2.html")
    }

    @Test func aSoundWithoutItsAudioIsNamedNotListed() throws {
        let root = try makeRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        try write(index("\(decision),\(slash)"), to: root.appending(path: "index.json"))
        try write("one", to: root.appending(path: "button-decision1.mp3"))

        let (sounds, issues) = SELibrary.load(in: root)
        #expect(sounds.map(\.id) == ["button-decision1"])
        #expect(issues == ["battle2-slash1"])
    }

    @Test func aMissingOrUnreadableIndexIsAnEmptyLibrary() throws {
        let root = try makeRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        #expect(SELibrary.load(in: root).sounds.isEmpty)
        #expect(SELibrary.load(in: root).issues.count == 1)
        try write("{\"version\":2,\"sounds\":[]}", to: root.appending(path: "index.json"))
        #expect(SELibrary.load(in: root).sounds.isEmpty)
    }

    @Test func everyQueryWordMustMatchAndTheCategoriesKeepTheirOrder() throws {
        let root = try makeRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        try write(index("\(decision),\(slash)"), to: root.appending(path: "index.json"))
        try write("one", to: root.appending(path: "button-decision1.mp3"))
        try write("two", to: root.appending(path: "battle2-slash1.mp3"))
        let sounds = SELibrary.load(in: root).sounds

        #expect(SELibrary.search(sounds, query: "斬撃").map(\.id) == ["battle2-slash1"])
        #expect(SELibrary.search(sounds, query: "battle2 鋭い").map(\.id) == ["battle2-slash1"])
        #expect(SELibrary.search(sounds, query: "battle2 決定").isEmpty)
        #expect(SELibrary.search(sounds, query: "  ").count == 2)
        #expect(SELibrary.categories(sounds) == ["button", "battle2"])
        #expect(SELibrary.track(id: "button-decision1", in: sounds)?.audioURL == sounds[0].audioURL)
        #expect(SELibrary.track(id: "nope", in: sounds) == nil)
    }

    @Test func theConfiguredRootMustBeAnAbsoluteUnlinkedDirectory() throws {
        let root = try makeRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let config = root.appending(path: "se-library.json")

        try write("{\"version\":1,\"root\":\"/Volumes/x/se\"}", to: config)
        #expect(SELibrary.configuredRoot(config)?.path == "/Volumes/x/se")

        try write("{\"version\":1,\"root\":\"relative/se\"}", to: config)
        #expect(SELibrary.configuredRoot(config) == nil)

        try write("{\"version\":1,\"root\":\"/Volumes/x/private/se\"}", to: config)
        #expect(SELibrary.configuredRoot(config) == nil)

        try write("{\"version\":2,\"root\":\"/Volumes/x/se\"}", to: config)
        #expect(SELibrary.configuredRoot(config) == nil)
    }
}
