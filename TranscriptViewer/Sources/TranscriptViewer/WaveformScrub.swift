import Foundation

/// The arithmetic behind a mouse scrub of the clipping waveform: a point on the strip is a second
/// of the movie, and the window's span decides how fine that is, so one pixel at 512x is 512 times
/// smaller a step than at 1x (user, 2026-11-29).
enum WaveformScrub {
    /// The second at `x` of a strip `width` wide showing `span` of the movie from `windowStart`.
    /// A zero-width strip or an empty movie answers the window's start rather than dividing by zero.
    static func seconds(
        x: Double, width: Double, windowStart: Double, span: Double, duration: Double
    ) -> Double {
        guard width > 0, duration > 0 else { return windowStart * max(duration, 0) }
        let fraction = min(max(x / width, 0), 1)
        let second = (windowStart + fraction * span) * duration
        return min(max(second, 0), duration)
    }

    /// The step one pixel of the strip is worth at `zoom`: the number a fine nudge moves by.
    static func stepPerPixel(width: Double, zoom: Double, duration: Double) -> Double {
        guard width > 0, duration > 0 else { return 0 }
        return duration / (width * max(zoom, 1))
    }

    /// `seconds` moved by `pixels` at `zoom`, kept inside the movie: the mouse's own nudge, so a
    /// drag near an edge never pushes the playhead past the footage.
    static func nudged(
        _ seconds: Double, byPixels pixels: Double, width: Double, zoom: Double, duration: Double
    ) -> Double {
        let moved = seconds + pixels * stepPerPixel(width: width, zoom: zoom, duration: duration)
        return min(max(moved, 0), max(duration, 0))
    }
}
