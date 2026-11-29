import Foundation

/// One registered sound effect: its id, the page's words for it, and the file that plays.
public struct SETrack: Identifiable, Equatable, Sendable {
    public let id: String
    public let title: String
    public let description: String
    public let category: String
    /// The 効果音ラボ page it was registered from, when the index names one.
    public let pageURL: URL?
    /// `ROOT/<id>.mp3`, written by `python -m replay.se_library register`.
    public let audioURL: URL
}

/// Reads `edits/se-library/index.json` written by `python -m replay.se_library register`: the
/// sounds the Viewer browses and places on a cut section, with no network at playback time.
public enum SELibrary {
    public static let folderName = "se-library"
    /// `edits/se-library.json`, `{"version":1,"root":"/absolute/library"}`, like the BGM library.
    public static let configName = "se-library.json"
    public static let indexName = "index.json"
    static let recordLimit = 8_388_608

    private struct Config: Decodable {
        let version: Int
        let root: String
    }

    private struct Record: Decodable {
        let id: String
        let title: String
        let description: String?
        let category: String
        let page: String?
    }

    private struct Index: Decodable {
        let version: Int
        let sounds: [Record]
    }

    /// The configured library, else the checkout's beside its edit library; nil outside a dist app
    /// or when the configuration is invalid.
    public static func root(near bundle: URL, fileManager: FileManager = .default) -> URL? {
        guard let edits = TranscriptCatalog.checkoutLibrary(near: bundle, fileManager: fileManager)
        else { return nil }
        let config = edits.appending(path: configName)
        guard (try? fileManager.attributesOfItem(atPath: config.path(percentEncoded: false))) != nil
        else {
            return edits.appending(path: folderName, directoryHint: .isDirectory)
        }
        return configuredRoot(config)
    }

    /// An absolute, normalized, unlinked directory path from a small plain configuration file.
    static func configuredRoot(_ config: URL) -> URL? {
        guard
            let values = try? config.resourceValues(forKeys: [
                .isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey,
            ]),
            values.isRegularFile == true, values.isSymbolicLink != true,
            let size = values.fileSize, size <= recordLimit,
            let data = try? Data(contentsOf: config),
            let value = try? JSONDecoder().decode(Config.self, from: data), value.version == 1,
            value.root.hasPrefix("/"), !value.root.contains("\0")
        else { return nil }
        let url = URL(fileURLWithPath: value.root, isDirectory: true)
        guard url.standardizedFileURL.path == value.root,
            url.resolvingSymlinksInPath() == url.standardizedFileURL,
            !url.pathComponents.contains(where: { ["private", "downloads"].contains($0) })
        else { return nil }
        return url
    }

    /// The listed sounds in page order, plus one issue per entry whose audio is missing: a sound
    /// that cannot play is named rather than shown as an empty row.
    public static func load(in root: URL, fileManager: FileManager = .default)
        -> (sounds: [SETrack], issues: [String])
    {
        let index = root.appending(path: indexName)
        guard let data = try? Data(contentsOf: index), data.count <= recordLimit,
            let decoded = try? JSONDecoder().decode(Index.self, from: data),
            decoded.version == 1
        else { return ([], [root.path(percentEncoded: false)]) }
        var sounds: [SETrack] = []
        var issues: [String] = []
        for record in decoded.sounds {
            let audio = root.appending(path: "\(record.id).mp3")
            guard fileManager.fileExists(atPath: audio.path(percentEncoded: false)) else {
                issues.append(record.id)
                continue
            }
            sounds.append(
                SETrack(
                    id: record.id, title: record.title, description: record.description ?? "",
                    category: record.category,
                    pageURL: record.page.flatMap(URL.init(string:)), audioURL: audio))
        }
        return (sounds, issues)
    }

    /// Every query word must appear in the title, description or category, ignoring case.
    public static func search(_ sounds: [SETrack], query: String) -> [SETrack] {
        let words = query.split(whereSeparator: \.isWhitespace).map { $0.lowercased() }
        guard !words.isEmpty else { return sounds }
        return sounds.filter { sound in
            let haystack =
                "\(sound.title) \(sound.description) \(sound.category)".lowercased()
            return words.allSatisfy { haystack.contains($0) }
        }
    }

    /// The sound with `id`, so a saved placement plays the same file it was placed from.
    public static func track(id: String, in sounds: [SETrack]) -> SETrack? {
        sounds.first { $0.id == id }
    }

    /// The categories present, in the order the library lists them.
    public static func categories(_ sounds: [SETrack]) -> [String] {
        var seen: Set<String> = []
        return sounds.compactMap { seen.insert($0.category).inserted ? $0.category : nil }
    }
}
