import Foundation

/// One saved jingle: a short movie with audio, unrelated to replay videos and BGM.
public struct Jingle: Identifiable, Equatable, Sendable {
    public let id: String
    public let title: String
    public let duration: Double
    public let width: Int
    public let height: Int
    public let movieURL: URL
    public let thumbnailURL: URL
}

/// Reads `edits/jingle-library/<id>/jingle.json` written by `python -m replay.jingle_library add`.
public enum JingleLibrary {
    public static let folderName = "jingle-library"

    private struct Record: Decodable {
        let version: Int
        let id: String
        let title: String
        let duration: Double
        let width: Int
        let height: Int
        let movie: String
        let thumbnail: String
    }

    /// The checkout's library beside its edit library; nil outside a dist app.
    public static func root(near bundle: URL, fileManager: FileManager = .default) -> URL? {
        TranscriptCatalog.checkoutLibrary(near: bundle, fileManager: fileManager)?
            .appending(path: folderName, directoryHint: .isDirectory)
    }

    /// The jingle a jingle transition mixes under the join: the library's first, when it has one.
    public static func firstMovieURL(near bundle: URL = Bundle.main.bundleURL) -> URL? {
        guard let root = root(near: bundle) else { return nil }
        return load(in: root).jingles.first?.movieURL
    }

    /// Valid jingles sorted by title, plus one issue per unreadable folder.
    public static func load(in root: URL, fileManager: FileManager = .default)
        -> (jingles: [Jingle], issues: [String])
    {
        // A library never added to yet is empty, not an issue.
        guard
            let folders = try? fileManager.contentsOfDirectory(
                at: root, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles])
        else { return ([], []) }
        var jingles: [Jingle] = []
        var issues: [String] = []
        for folder in folders.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
            do {
                jingles.append(try jingle(in: folder))
            } catch {
                issues.append(folder.lastPathComponent)
            }
        }
        return (jingles.sorted { $0.title < $1.title }, issues)
    }

    private static func jingle(in folder: URL) throws -> Jingle {
        let data = try Data(
            contentsOf: try BGMLibrary.regularFile(
                folder.appending(path: "jingle.json"), in: folder))
        guard data.count <= BGMLibrary.recordLimit else {
            throw TranscriptError.unreadableDirectory(folder.path)
        }
        let record = try JSONDecoder().decode(Record.self, from: data)
        guard record.version == 1, record.id == folder.lastPathComponent,
            record.duration.isFinite, record.duration > 0
        else { throw TranscriptError.unreadableDirectory(folder.path) }
        return Jingle(
            id: record.id, title: record.title, duration: record.duration,
            width: record.width, height: record.height,
            movieURL: try BGMLibrary.regularFile(folder.appending(path: record.movie), in: folder),
            thumbnailURL: try BGMLibrary.regularFile(
                folder.appending(path: record.thumbnail), in: folder))
    }
}
