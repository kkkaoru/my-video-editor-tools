import Foundation
import Testing

@testable import CaptionRender
@testable import TranscriptCore

struct SubtitlePresetTests {
    @Test func theCatalogRegistersUniqueStylesColourSetsAndCombinations() {
        let ids = SubtitlePresets.all.map(\.id)
        #expect(Set(ids).count == ids.count)
        #expect(!SubtitlePresets.entries(of: .style).isEmpty)
        #expect(!SubtitlePresets.entries(of: .colours).isEmpty)
        #expect(!SubtitlePresets.entries(of: .combination).isEmpty)
        #expect(SubtitlePresets.preset(SubtitlePresets.defaultID)?.id == "style20")
        #expect(SubtitlePresets.preset("no-such-preset") == nil)
    }

    @Test func everyPresetDrawsAValidStyleThatCarriesItsOwnColours() throws {
        for preset in SubtitlePresets.all {
            let style = preset.appliedStyle
            try style.validate()
            #expect(style.gradientTop == preset.colours.top)
            #expect(style.gradientBottom == preset.colours.bottom)
            #expect(style.shadowOpacity == preset.colours.shadowOpacity)
            #expect(style.fontName == preset.style.fontName)
            #expect(preset.appliedShadow.colour == preset.colours.shadow)
        }
    }

    @Test func aCombinationKeepsItsStyleAndTakesTheOtherColourSet() {
        let combo = SubtitlePresets.preset("large-sunset")
        let style = SubtitlePresets.preset("large")
        let colours = SubtitlePresets.preset("sunset")
        #expect(combo?.style.fontSize == style?.style.fontSize)
        #expect(combo?.colours == colours?.colours)
        #expect(combo?.kind == .combination)
    }

    @Test func aPresetsColoursDressEverySpeaker() throws {
        let preset = try #require(SubtitlePresets.preset("rose"))
        let fills = preset.speakerFills(["A", "B"])
        #expect(Set(fills.keys) == ["A", "B"])
        #expect(fills["A"]?.top == preset.colours.top)
        #expect(fills["A"]?.gradient == preset.colours.gradient)
    }

    @Test func theSelectionLivesBesideTheMovie() throws {
        let folder = try transcriptTestWorkRoot()
            .appending(path: "subtitle-preset-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let movie = folder.appending(path: "a-review.mp4")
        try Data("movie".utf8).write(to: movie)
        #expect(try SubtitlePresetStore.load(beside: movie) == nil)

        let preset = try #require(SubtitlePresets.preset("large-mint"))
        try SubtitlePresetStore.save(SubtitlePresetSelection(preset), beside: movie)
        let url = SubtitlePresetStore.url(beside: movie)
        #expect(url.lastPathComponent == "a-review.subtitle-preset.json")

        let stored = try #require(try SubtitlePresetStore.load(beside: movie))
        #expect(stored.preset == "large-mint")
        #expect(stored.name == preset.name)
        #expect(stored.style == preset.appliedStyle)
        #expect(stored.colours == preset.colours)
        #expect(stored.resolved?.id == "large-mint")
    }

    @Test func anotherVersionsSelectionIsRefused() throws {
        let folder = try transcriptTestWorkRoot()
            .appending(path: "subtitle-preset-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let movie = folder.appending(path: "a-review.mp4")
        try Data("movie".utf8).write(to: movie)
        let preset = SubtitlePresets.standard
        let encoder = JSONEncoder()
        let data = try encoder.encode(SubtitlePresetSelection(preset))
        var object = try #require(
            JSONSerialization.jsonObject(with: data) as? [String: Any])
        object["version"] = 2
        try JSONSerialization.data(withJSONObject: object)
            .write(to: SubtitlePresetStore.url(beside: movie))
        #expect(throws: CocoaError.self) { try SubtitlePresetStore.load(beside: movie) }
    }
}

/// The presets a person adds in the viewer: kept in the app's defaults, removable, and drawn by
/// the draft while it is adjusted (user, 2026-11-24).
struct UserSubtitlePresetTests {
    /// A defaults domain of this test's own, removed when the test ends.
    private func scratchDefaults() throws -> (UserDefaults, String) {
        let suite = "UserSubtitlePresetTests-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defaults.removePersistentDomain(forName: suite)
        return (defaults, suite)
    }

