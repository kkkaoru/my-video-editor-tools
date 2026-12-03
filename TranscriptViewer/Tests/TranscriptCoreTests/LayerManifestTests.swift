import Foundation
import Testing
import TranscriptCore

struct LayerManifestTests {
    static func folder() throws -> URL {
        let root = URL(fileURLWithPath: NSTemporaryDirectory())
            .appending(path: "layer-manifest-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        return root
    }

    static func movie(in folder: URL, manifest: String? = nil) throws -> URL {
        let movie = folder.appending(path: "2026-11-29_21-58-44_JST_youtube-4WAX-review.mp4")
        try Data().write(to: movie)
        if let manifest {
            try Data(manifest.utf8).write(to: folder.appending(path: LayerManifest.fileName))
        }
        return movie
    }

    static let stacked = """
        {"version": 1, "codeVersion": "bust-v6", "canvas": [1080, 1920], "rate": "30/1",
         "audio": "background.mp4",
         "layers": [
           {"role": "background", "path": "background.mp4", "offset": [0, 0],
            "size": [1080, 1920]},
           {"role": "character", "path": "character.mp4", "alpha": "character-alpha.mp4",
            "offset": [204, 1166], "size": [670, 838]}]}
        """

    @Test func theLayersOfADeliveryAreItsBackgroundAndItsCharacter() throws {
        let folder = try Self.folder()
        let movie = try Self.movie(in: folder, manifest: Self.stacked)
        let manifest = try #require(try LayerManifest.load(beside: movie))
        #expect(manifest.canvas == CGSize(width: 1080, height: 1920))
        #expect(manifest.rate == 30)
        #expect(manifest.layers.map(\.role) == ["background", "character"])
        #expect(manifest.audioLayer?.path == "background.mp4")
        let character = manifest.layers[1]
        #expect(character.alpha == "character-alpha.mp4")
        #expect(manifest.url(of: character, beside: movie).lastPathComponent == "character.mp4")
    }

    @Test func aPanelThatHangsPastTheBottomKeepsItsNegativePlace() throws {
        let folder = try Self.folder()
        let movie = try Self.movie(in: folder, manifest: Self.stacked)
        let manifest = try #require(try LayerManifest.load(beside: movie))
        let character = manifest.layers[1]
        // Top-left 1166 plus 838 is 2004: the panel hangs 84 px past a 1920 canvas.
        #expect(character.origin(canvasHeight: manifest.canvas.height) == CGPoint(x: 204, y: -84))
        #expect(manifest.layers[0].origin(canvasHeight: manifest.canvas.height) == .zero)
    }

    @Test func aMovieWithoutLayersHasNoManifest() throws {
        let movie = try Self.movie(in: try Self.folder())
        #expect(try LayerManifest.load(beside: movie) == nil)
    }

    @Test(arguments: [
        ("the background is the first layer", """
         {"canvas": [1080, 1920], "rate": "30/1", "layers": [
           {"role": "character", "path": "c.mp4", "offset": [0, 0], "size": [10, 10]},
           {"role": "background", "path": "b.mp4", "offset": [0, 0], "size": [1080, 1920]}]}
         """),
        ("has no file beside the manifest", """
         {"canvas": [1080, 1920], "rate": "30/1", "layers": [
           {"role": "background", "path": "/b.mp4", "offset": [0, 0], "size": [1080, 1920]},
           {"role": "character", "path": "c.mp4", "offset": [0, 0], "size": [10, 10]}]}
         """),
        ("rate is", """
         {"canvas": [1080, 1920], "rate": "fast", "layers": [
           {"role": "background", "path": "b.mp4", "offset": [0, 0], "size": [1080, 1920]},
           {"role": "character", "path": "c.mp4", "offset": [0, 0], "size": [10, 10]}]}
         """),
        ("has no area", """
         {"canvas": [1080, 1920], "rate": "30/1", "layers": [
           {"role": "background", "path": "b.mp4", "offset": [0, 0], "size": [1080, 1920]},
           {"role": "character", "path": "c.mp4", "offset": [0, 0], "size": [0, 10]}]}
         """),
        ("lists a background and a character", """
         {"canvas": [1080, 1920], "rate": "30/1", "layers": [
           {"role": "background", "path": "b.mp4", "offset": [0, 0], "size": [1080, 1920]}]}
         """),
        ("each role once", """
         {"canvas": [1080, 1920], "rate": "30/1", "layers": [
           {"role": "background", "path": "b.mp4", "offset": [0, 0], "size": [1080, 1920]},
           {"role": "background", "path": "c.mp4", "offset": [0, 0], "size": [10, 10]}]}
         """),
    ])
    func aMalformedManifestIsRefused(detail: String, manifest: String) throws {
        let movie = try Self.movie(in: try Self.folder(), manifest: manifest)
        #expect(throws: LayerManifestError.self) { try LayerManifest.load(beside: movie) }
        do {
            _ = try LayerManifest.load(beside: movie)
        } catch let error as LayerManifestError {
            #expect(error.errorDescription?.contains(detail) == true)
        }
    }

    @Test func unreadableJSONIsReported() throws {
        let movie = try Self.movie(in: try Self.folder(), manifest: "{not json")
        #expect(throws: LayerManifestError.self) { try LayerManifest.load(beside: movie) }
    }
}
