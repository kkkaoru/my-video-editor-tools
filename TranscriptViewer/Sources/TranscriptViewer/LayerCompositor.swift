import AVFoundation
import CoreImage
import Foundation
import TranscriptCore

/// One instruction for a layered delivery: every layer's track is a source, the canvas is the
/// render size, and the compositor stacks them.
final class LayerCompositionInstruction: NSObject, AVVideoCompositionInstructionProtocol {
    let timeRange: CMTimeRange
    let enablePostProcessing = false
    let containsTweening = false
    /// Every layer's track, so the compositor is handed each layer's frame.
    let requiredSourceTrackIDs: [NSValue]?
    /// No track alone is the picture: the stack is.
    let passthroughTrackID: CMPersistentTrackID = kCMPersistentTrackID_Invalid

    /// The layers in stack order, each with its mask's track when it has one.
    let layers: [Placed]

    struct Placed: Sendable {
        let track: CMPersistentTrackID
        let alpha: CMPersistentTrackID?
        /// The layer's rect on the canvas, in Core Image's bottom-left origin.
        let rect: CGRect
    }

    init(timeRange: CMTimeRange, layers: [Placed]) {
        self.timeRange = timeRange
        self.layers = layers
        requiredSourceTrackIDs = layers.flatMap { layer in
            [layer.track, layer.alpha].compactMap { $0 }.map { NSNumber(value: $0) }
        }
    }
}

/// Stacks a delivery's separated layers into one picture: the background, then each layer over
/// it, masked by its own grayscale movie where it has one (docs: `replay.source_layers`).
///
/// The character is a plain RGB movie plus a separate luma movie because this pipeline's HEVC
/// encoder drops alpha, so the mask is applied here rather than stored in the layer.
final class LayerCompositor: NSObject, AVVideoCompositing {
    private let context = CIContext(options: [.cacheIntermediates: false])
    private let lock = NSLock()
    private var renderContext: AVVideoCompositionRenderContext?

    let sourcePixelBufferAttributes: [String: any Sendable]? = [
        kCVPixelBufferPixelFormatTypeKey as String: [
            kCVPixelFormatType_32BGRA, kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
        ],
    ]
    let requiredPixelBufferAttributesForRenderContext: [String: any Sendable] = [
        kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA
    ]

    func renderContextChanged(_ newRenderContext: AVVideoCompositionRenderContext) {
        lock.lock()
        defer { lock.unlock() }
        renderContext = newRenderContext
    }

    func startRequest(_ request: AVAsynchronousVideoCompositionRequest) {
        autoreleasepool {
            guard let instruction = request.videoCompositionInstruction as? LayerCompositionInstruction,
                  let destination = request.renderContext.newPixelBuffer()
            else {
                request.finish(with: LayerCompositorError.noDestination)
                return
            }
            let canvas = CGRect(
                origin: .zero, size: request.renderContext.size
            )
            var picture = CIImage(color: .black).cropped(to: canvas)
            for layer in instruction.layers {
                guard let buffer = request.sourceFrame(byTrackID: layer.track) else { continue }
                var image = CIImage(cvPixelBuffer: buffer)
                if let alphaTrack = layer.alpha,
                   let maskBuffer = request.sourceFrame(byTrackID: alphaTrack) {
                    // The mask movie's luma is the alpha: it reaches every channel, opaque.
                    let mask = CIImage(cvPixelBuffer: maskBuffer)
                        .applyingFilter("CIColorMatrix", parameters: [
                            "inputRVector": CIVector(x: 1, y: 1, z: 1, w: 0),
                            "inputGVector": CIVector(x: 1, y: 1, z: 1, w: 0),
                            "inputBVector": CIVector(x: 1, y: 1, z: 1, w: 0),
                            "inputAVector": CIVector(x: 0, y: 0, z: 0, w: 0),
                            "inputBiasVector": CIVector(x: 0, y: 0, z: 0, w: 1),
                        ])
                        .cropped(to: image.extent)
                    image = image.applyingFilter("CIBlendWithMask", parameters: [
                        kCIInputMaskImageKey: mask,
                        kCIInputBackgroundImageKey: CIImage(color: .clear).cropped(to: image.extent),
                    ])
                }
                let placed = image
                    .transformed(by: CGAffineTransform(
                        scaleX: layer.rect.width / max(image.extent.width, 1),
                        y: layer.rect.height / max(image.extent.height, 1)
                    ))
                    .transformed(by: CGAffineTransform(
                        translationX: layer.rect.minX, y: layer.rect.minY
                    ))
                picture = placed.composited(over: picture)
            }
            let cropped = picture.cropped(to: canvas)
            context.render(cropped, to: destination, bounds: canvas, colorSpace: CGColorSpaceCreateDeviceRGB())
            request.finish(withComposedVideoFrame: destination)
        }
    }
}

enum LayerCompositorError: Error {
    case noDestination
}
