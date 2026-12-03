import Foundation
import TranscriptCore

/// The movies and ranges an export joins, in order, and the effect each group asks for at the
/// boundary in front of it. A group's effect also covers its linked group, so a sequence can cut
/// between two groups of one movie, fade into another movie's group and bring in a jingle
/// between the next pair.
enum ExportJoin {
    struct Piece: Equatable {
        let movie: URL
        let ranges: [ExportRange]
        /// How this piece meets the piece before it; nil for the first piece.
        let transition: GroupTransition?
        let fadeSeconds: Double
        /// Where this piece's registered images sit (its group's anchor); centred by default.
        var imageAnchor: ImageAnchor = .center
        /// The bed this piece's group registered: a linked group's own BGM is the one that plays,
        /// never the group the link sits in (user, 2026-11-29).
        var bgm: GroupBGM = GroupBGM()
        /// The fade this piece's group gives a segment that sets none of its own.
        var bgmFade: Double = ExportGroup.defaultBGMFade
        /// The group's waveform placements whose source second falls in this piece's ranges.
        var sounds: [GroupSound] = []

        var seconds: Double { ranges.reduce(0) { $0 + $1.duration } }
    }

    /// `groups` in order: each group's ranges as one piece up to the next link, another movie's
    /// group where the link sits, then the ranges after it, so a link can fall between two
    /// ranges of the same group.
    /// `linkedRanges` reads another movie's saved group; nil when it is gone.
    /// `linkedBGM` reads that group's own bed settings, so a link plays Video A's BGM across the
    /// whole linked group and Video B's group settings are ignored (user, 2026-11-29).
    /// One piece per interval, so each interval carries its own transition (user, 2026-11-20);
    /// an interval without one follows its group.
    static func pieces(
        groups: [ExportGroup], movie: URL,
        linkedRanges: (URL, String) -> [ExportRange]? = {
            ExportJoin.savedRanges(movie: $0, group: $1)
        },
        linkedBGM: (URL, String) -> GroupBGM = { ExportJoin.savedBGM(movie: $0, group: $1) },
        linkedFade: (URL, String) -> Double = { ExportJoin.savedBGMFade(movie: $0, group: $1) },
        linkedSounds: (URL, String) -> [GroupSound] = {
            ExportJoin.savedSounds(movie: $0, group: $1)
        }
    ) -> [Piece] {
        var result: [Piece] = []
        func add(
            _ pieceMovie: URL, _ ranges: [ExportRange], _ transition: GroupTransition?,
            _ fade: Double, _ anchor: ImageAnchor, _ bgm: GroupBGM, _ bgmFade: Double,
            _ sounds: [GroupSound]
        ) {
            guard !ranges.isEmpty else { return }
            let covered = sounds.filter { sound in
                ranges.contains { sound.at >= $0.start && sound.at < $0.end }
            }
            result.append(
                Piece(
                    movie: pieceMovie, ranges: ranges,
                    transition: result.isEmpty ? nil : transition, fadeSeconds: fade,
                    imageAnchor: anchor, bgm: bgm, bgmFade: bgmFade, sounds: covered))
        }
        for group in groups {
            for item in group.items {
                switch item {
                case .range(let range):
                    add(
                        movie, [range], range.transition(group: group.transition),
                        range.fadeSeconds(group: group.fadeSeconds), group.imageAnchor,
                        group.bgm, group.bgmFadeSeconds, group.sounds)
                case .link(let link):
                    guard let linked = linkedRanges(link.movie, link.group), !linked.isEmpty else {
                        continue
                    }
                    // The link's own animation wins over the group it sits in (user, 2026-11-23),
                    // and so does the linked group's bed and its sounds: Video A plays throughout.
                    add(
                        link.movie, linked, link.transition(group: group.transition),
                        link.fadeSeconds(group: group.fadeSeconds), group.imageAnchor,
                        linkedBGM(link.movie, link.group), linkedFade(link.movie, link.group),
                        linkedSounds(link.movie, link.group))
                case .movie(let inserted):
                    guard inserted.duration > 0 else { continue }
                    add(
                        inserted.url, [ExportRange(start: 0, end: inserted.duration)],
                        group.transition, group.fadeSeconds, group.imageAnchor, group.bgm,
                        group.bgmFadeSeconds, [])
                }
            }
        }
        return result
    }

    /// Another movie's saved clip group, by name.
    static func savedRanges(movie: URL, group: String) -> [ExportRange]? {
        LoopClipFiles.savedGroups(of: movie).first { $0.name == group }?.ranges
    }

    /// Another movie's saved group's own bed settings, and the fade its segments get.
    static func savedBGM(movie: URL, group: String) -> GroupBGM {
        LoopClipFiles.savedGroups(of: movie).first { $0.name == group }?.bgm ?? GroupBGM()
    }

    static func savedBGMFade(movie: URL, group: String) -> Double {
        LoopClipFiles.savedGroups(of: movie).first { $0.name == group }?.bgmFadeSeconds
            ?? ExportGroup.defaultBGMFade
    }

    /// Another movie's saved group's waveform placements.
    static func savedSounds(movie: URL, group: String) -> [GroupSound] {
        LoopClipFiles.savedGroups(of: movie).first { $0.name == group }?.sounds ?? []
    }