    @Test func anAddedPresetIsListedAndRemovable() throws {
        let (defaults, suite) = try scratchDefaults()
        defer { defaults.removePersistentDomain(forName: suite) }
        var draft = SubtitlePresetDraft()
        draft.name = "あお"
        draft.fontSize = 96
        let id = UserSubtitlePresets.identifier(for: draft.name, in: SubtitlePresets.all)
        let preset = draft.preset(id: id)
        UserSubtitlePresets.add(preset, to: defaults)
        #expect(UserSubtitlePresets.presets(from: defaults).map(\.id) == [id])
        #expect(SubtitlePresets.all.contains { $0.id == id } == false)
        // Adding it twice keeps one copy; removing it leaves none.
        UserSubtitlePresets.add(preset, to: defaults)
        #expect(UserSubtitlePresets.presets(from: defaults).count == 1)
        UserSubtitlePresets.remove(id: id, from: defaults)
        #expect(UserSubtitlePresets.presets(from: defaults).isEmpty)
    }

    @Test func anAddedPresetIsRemovableAndAShippedOneIsNot() throws {
        let (defaults, suite) = try scratchDefaults()
        defer { defaults.removePersistentDomain(forName: suite) }
        var draft = SubtitlePresetDraft()
        draft.name = "みどり"
        let preset = draft.preset(id: "custom-midori")
        // The 字幕 window's menu and swipe ask this one question before they offer 削除.
        #expect(!UserSubtitlePresets.isRemovable(preset.id, from: defaults))
        #expect(!UserSubtitlePresets.isRemovable(SubtitlePresets.defaultID, from: defaults))
        UserSubtitlePresets.add(preset, to: defaults)
        #expect(UserSubtitlePresets.isRemovable(preset.id, from: defaults))
        #expect(!UserSubtitlePresets.isRemovable(SubtitlePresets.defaultID, from: defaults))
        UserSubtitlePresets.remove(id: preset.id, from: defaults)
        #expect(!UserSubtitlePresets.isRemovable(preset.id, from: defaults))
    }

    @Test func aShippedPresetsIDIsNeverTakenTwice() throws {
        let shipped = try #require(SubtitlePresets.builtin.first)
        let (defaults, suite) = try scratchDefaults()
        defer { defaults.removePersistentDomain(forName: suite) }
        UserSubtitlePresets.add(shipped, to: defaults)
        #expect(UserSubtitlePresets.presets(from: defaults).isEmpty)
        let ids = SubtitlePresets.all.map(\.id)
        #expect(Set(ids).count == ids.count)
    }

    @Test func twoPresetsOfOneNameStayApart() {
        var draft = SubtitlePresetDraft()
        draft.name = "あお ぞら"
        let first = UserSubtitlePresets.identifier(for: draft.name, in: [])
        let second = UserSubtitlePresets.identifier(
            for: draft.name, in: [draft.preset(id: first)])
        #expect(first == "custom-あお-ぞら")
        #expect(second == "\(first)-2")
        #expect(UserSubtitlePresets.identifier(for: "  ", in: []) == "custom")
    }

    @Test func aDraftCopiesAPresetAndDrawsWhatItsValuesSay() throws {
        let source = try #require(SubtitlePresets.preset("large-sunset"))
        var draft = SubtitlePresetDraft(source)
        #expect(draft.fontSize == source.style.fontSize)
        #expect(draft.top == source.colours.top)
        draft.whiteBorder = 4
        let drawn = draft.preset(id: "custom-x")
        try drawn.appliedStyle.validate()
        #expect(drawn.style.whiteBorder == 4)
        #expect(drawn.colours.top == source.colours.top)
        #expect(drawn.name == draft.name)
    }
}
