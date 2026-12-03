import Foundation
import TranscriptCore

/// The bed one piece plays: its group's own track at the group's level. Playback and the export
/// resolve it through this one function, so what is heard is what is written, and a group that
/// turns its own bed off plays none (user, 2026-11-29). The level is the group's own when it names
/// one, else the movie's playback level, so the two mixes agree (user, 2026-12-03).
enum GroupBed {
    /// The track and gain for `piece`, or nil when the piece keeps the video's bed.
    static func track(_ piece: ExportJoin.Piece?, library: [BGMTrack]) -> (URL, Double)? {
        guard let piece, !piece.bgm.off, let identifier = piece.bgm.track,
            let track = library.first(where: { $0.id == identifier })
        else { return nil }
        let gain = VideoBGMModel.bedGain(
            for: piece.movie, ranges: piece.ranges, track: track, volume: piece.bgm.volume)
        return (track.audioURL, Double(gain))
    }
}
