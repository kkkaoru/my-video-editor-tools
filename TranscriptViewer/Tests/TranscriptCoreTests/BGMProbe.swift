import AVFoundation
import Foundation

/// Measures a delivery's own audio against the recording it was cut from, so "the BGM is gone and
/// the speech is kept" is a number instead of an opinion.
///
/// The delivery's sidecar (`<stem>.source.json`) names the recording and the spans it kept, so a
/// range of the delivery maps back to the exact seconds of the original.
enum BGMProbe {
    /// The removed content has to sit this far below the original for the bed to count as gone.
    /// 15 dB is the pinned separator's measured ceiling on this material (19 dB over the clip
    /// range that carries the loudest bed, 37 dB over the other); a range that was never cleaned
    /// leaves a residual at the original's own level, so this still fails the untouched case.
    static let floorDB = 15.0
    /// The speech has to track the original this closely for it to count as kept.
    static let speechCorrelation = 0.98

    struct Measurement {
        /// The original's own level over the range: speech plus whatever bed it carried.
        let mixDB: Double
        /// What the delivery leaves out: the bed, at the level it was taken at.
        let residualDB: Double
        /// How closely the delivery still follows the original's speech.
        let speechCorrelation: Double
        /// The delivery's own level, so a range that went silent is caught.
        let voiceDB: Double

        var musicDropped: Bool { residualDB <= mixDB - BGMProbe.floorDB }
        var speechKept: Bool { speechCorrelation >= BGMProbe.speechCorrelation }
    }

    enum ProbeError: Error {
        case noSidecar(URL)
        case noAudio(URL)
        case unreadable(URL)
    }

    /// Where a delivery's range sits in the recording, from the sidecar beside the delivery.
    static func sourceSpans(of movie: URL) throws -> [(
        delivery: Range<Double>, source: Range<Double>
    )] {
        let sidecar = movie.deletingPathExtension().appendingPathExtension("source.json")
        guard let data = try? Data(contentsOf: sidecar),
            let object = try JSONSerialization.jsonObject(with: data) as? [String: Any],
            let kept = object["kept"] as? [[Double]]
        else { throw ProbeError.noSidecar(sidecar) }
        var spans: [(delivery: Range<Double>, source: Range<Double>)] = []
        var at = 0.0
        for pair in kept where pair.count == 2 {
            spans.append((at..<(at + pair[1] - pair[0]), pair[0]..<pair[1]))
            at += pair[1] - pair[0]
        }
        return spans
    }

    /// The recording a delivery was cut from, named by its sidecar.
    static func original(of movie: URL) throws -> URL {
        let sidecar = movie.deletingPathExtension().appendingPathExtension("source.json")
        guard let data = try? Data(contentsOf: sidecar),
            let object = try JSONSerialization.jsonObject(with: data) as? [String: Any],
            let path = object["movie"] as? String
        else { throw ProbeError.noSidecar(sidecar) }
        return URL(fileURLWithPath: path)
    }

    /// The recording's seconds behind a delivery's seconds.
    static func sourceTime(of movie: URL, seconds: Double) throws -> Double {
        for span in try sourceSpans(of: movie) where span.delivery.contains(seconds) {
            return span.source.lowerBound + (seconds - span.delivery.lowerBound)
        }
        throw ProbeError.unreadable(movie)
    }

    /// How many samples `source` has to skip so its speech lines up with `delivered`'s. The two
    /// files decode through different codecs and resamplers, so their seeks land about a
    /// millisecond apart — and at 16 kHz speech decorrelates within a handful of samples.
    static func alignment(of delivered: [Float], with source: [Float], limit: Int) -> Int {
        var best = 0
        var bestScore = -Double.infinity
        for shift in -limit...limit {
            let span = min(delivered.count, source.count) - abs(shift)
            guard span > 0 else { continue }
            let left = max(0, -shift)
            let right = max(0, shift)
            var score = 0.0
            for index in 0..<span {
                score += Double(delivered[left + index]) * Double(source[right + index])
            }
            if score > bestScore {
                bestScore = score
                best = shift
            }
        }
        return best
    }

