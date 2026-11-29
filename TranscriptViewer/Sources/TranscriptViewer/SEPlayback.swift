import AVFoundation
import Foundation

/// Plays a cut section's placed sound effects and a group's own bed while the viewer plays the
/// order, so what is heard is what the export writes (user, 2026-11-29). Sounds are scheduled on
/// the audio device clock, which keeps a placement's second even when the picture stalls.
@MainActor
final class SEPlayback {
    private var players: [AVAudioPlayer] = []
    private var bed: AVAudioPlayer?

    /// Schedules `placements`, each `seconds` into the order's clock, and starts `bed` (file,
    /// gain, seconds) looping for its piece. `from` is where the order starts playing.
    func start(_ placements: [SEExport.Placement], bed bedTrack: (URL, Double)? = nil) {
        stop()
        for placement in placements where placement.seconds >= 0 {
            guard let player = try? AVAudioPlayer(contentsOf: placement.file) else { continue }
            player.volume = Float(min(max(placement.gain, 0), 2))
            player.prepareToPlay()
            players.append(player)
            player.play(atTime: player.deviceCurrentTime + placement.seconds + 0.05)
        }
        if let bedTrack { startBed(bedTrack) }
    }

    /// The group's own bed: one library track, looped at the group's level.
    func startBed(_ track: (URL, Double)?) {
        bed?.stop()
        bed = nil
        guard let track, let player = try? AVAudioPlayer(contentsOf: track.0) else { return }
        player.numberOfLoops = -1
        player.volume = Float(min(max(track.1, 0), 1))
        player.prepareToPlay()
        bed = player
        player.play()
    }

    func stopBed() {
        bed?.stop()
        bed = nil
    }

    func stop() {
        for player in players { player.stop() }
        players = []
        stopBed()
    }
}
