import AVFoundation
import Foundation

/// Where a BGM track's volume-free opening ends, measured from the track's own audio, so a bed
/// can start where it is first heard instead of on silence (user, 2026-11-23).
public enum BGMLeadIn {
    /// The floor the viewer already treats as a pause (`BGMLevel.silenceDB`): one definition of
    /// "volume-free" for the waveform, the ducking and the lead-in.
    public static let quietDB = BGMLevel.silenceDB

    /// The end of the opening stretch of `levels` (per-bin dBFS over `duration` seconds): the
    /// moment the track first becomes audible. nil when it starts audible, or when nothing in it
    /// is audible to start at.
    public static func end(levels: [Double], duration: Double?) -> Double? {
        guard let first = levels.firstIndex(where: { $0 > quietDB }), first > 0 else { return nil }
        guard let duration, duration.isFinite, duration > 0 else { return Double(first) }
        return Double(first) / Double(levels.count) * duration
    }

    /// `audio`'s measured quiet opening; nil when it starts audible or cannot be read.
    public static func detect(in audio: URL) async -> Double? {
        let asset = AVURLAsset(url: audio)
        guard let duration = try? await asset.load(.duration).seconds,
            duration.isFinite, duration > 0,
            let levels = await BGMLevel.measureLevels(of: audio)
        else { return nil }
        return end(levels: levels, duration: duration)
    }
}
