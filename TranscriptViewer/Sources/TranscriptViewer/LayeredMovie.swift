import AVFoundation
import Foundation
import TranscriptCore

/// A delivery whose picture is separated into layers (`layers.json`): the background movie, and
/// the character movie with its own mask movie. Stacked, they are the delivery's picture, so the
/// viewer plays and exports the stack instead of the flat copy.
enum LayeredMovie {
    /// The composition that stacks `manifest`'s layers as the movie beside it shows them, or nil
    /// when a layer's file is missing or carries no video.
    static func composition(
        manifest: LayerManifest, beside movie: URL
    ) async throws -> (AVMutableComposition, AVMutableVideoComposition) {
        let composition = AVMutableComposition()
        var placed: [LayerCompositionInstruction.Placed] = []
        var duration = CMTime.zero
        var audioTrack: AVMutableCompositionTrack?
        for layer in manifest.layers {
            let url = manifest.url(of: layer, beside: movie)
            let asset = AVURLAsset(url: url)
            guard let source = try await asset.loadTracks(withMediaType: .video).first else {
                throw LayerManifestError.invalid("layer \(layer.role) has no video")
            }
            let span = try await asset.load(.duration)
            guard let track = composition.addMutableTrack(
                withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid
            ) else {
                throw LayerManifestError.invalid("layer \(layer.role) cannot be composed")
            }
            try track.insertTimeRange(CMTimeRange(start: .zero, duration: span), of: source, at: .zero)
            var alpha: CMPersistentTrackID?
            if let alphaName = layer.alpha {
                let alphaAsset = AVURLAsset(url: movie.deletingLastPathComponent()
                    .appending(path: alphaName))
                if let maskSource = try await alphaAsset.loadTracks(withMediaType: .video).first,
                   let maskTrack = composition.addMutableTrack(
                       withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid
                   ) {
                    try maskTrack.insertTimeRange(
                        CMTimeRange(start: .zero, duration: span), of: maskSource, at: .zero
                    )
                    alpha = maskTrack.trackID
                }
            }
            placed.append(LayerCompositionInstruction.Placed(
                track: track.trackID,
                alpha: alpha,
                rect: CGRect(origin: layer.origin(canvasHeight: manifest.canvas.height),
                             size: layer.size)
            ))
            duration = max(duration, span)
            if audioTrack == nil, manifest.audioLayer?.path == layer.path,
               let sound = try await asset.loadTracks(withMediaType: .audio).first,
               let target = composition.addMutableTrack(
                   withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid
               ) {
                try target.insertTimeRange(
                    CMTimeRange(start: .zero, duration: span), of: sound, at: .zero
                )
                audioTrack = target
            }
        }
        let video = AVMutableVideoComposition()
        video.renderSize = manifest.canvas
        video.frameDuration = CMTime(value: 1, timescale: CMTimeScale(manifest.rate.rounded()))
        video.customVideoCompositorClass = LayerCompositor.self
        video.instructions = [LayerCompositionInstruction(
            timeRange: CMTimeRange(start: .zero, duration: duration), layers: placed
        )]
        return (composition, video)
    }

    /// The player item that plays `movie`'s layers, or nil when it has none.
    @MainActor
    static func playerItem(for movie: URL) async throws -> AVPlayerItem? {
        guard let manifest = try LayerManifest.load(beside: movie) else { return nil }
        let (composition, video) = try await composition(manifest: manifest, beside: movie)
        let item = AVPlayerItem(asset: composition)
        item.videoComposition = video
        return item
    }

    /// The file an export writes the stack to, beside the movie, without replacing the copy.
    static func exportURL(for movie: URL) -> URL {
        movie.deletingLastPathComponent()
            .appending(path: "\(movie.deletingPathExtension().lastPathComponent)-layers.mp4")
    }

    /// Write the stack beside `movie` at `preset`, once: an existing file is kept.
    @discardableResult
    static func export(movie: URL, preset: String = AVAssetExportPresetHighestQuality) async throws -> URL? {
        guard let manifest = try LayerManifest.load(beside: movie) else { return nil }
        let target = exportURL(for: movie)
        guard !FileManager.default.fileExists(atPath: target.path(percentEncoded: false)) else {
            return target
        }
        let (composition, video) = try await composition(manifest: manifest, beside: movie)
        guard let session = AVAssetExportSession(asset: composition, presetName: preset) else {
            throw LayerManifestError.invalid("the stack cannot be exported at \(preset)")
        }
        session.videoComposition = video
        try await session.export(to: target, as: .mp4)
        return target
    }
}