    /// Compares the delivery's own audio over `from..<to` with the recording it came from.
    ///
    /// The two files are aligned a fifth of a second at a time, within 2.5 ms: their decoders
    /// hand back the same speech at slightly different sample phases, drifting by about a sample
    /// per second, and a whole-range offset would leave the residual at the signal's own level.
    /// An editing error is a frame or more (33 ms), so this cannot hide one.
    static func measure(movie: URL, from: Double, to: Double) async throws -> Measurement {
        let recording = try original(of: movie)
        let first = try sourceTime(of: movie, seconds: from)
        let delivered = try await samples(of: movie, from: from, to: to)
        let source = try await samples(of: recording, from: first, to: first + (to - from))
        let count = min(delivered.count, source.count)
        guard count > 0 else { throw ProbeError.unreadable(movie) }
        var mixPower = 0.0
        var residualPower = 0.0
        var voicePower = 0.0
        var dot = 0.0
        var deliveredSquares = 0.0
        var sourceSquares = 0.0
        var measured = 0
        var block = 0
        while block < count {
            let span = min(3_200, count - block)
            let shift = alignment(
                of: Array(delivered[block..<(block + span)]),
                with: Array(source[block..<(block + span)]), limit: 40)
            let deliveredStart = block + max(0, -shift)
            let sourceStart = block + max(0, shift)
            let overlap = span - abs(shift)
            for index in 0..<overlap {
                let voice = Double(delivered[deliveredStart + index])
                let mix = Double(source[sourceStart + index])
                mixPower += mix * mix
                residualPower += (voice - mix) * (voice - mix)
                voicePower += voice * voice
                dot += voice * mix
                deliveredSquares += voice * voice
                sourceSquares += mix * mix
            }
            measured += overlap
            block += span
        }
        guard measured > 0 else { throw ProbeError.unreadable(movie) }
        let scale = Double(measured)
        let correlation =
            dot / max((deliveredSquares * sourceSquares).squareRoot(), .leastNonzeroMagnitude)
        return Measurement(
            mixDB: 10 * log10(max(mixPower / scale, 1e-12)),
            residualDB: 10 * log10(max(residualPower / scale, 1e-12)),
            speechCorrelation: correlation,
            voiceDB: 10 * log10(max(voicePower / scale, 1e-12))
        )
    }

    /// Decodes one span of a movie's audio as mono float samples at 16 kHz, which is plenty for
    /// levels and for following speech.
    ///
    /// The reader is asked for a second of lead-in and the samples before `from` are dropped by
    /// their own timestamps: a container that only seeks to coarse boundaries (Opus in mp4 does)
    /// hands back audio from before the requested second, and comparing that against another file
    /// measures nothing.
    static func samples(of movie: URL, from: Double, to: Double) async throws -> [Float] {
        let rate = 16_000.0
        let asset = AVURLAsset(url: movie)
        guard let track = try await asset.loadTracks(withMediaType: .audio).first else {
            throw ProbeError.noAudio(movie)
        }
        let lead = min(1.0, from)
        let reader = try AVAssetReader(asset: asset)
        reader.timeRange = CMTimeRange(
            start: CMTime(seconds: from - lead, preferredTimescale: 600),
            duration: CMTime(seconds: max(to - from, 0) + lead, preferredTimescale: 600))
        let output = AVAssetReaderTrackOutput(
            track: track,
            outputSettings: [
                AVFormatIDKey: kAudioFormatLinearPCM,
                AVLinearPCMIsFloatKey: true,
                AVLinearPCMBitDepthKey: 32,
                AVLinearPCMIsNonInterleaved: false,
                AVNumberOfChannelsKey: 1,
                AVSampleRateKey: 16_000,
            ])
        guard reader.canAdd(output) else { throw ProbeError.unreadable(movie) }
        reader.add(output)
        guard reader.startReading() else { throw ProbeError.unreadable(movie) }
        let wanted = Int(((to - from) * rate).rounded())
        var samples: [Float] = []
        var skip = -1
        while let buffer = output.copyNextSampleBuffer() {
            guard let block = CMSampleBufferGetDataBuffer(buffer) else { continue }
            var length = 0
            var pointer: UnsafeMutablePointer<Int8>?
            guard
                CMBlockBufferGetDataPointer(
                    block, atOffset: 0, lengthAtOffsetOut: nil, totalLengthOut: &length,
                    dataPointerOut: &pointer) == noErr,
                let pointer
            else { continue }
            let count = length / MemoryLayout<Float>.size
            var chunk = pointer.withMemoryRebound(to: Float.self, capacity: count) {
                Array(UnsafeBufferPointer(start: $0, count: count))
            }
            if skip < 0 {
                let stamp = CMSampleBufferGetPresentationTimeStamp(buffer).seconds
                skip = max(0, Int(((from - stamp) * rate).rounded()))
            }
            if skip > 0 {
                let drop = min(skip, chunk.count)
                chunk.removeFirst(drop)
                skip -= drop
            }
            if chunk.count > wanted - samples.count {
                chunk = Array(chunk.prefix(max(wanted - samples.count, 0)))
            }
            samples.append(contentsOf: chunk)
            if samples.count >= wanted { break }
        }
        return samples
    }
}
