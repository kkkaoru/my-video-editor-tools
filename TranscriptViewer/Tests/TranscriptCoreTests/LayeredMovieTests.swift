import AVFoundation
import CoreGraphics
import Foundation
import Testing
import TranscriptCore
@testable import TranscriptViewer

/// The stack a delivery's layers make: written here as tiny movies, composed by the same
/// compositor the viewer plays with, then exported and read back pixel by pixel.
struct LayeredMovieTests {
    static let canvas = CGSize(width: 100, height: 100)

    static func folder() throws -> URL {
        let root = URL(fileURLWithPath: NSTemporaryDirectory())
            .appending(path: "layered-movie-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        return root
    }

    /// A one-second movie of one colour at `size`, written with AVFoundation (no ffmpeg).
    static func movie(
        at url: URL, size: CGSize, colour: (CGFloat, CGFloat, CGFloat), frames: Int = 10
    ) throws {
        let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264,
            AVVideoWidthKey: Int(size.width),
            AVVideoHeightKey: Int(size.height),
        ])
        input.expectsMediaDataInRealTime = false
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(
            assetWriterInput: input,
            sourcePixelBufferAttributes: [
                kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
                kCVPixelBufferWidthKey as String: Int(size.width),
                kCVPixelBufferHeightKey as String: Int(size.height),
            ]
        )
        writer.add(input)
        writer.startWriting()
        writer.startSession(atSourceTime: .zero)
        for frame in 0..<frames {
            while !input.isReadyForMoreMediaData { usleep(1_000) }
            let buffer = try #require(adaptor.pixelBufferPool.flatMap { pool -> CVPixelBuffer? in
                var made: CVPixelBuffer?
                CVPixelBufferPoolCreatePixelBuffer(nil, pool, &made)
                return made
            })
            CVPixelBufferLockBaseAddress(buffer, [])
            let base = CVPixelBufferGetBaseAddress(buffer)!.assumingMemoryBound(to: UInt8.self)
            let row = CVPixelBufferGetBytesPerRow(buffer)
            for y in 0..<Int(size.height) {
                for x in 0..<Int(size.width) {
                    let pixel = base + y * row + x * 4
                    pixel[0] = UInt8(colour.2 * 255)
                    pixel[1] = UInt8(colour.1 * 255)
                    pixel[2] = UInt8(colour.0 * 255)
                    pixel[3] = 255
                }
            }
            CVPixelBufferUnlockBaseAddress(buffer, [])
            adaptor.append(buffer, withPresentationTime: CMTime(value: CMTimeValue(frame), timescale: 10))
        }
        input.markAsFinished()
        let done = DispatchSemaphore(value: 0)
        writer.finishWriting { done.signal() }
        done.wait()
        #expect(writer.status == .completed, "\(String(describing: writer.error))")
    }

    /// A delivery whose background is blue, whose character is green and whose mask is white
    /// everywhere: stacked, the middle of the canvas is green.
    static func delivery(in folder: URL) throws -> URL {
        try movie(at: folder.appending(path: "background.mp4"), size: canvas, colour: (0, 0, 1))
        try movie(at: folder.appending(path: "character.mp4"),
                  size: CGSize(width: 20, height: 20), colour: (0, 1, 0))
        try movie(at: folder.appending(path: "character-alpha.mp4"),
                  size: CGSize(width: 20, height: 20), colour: (1, 1, 1))
        let manifest = """
            {"version": 1, "canvas": [100, 100], "rate": "10/1", "audio": "background.mp4",
             "layers": [
               {"role": "background", "path": "background.mp4", "offset": [0, 0],
                "size": [100, 100]},
               {"role": "character", "path": "character.mp4",
                "alpha": "character-alpha.mp4", "offset": [40, 60], "size": [20, 20]}]}
            """
        try Data(manifest.utf8).write(to: folder.appending(path: LayerManifest.fileName))
        let movie = folder.appending(path: "delivery.mp4")
        try Data().write(to: movie)
        return movie
    }

    /// The colour at a canvas point of an exported movie, at one second in.
    static func colour(of movie: URL, at point: CGPoint) throws -> (CGFloat, CGFloat, CGFloat) {
        let asset = AVURLAsset(url: movie)
        let generator = AVAssetImageGenerator(asset: asset)
        generator.appliesPreferredTrackTransform = false
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        let image = try #require(try? generator.copyCGImage(at: CMTime(value: 5, timescale: 10), actualTime: nil))
        let data = try #require(image.dataProvider?.data as Data?)
        let row = image.bytesPerRow
        let offset = Int(point.y) * row + Int(point.x) * (image.bitsPerPixel / 8)
        // The generator hands back BGRA; the colour is asked for as (red, green, blue).
        let pixel = [UInt8](data)[offset..<(offset + 3)]
        return (CGFloat(pixel[pixel.startIndex + 2]) / 255,
                CGFloat(pixel[pixel.startIndex + 1]) / 255,
                CGFloat(pixel[pixel.startIndex]) / 255)
    }  // fmt: skip

    @Test func theStackPutsTheCharacterOverTheBackground() async throws {
        let folder = try Self.folder()
        let movie = try Self.delivery(in: folder)
        let manifest = try #require(try LayerManifest.load(beside: movie))
        let (composition, video) = try await LayeredMovie.composition(
            manifest: manifest, beside: movie
        )
        #expect(video.renderSize == Self.canvas)
        #expect(composition.tracks(withMediaType: .video).count == 3)
        let target = folder.appending(path: "stack.mp4")
        let session = try #require(AVAssetExportSession(
            asset: composition, presetName: AVAssetExportPresetHighestQuality
        ))
        session.videoComposition = video
        try await session.export(to: target, as: .mp4)
        // The character covers canvas (40..60, 60..80) from the top; the rest is background.
        let inside = try Self.colour(of: target, at: CGPoint(x: 50, y: 70))
        #expect(inside.1 > 0.6 && inside.0 < 0.4 && inside.2 < 0.4, "\(inside)")
        let outside = try Self.colour(of: target, at: CGPoint(x: 10, y: 10))
        #expect(outside.2 > 0.6 && outside.0 < 0.4, "\(outside)")
    }

    @Test func aMovieWithoutLayersPlaysItsOwnPicture() async throws {
        let folder = try Self.folder()
        let movie = folder.appending(path: "plain.mp4")
        try Self.movie(at: movie, size: Self.canvas, colour: (1, 0, 0))
        #expect(try await LayeredMovie.playerItem(for: movie) == nil)
        #expect(try await LayeredMovie.export(movie: movie) == nil)
    }

    @Test func theExportSitsBesideTheCopyAndIsKeptOnceWritten() async throws {
        let folder = try Self.folder()
        let movie = try Self.delivery(in: folder)
        let written = try #require(try await LayeredMovie.export(movie: movie))
        #expect(written.lastPathComponent == "delivery-layers.mp4")
        #expect(FileManager.default.fileExists(atPath: written.path(percentEncoded: false)))
        let kept = try #require(try await LayeredMovie.export(movie: movie))
        #expect(kept == written)
    }
}