    /// Whether the pieces need the joining pass: another movie, or any effect but a cut.
    ///
    /// A single piece of another movie needs it too: the single pass writes the open movie's own
    /// seconds, so a group that is nothing but a link exported the wrong footage (2026-12-04).
    static func joins(_ pieces: [Piece], movie: URL) -> Bool {
        if pieces.contains(where: { $0.movie != movie }) { return true }
        return pieces.count > 1
            && pieces.dropFirst().contains { ($0.transition ?? .cut) != .cut }
    }

    /// ffmpeg's name for an effect's crossfade; nil for a cut, which is a plain concatenation.
    static func crossfade(_ transition: GroupTransition) -> String? {
        switch transition {
        case .cut: nil
        case .fade, .jingle: "fade"
        case .fadeThroughBlack: "fadeblack"
        }
    }

    /// ffmpeg's arguments joining the rendered `rendered` files (one per piece) into `output`:
    /// every piece is scaled onto `canvas` at `rate`, cut pieces are concatenated, the others
    /// crossfade, and `jingle` is mixed under each jingle boundary.
    static func arguments(
        pieces: [Piece], rendered: [URL], durations: [Double],
        canvas: (width: Int, height: Int), rate: Int, jingle: URL?, output: URL
    ) -> [String] {
        var args = ["-y"]
        for file in rendered { args += ["-i", file.path(percentEncoded: false)] }
        let jingleInput = rendered.count
        if pieces.dropFirst().contains(where: { $0.transition == .jingle }) {
            if let jingle { args += ["-i", jingle.path(percentEncoded: false)] }
        }
        var filters: [String] = []
        for index in rendered.indices {
            filters.append(
                "[\(index):v]scale=\(canvas.width):\(canvas.height)"
                    + ":force_original_aspect_ratio=decrease"
                    + ",pad=\(canvas.width):\(canvas.height):(ow-iw)/2:(oh-ih)/2"
                    + ",setsar=1,fps=\(rate),settb=1/\(rate),format=yuv420p[v\(index)]")
            filters.append("[\(index):a]aresample=48000,asetpts=PTS-STARTPTS[a\(index)]")
        }
        var video = "v0"
        var audio = "a0"
        let begins = Self.starts(pieces: pieces, durations: durations)
        var jingles = 0
        for index in rendered.indices.dropFirst() {
            let piece = pieces[index]
            let fade = fade(index, pieces: pieces, durations: durations)
            if let name = crossfade(piece.transition ?? .cut) {
                let offset = begins[index]
                // xfade needs both inputs on the same timebase, and passes its main input's
                // on: without settb a third piece fails with "timebase do not match".
                filters.append(
                    "[\(video)][v\(index)]xfade=transition=\(name)"
                        + ":duration=\(number(fade)):offset=\(number(offset))"
                        + ",settb=1/\(rate)[vx\(index)]")
                // The picture crossfades; the sound does not fade the section being left, because
                // that took the last word of it with it (user, 2026-12-03). The outgoing section
                // keeps its level to its last sample and the next one's sound starts where its
                // picture is fully in, so the joined sound is still `fade` shorter.
                let trimmed = min(fade, max(0, durations[index] - 0.001))
                filters.append(
                    "[a\(index)]atrim=start=\(number(trimmed)),asetpts=PTS-STARTPTS[at\(index)]")
                filters.append("[\(audio)][at\(index)]concat=n=2:v=0:a=1[ax\(index)]")
                video = "vx\(index)"
                audio = "ax\(index)"
                if piece.transition == .jingle, jingle != nil {
                    let delay = Int((offset * 1000).rounded())
                    filters.append(
                        "[\(jingleInput):a]aresample=48000,adelay=\(delay)|\(delay)[j\(jingles)]")
                    filters.append(
                        "[\(audio)][j\(jingles)]amix=inputs=2:duration=first:normalize=0[aj\(jingles)]"
                    )
                    audio = "aj\(jingles)"
                    jingles += 1
                }
            } else {
                filters.append(
                    "[\(video)][\(audio)][v\(index)][a\(index)]concat=n=2:v=1:a=1"
                        + "[vxt\(index)][ax\(index)]")
                filters.append("[vxt\(index)]settb=1/\(rate)[vx\(index)]")
                video = "vx\(index)"
                audio = "ax\(index)"
            }
        }
        args += [
            "-filter_complex", filters.joined(separator: ";"),
            "-map", "[\(video)]", "-map", "[\(audio)]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            output.path(percentEncoded: false),
        ]
        return args
    }

    /// Where each piece starts in the joined movie: a crossfade overlaps it with the piece
    /// before by the fade length, a cut does not.
    static func starts(pieces: [Piece], durations: [Double]) -> [Double] {
        var result: [Double] = []
        var start = 0.0
        for index in pieces.indices {
            if index > 0, crossfade(pieces[index].transition ?? .cut) != nil {
                start -= fade(index, pieces: pieces, durations: durations)
            }
            result.append(start)
            start += durations[index]
        }
        return result
    }

    /// Where each piece's audio begins in the joined movie, from the pieces' own lengths: the
    /// bed mixed under a piece starts there, so it stays on the join's clock across a crossfade
    /// instead of skipping by the fade length (user, 2026-11-21).
    static func bedStarts(_ pieces: [Piece]) -> [Double] {
        starts(pieces: pieces, durations: pieces.map(\.seconds))
    }

    /// A transition's length: never shorter than 0.1s, never longer than either piece.
    static func fade(_ index: Int, pieces: [Piece], durations: [Double]) -> Double {
        min(max(pieces[index].fadeSeconds, 0.1), min(durations[index - 1], durations[index]))
    }

    static func number(_ value: Double) -> String { String(format: "%.3f", value) }
}
