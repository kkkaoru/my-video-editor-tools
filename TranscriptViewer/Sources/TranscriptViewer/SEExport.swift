import Foundation
import TranscriptCore

/// Sound effects placed on a cut section, mixed into the written movie and played by the viewer.
/// One placement is a library sound, the second it starts at in the finished movie and its gain;
/// the same numbers feed the export pass and the playback, so what is heard is what is written.
enum SEExport {
    /// One sound to mix in: the file that plays, where it starts in the movie, and its gain.
    struct Placement: Equatable {
        let file: URL
        let seconds: Double
        let gain: Double
    }

    /// Every placed sound of `pieces` on the joined movie's clock: each piece starts at
    /// `starts[index]`, its ranges run back to back inside it, and a sound sits `offset` seconds
    /// into its own range. A sound placed past its range's end is dropped rather than moved.
    static func placements(pieces: [ExportJoin.Piece], starts: [Double], root: URL?)
        -> [Placement]
    {
        guard let root, pieces.count == starts.count else { return [] }
        let sounds = SELibrary.load(in: root).sounds
        var result: [Placement] = []
        for (index, piece) in pieces.enumerated() {
            var base = starts[index]
            for range in piece.ranges {
                for sound in range.sounds {
                    guard let track = SELibrary.track(id: sound.track, in: sounds),
                        sound.offset < range.duration
                    else { continue }
                    result.append(
                        Placement(
                            file: track.audioURL, seconds: base + sound.offset, gain: sound.gain))
                }
                for sound in piece.sounds where sound.at >= range.start && sound.at < range.end {
                    guard let track = SELibrary.track(id: sound.track, in: sounds) else {
                        continue
                    }
                    result.append(
                        Placement(
                            file: track.audioURL, seconds: base + (sound.at - range.start),
                            gain: sound.gain))
                }
                base += range.duration
            }
        }
        return result.sorted { $0.seconds < $1.seconds }
    }

    /// The selected group's placements on the open movie's clock, measured from `now`, so playback
    /// of the movie itself hears them where the waveform put them.
    static func moviePlacements(_ sounds: [GroupSound], from now: Double, root: URL?)
        -> [Placement]
    {
        guard let root else { return [] }
        let library = SELibrary.load(in: root).sounds
        return sounds.compactMap { sound in
            guard sound.at >= now, let track = SELibrary.track(id: sound.track, in: library)
            else { return nil }
            return Placement(file: track.audioURL, seconds: sound.at - now, gain: sound.gain)
        }
    }

    /// The sounds playback schedules for `pieces`: the same numbers the export mixes, on the
    /// order's clock, so a section's placement is heard where it was saved (user, 2026-11-29).
    static func playbackPlacements(pieces: [ExportJoin.Piece], root: URL?) -> [Placement] {
        placements(pieces: pieces, starts: ExportJoin.bedStarts(pieces), root: root)
    }

    /// ffmpeg's arguments mixing `placements` over `movie` into `output`: the picture is copied
    /// untouched and only the audio is re-encoded, so a placed sound costs no second generation of
    /// video.
    static func arguments(movie: URL, placements: [Placement], output: URL) -> [String] {
        var args = ["-y", "-i", movie.path(percentEncoded: false)]
        for placement in placements {
            args += ["-i", placement.file.path(percentEncoded: false)]
        }
        var filters = ["[0:a]aresample=48000,anull[base]"]
        var mixes = ["[base]"]
        for (index, placement) in placements.enumerated() {
            let delay = Int((max(0, placement.seconds) * 1000).rounded())
            filters.append(
                "[\(index + 1):a]aresample=48000,volume=\(String(format: "%.3f", placement.gain))"
                    + ",adelay=\(delay)|\(delay)[se\(index)]")
            mixes.append("[se\(index)]")
        }
        filters.append(
            mixes.joined() + "amix=inputs=\(placements.count + 1):duration=first:normalize=0[a]")
        args += [
            "-filter_complex", filters.joined(separator: ";"),
            "-map", "0:v", "-map", "[a]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            output.path(percentEncoded: false),
        ]
        return args
    }

    /// Mixes the placed sounds into `movie` in place, once the export has written it: the mixed
    /// file replaces the export's own only after ffmpeg succeeded, so a failed pass leaves the
    /// movie as it was rather than a half-written one.
    static func mix(
        into movie: URL, placements: [Placement], ffmpeg: URL
    ) async throws {
        guard !placements.isEmpty else { return }
        let folder = movie.deletingLastPathComponent()
        let mixed = folder.appending(path: ".se-\(UUID().uuidString).mp4")
        defer { try? FileManager.default.removeItem(at: mixed) }
        let result = await BGMLibraryModel.run(
            ffmpeg, arguments(movie: movie, placements: placements, output: mixed), in: folder,
            environment: ["PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"])
        guard result.status == 0,
            FileManager.default.fileExists(atPath: mixed.path(percentEncoded: false))
        else { throw SEExportError.mix(result.status) }
        _ = try FileManager.default.replaceItemAt(movie, withItemAt: mixed)
    }
}

enum SEExportError: Error, Equatable {
    case mix(Int32)
}
