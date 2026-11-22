import AVFoundation
import AppKit
import CaptionRender
import Foundation
import Observation
import TranscriptCore

/// A named group (1, 2, 3, ...) representing one clip movie for the open video.
struct ExportGroup: Identifiable, Equatable {
    let id: UUID
    var name: String
    /// What this group exports, in order: ranges of the open movie and other movies' groups,
    /// so a link sits anywhere between the ranges and is moved like one (user, 2026-11-19).
    var items: [GroupItem] = []
    /// How this group joins whatever came before it in the sequence (user, 2026-11-19).
    var transition: GroupTransition = .cut
    /// Seconds the fade takes, for the transitions that fade.
    var fadeSeconds: Double = 0.5

    init(
        id: UUID = UUID(), name: String, items: [GroupItem] = [],
        transition: GroupTransition = .cut, fadeSeconds: Double = 0.5
    ) {
        self.id = id
        self.name = name
        self.items = items
        self.transition = transition
        self.fadeSeconds = fadeSeconds
    }

    /// A group written as its ranges followed by its links.
    init(
        id: UUID = UUID(), name: String, ranges: [ExportRange],
        transition: GroupTransition = .cut, fadeSeconds: Double = 0.5,
        links: [LinkedGroup] = []
    ) {
        self.init(
            id: id, name: name, items: ranges.map(GroupItem.range) + links.map(GroupItem.link),
            transition: transition, fadeSeconds: fadeSeconds)
    }

    var ranges: [ExportRange] { items.compactMap(\.range) }
    var links: [LinkedGroup] { items.compactMap(\.link) }
    var movies: [InsertedMovie] { items.compactMap(\.inserted) }
}

/// One thing a group exports, in order: a range of the open movie, another movie's group, or a
/// whole movie dropped between them (user, 2026-11-20).
enum GroupItem: Identifiable, Equatable {
    case range(ExportRange)
    case link(LinkedGroup)
    case movie(InsertedMovie)

    var id: UUID {
        switch self {
        case .range(let range): range.id
        case .link(let link): link.id
        case .movie(let movie): movie.id
        }
    }

    var range: ExportRange? {
        if case .range(let range) = self { return range }
        return nil
    }

    var link: LinkedGroup? {
        if case .link(let link) = self { return link }
        return nil
    }

    var inserted: InsertedMovie? {
        if case .movie(let movie) = self { return movie }
        return nil
    }
}

/// A movie dropped between a group's ranges: played whole, in the order the group lists it.
struct InsertedMovie: Identifiable, Equatable {
    let id: UUID
    let url: URL
    /// Its length in seconds, measured when it was dropped.
    var duration: Double

    init(id: UUID = UUID(), url: URL, duration: Double) {
        self.id = id
        self.url = url
        self.duration = duration
    }
}

/// A group taken from another movie: its file and which of its groups.
struct LinkedGroup: Identifiable, Equatable {
    let id: UUID
    let movie: URL
    let group: String

    init(id: UUID = UUID(), movie: URL, group: String) {
        self.id = id
        self.movie = movie
        self.group = group
    }

    static func movie(_ movie: URL, group: String) -> LinkedGroup {
        LinkedGroup(movie: movie, group: group)
    }

    /// The same other group, however it was made: its file and its group name.
    static func == (left: LinkedGroup, right: LinkedGroup) -> Bool {
        left.movie == right.movie && left.group == right.group
    }

    /// That group's ranges now, nil when the file or the group is gone.
    var ranges: [ExportRange]? { ExportJoin.savedRanges(movie: movie, group: group) }
}

/// How two groups meet. Every group carries its own choice, so a sequence can cut, fade, fade
/// through black or bring in a jingle between different pairs.
enum GroupTransition: String, CaseIterable, Codable, Identifiable, Sendable {
    case cut
    case fade
    case fadeThroughBlack
    case jingle

    var id: String { rawValue }

    /// The name the 切り抜き panel shows.
    var label: String {
        switch self {
        case .cut: "なし（カット）"
        case .fade: "フェード"
        case .fadeThroughBlack: "黒を挟むフェード"
        case .jingle: "ジングル + フェード"
        }
    }

    /// Whether the transition has a length that can be tuned.
    var fades: Bool { self != .cut }

    /// Whether it needs a jingle track chosen.
    var needsJingle: Bool { self == .jingle }
}

/// One range of the open movie to export, in seconds; ranges are joined in list order.
struct ExportRange: Identifiable, Equatable {
    let id: UUID
    var start: Double
    var end: Double
    /// Whether the video's marshmallow card is shown during this interval.
    var showsMarshmallow: Bool
    /// Whether subtitles are shown while the marshmallow card is on screen in this interval.
    var showsCaptionsInMarshmallow: Bool
    /// Optional display duration (seconds) from the first frame of this interval; nil uses the full interval.
    var marshmallowDurationSeconds: Double?
    /// How this interval meets the interval before it; nil follows the group's transition
    /// (user, 2026-11-20: the animation is chosen per range, not per group).
    var transition: GroupTransition?
    /// This interval's fade length; nil follows the group's.
    var fadeSeconds: Double?

    init(
        start: Double, end: Double,
        showsMarshmallow: Bool = false, showsCaptionsInMarshmallow: Bool = false,
        marshmallowDurationSeconds: Double? = nil,
        transition: GroupTransition? = nil, fadeSeconds: Double? = nil
    ) {
        id = UUID()
        self.start = start
        self.end = end
        self.showsMarshmallow = showsMarshmallow
        self.showsCaptionsInMarshmallow = showsCaptionsInMarshmallow
        self.marshmallowDurationSeconds = marshmallowDurationSeconds
        self.transition = transition
        self.fadeSeconds = fadeSeconds
    }

    /// The transition this interval meets the one before it with, when the group has no say.
    func transition(group: GroupTransition) -> GroupTransition { transition ?? group }

    /// The fade length for that transition.
    func fadeSeconds(group: Double) -> Double { fadeSeconds ?? group }

    /// The effective marshmallow end time (always starting from `start`, clamped to `end`).
    var marshmallowEndSeconds: Double {
        guard let seconds = marshmallowDurationSeconds, seconds.isFinite, seconds > 0 else {
            return end
        }
        return min(end, max(start + 0.05, start + seconds))
    }

    var duration: Double { end - start }
    /// Whole milliseconds, for the numeric fields.
    var startMilliseconds: Int {
        get { Int((start * 1000).rounded()) }
        set { start = Double(newValue) / 1000 }
    }
    var endMilliseconds: Int {
        get { Int((end * 1000).rounded()) }
        set { end = Double(newValue) / 1000 }
    }
}

/// What one export writes: the movie's ranges joined in order, with the captions as the viewer
/// shows them (`plan` nil: none).
struct ExportJob: Sendable {
    let movie: URL
    let plan: CaptionPlan?
    var ranges: [CaptionExportRange]
    let fill: CaptionFill?
    let shadow: CaptionShadow?
    let speakerFills: [String: CaptionFill]
    let nameplate: MotionCaptionBitmap?
    /// Drawn instead of `nameplate` on the plan's `iconsHidden` frames.
    var iconless: MotionCaptionBitmap? = nil
    /// Speaker icons drawn only on their own frames (the plan's `iconSpans`).
    var spanIcons: [CaptionSpanIcon] = []
    /// Stand-in image shown when no caption is on screen.
    var standIn: CaptionExportStandIn? = nil
    /// Timed image(s) (countdown or positioned box) drawn over their frames.
    var countdown: CaptionExportCountdown? = nil
    let allowBurned: Bool
    let output: URL
    /// A BGM mixed under the movie so it loops with it (`CaptionExport`).
    var music: CaptionExportMusic?
    /// Scales the exported video so its short edge is at most this many pixels (e.g. 720 for 720p).
    var maxShortEdge: Int? = nil
    /// The window the picture is written as; the open movie's 9:16 crop (user, 2026-11-21).
    var crop: CaptionCropRect? = nil
}

/// The files beside a clip exported with BGM, and beside the movie it came from: the movie's
/// ranges, kept so the clip can be made again, the clip's transcript so the library lists it,
/// and the mark that its audio already holds a BGM.
enum LoopClipFiles {
    struct SavedRanges: Codable, Equatable {
        let ranges: [CaptionExportRange]
    }

    struct SavedItem: Codable, Equatable {
        var start: Double? = nil
        var end: Double? = nil
        var marshmallow: Bool? = nil
        var marshmallowCaptions: Bool? = nil
        var marshmallowDuration: Double? = nil
        var linkedMovie: String? = nil
        var linkedGroup: String? = nil
        /// Version 3: this range's own transition, and a movie dropped between ranges.
        var transition: String? = nil
        var fadeSeconds: Double? = nil
        var insertedMovie: String? = nil
        var insertedDuration: Double? = nil
    }

    struct SavedGroup: Codable, Equatable {
        let name: String
        let ranges: [CaptionExportRange]
        var marshmallow: [Bool]? = nil
        var marshmallowCaptions: [Bool]? = nil
        var marshmallowDurations: [Double?]? = nil
        // Optional so a file written before per-group transitions still reads.
        var transition: String? = nil
        var fadeSeconds: Double? = nil
        var linkedMovie: String? = nil
        var linkedGroup: String? = nil
        /// Ranges and links in the order they play; nil in a file written before links moved
        /// between ranges (version 1: ranges, then the one link).
        var items: [SavedItem]? = nil
    }

    struct SavedGroups: Codable, Equatable {
        let version: Int
        let groups: [SavedGroup]
    }

    static func groupsURL(of movie: URL) -> URL {
        sidecar(of: movie, ".export-groups.json")
    }

    /// The movie's export sidecar. A republished revision starts with none, so the newest one a
    /// sibling revision of the same recording kept is copied beside this movie instead of losing
    /// the user's groups (2026-11-19).
    static func sidecar(of movie: URL, _ suffix: String) -> URL {
        let url = DeliveryCaptions.sibling(of: movie, suffix)
        let exists = FileManager.default.fileExists(atPath: url.path(percentEncoded: false))
        let revisions = movie.deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent()
        guard !exists, revisions.lastPathComponent == "revisions" else { return url }
        let others =
            (try? FileManager.default.contentsOfDirectory(
                at: revisions, includingPropertiesForKeys: nil)) ?? []
        let newest =
            others
            .map {
                DeliveryCaptions.sibling(
                    of: $0.appending(path: "delivery").appending(path: movie.lastPathComponent),
                    suffix)
            }
            .filter { FileManager.default.fileExists(atPath: $0.path(percentEncoded: false)) }
            .max { modified($0) < modified($1) }
        guard let newest, (try? FileManager.default.copyItem(at: newest, to: url)) != nil else {
            return url
        }
        return url
    }

    private static func modified(_ url: URL) -> Date {
        (try? url.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate)
            ?? .distantPast
    }

    static func savedGroups(of movie: URL) -> [ExportGroup] {
        guard let data = try? Data(contentsOf: groupsURL(of: movie)),
            let saved = try? JSONDecoder().decode(SavedGroups.self, from: data)
        else { return [] }
        return saved.groups.map { group in
            let ranges = group.ranges.enumerated().map { index, item in
                ExportRange(
                    start: item.start, end: item.end,
                    showsMarshmallow: group.marshmallow?.indices.contains(index) == true
                        ? group.marshmallow![index] : false,
                    showsCaptionsInMarshmallow: group.marshmallowCaptions?.indices.contains(
                        index) == true
                        ? group.marshmallowCaptions![index] : false,
                    marshmallowDurationSeconds: group.marshmallowDurations?.indices.contains(
                        index) == true
                        ? group.marshmallowDurations![index] : nil)
            }
            let linked = Self.linked(movie: group.linkedMovie, group: group.linkedGroup)
            return ExportGroup(
                name: group.name,
                items: Self.items(group, ranges: ranges, linked: linked),
                transition: group.transition.flatMap(GroupTransition.init(rawValue:)) ?? .cut,
                fadeSeconds: group.fadeSeconds ?? 0.5)
        }
    }

    /// A saved group's play order: the file's own items, or (version 1) its ranges then its link.
    private static func items(_ group: SavedGroup, ranges: [ExportRange], linked: LinkedGroup?)
        -> [GroupItem]
    {
        guard let saved = group.items else {
            return ranges.map(GroupItem.range) + (linked.map { [GroupItem.link($0)] } ?? [])
        }
        var order = ranges.makeIterator()
        var items: [GroupItem] = []
        for item in saved {
            if let link = Self.linked(movie: item.linkedMovie, group: item.linkedGroup) {
                items.append(.link(link))
            } else if let movie = item.insertedMovie, let duration = item.insertedDuration,
                !movie.isEmpty
            {
                items.append(
                    .movie(
                        InsertedMovie(url: URL(fileURLWithPath: movie), duration: duration)))
            } else if var range = order.next() {
                range.transition = item.transition.flatMap(GroupTransition.init(rawValue:))
                range.fadeSeconds = item.fadeSeconds
                items.append(.range(range))
            }
        }
        items += order.map(GroupItem.range)
        return items
    }

    /// The linked group a saved file names, when it names both halves.
    static func linked(movie: String?, group: String?) -> LinkedGroup? {
        guard let movie, let group, !movie.isEmpty, !group.isEmpty else { return nil }
        return .movie(URL(fileURLWithPath: movie), group: group)
    }

    static func saveGroups(_ groups: [ExportGroup], for movie: URL) {
        let payload = SavedGroups(
            version: 3,
            groups: groups.map { group in
                let hasMarshmallow = group.ranges.contains(where: \.showsMarshmallow)
                let hasDuration = group.ranges.contains { $0.marshmallowDurationSeconds != nil }
                return SavedGroup(
                    name: group.name,
                    ranges: group.ranges.map {
                        CaptionExportRange(start: $0.start, end: $0.end)
                    },
                    marshmallow: hasMarshmallow ? group.ranges.map(\.showsMarshmallow) : nil,
                    marshmallowCaptions: hasMarshmallow
                        ? group.ranges.map(\.showsCaptionsInMarshmallow) : nil,
                    marshmallowDurations: hasDuration
                        ? group.ranges.map(\.marshmallowDurationSeconds) : nil,
                    transition: group.transition == .cut ? nil : group.transition.rawValue,
                    fadeSeconds: group.transition.fades ? group.fadeSeconds : nil,
                    linkedMovie: group.links.first?.movie.path(percentEncoded: false),
                    linkedGroup: group.links.first?.group,
                    items: group.items.map { item in
                        if let link = item.link {
                            return SavedItem(
                                linkedMovie: link.movie.path(percentEncoded: false),
                                linkedGroup: link.group)
                        }
                        if let inserted = item.inserted {
                            return SavedItem(
                                insertedMovie: inserted.url.path(percentEncoded: false),
                                insertedDuration: inserted.duration)
                        }
                        guard let range = item.range else { return SavedItem() }
                        return SavedItem(
                            start: range.start, end: range.end,
                            marshmallow: range.showsMarshmallow,
                            marshmallowCaptions: range.showsCaptionsInMarshmallow,
                            marshmallowDuration: range.marshmallowDurationSeconds,
                            transition: range.transition?.rawValue,
                            fadeSeconds: range.fadeSeconds)
                    })
            })
        if let data = try? JSONEncoder().encode(payload) {
            try? data.write(to: groupsURL(of: movie), options: .atomic)
        }
    }

    static func rangesURL(of movie: URL) -> URL {
        sidecar(of: movie, ".export-ranges.json")
    }

    static func bgmMark(of clip: URL) -> URL { DeliveryCaptions.sibling(of: clip, ".bgm.json") }

    static func holdsBGM(_ clip: URL) -> Bool {
        FileManager.default.fileExists(atPath: bgmMark(of: clip).path(percentEncoded: false))
    }

    /// The movie's kept ranges; none when there are none or they cannot be read.
    static func savedRanges(of movie: URL) -> [ExportRange] {
        guard let data = try? Data(contentsOf: rangesURL(of: movie)),
            let saved = try? JSONDecoder().decode(SavedRanges.self, from: data)
        else { return [] }
        return saved.ranges.map { ExportRange(start: $0.start, end: $0.end) }
    }

    /// The cues the ranges show, on the clip's clock; a cue across a range's edge is cut there. A
    /// cue with less than half inside is left out: only its display's end falls there, not its
    /// speech (user, 2026-11-08).
    /// shortcut: cues hold no word times, so half stands in for "speech inside"; a range well
    /// inside one long cue loses it. Read the plan's onsets if clip transcripts come to matter.
    static func transcript(_ cues: [TranscriptCue], ranges: [CaptionExportRange]) -> String {
        var blocks: [String] = []
        var offset = 0.0
        for range in ranges {
            for cue in cues {
                let start = max(cue.startSeconds, range.start) - range.start + offset
                let end = min(cue.endSeconds, range.end) - range.start + offset
                guard end - start >= (cue.endSeconds - cue.startSeconds) / 2, end > start
                else { continue }
                blocks.append(
                    "\(blocks.count + 1)\n\(stamp(start)) --> \(stamp(end))\n\(cue.text)\n")
            }
            offset += range.end - range.start
        }
        return blocks.joined(separator: "\n")
    }

    static func stamp(_ seconds: Double) -> String {
        let total = Int((seconds * 1000).rounded())
        return String(
            format: "%02d:%02d:%02d,%03d", total / 3_600_000, total / 60000 % 60,
            total / 1000 % 60, total % 1000)
    }

    /// Where a clip of `movie` goes so the library lists it, as a folder of its own beside the
    /// recording's; the first free `-loop-<start second>` name. Nil unless `movie` lies in a
    /// folder named by the movie's canonical `-review` stem.
    static func output(movie: URL, recordingID: String?, start: Double) -> URL? {
        let stem = movie.deletingPathExtension().lastPathComponent
        let suffix = "-review"
        guard stem.hasSuffix(suffix), start.isFinite, start >= 0,
            let marker = stem.range(of: "_JST_")
        else { return nil }
        let namedFolder = String(stem[marker.upperBound...].dropLast(suffix.count))
        guard namedFolder.hasPrefix("replay-") || namedFolder.hasPrefix("youtube-"),
            recordingID == nil || recordingID == namedFolder
        else {
            return nil
        }
        let recordingFolder = recordingID ?? namedFolder
        var folder = movie.deletingLastPathComponent()
        while folder.lastPathComponent != recordingFolder {
            guard folder.pathComponents.count > 1 else { return nil }
            folder = folder.deletingLastPathComponent()
        }
        let base = "\(recordingFolder)-loop-\(Int(start))"
        for attempt in 1... {
            let label = attempt == 1 ? base : "\(base)-\(attempt)"
            let place = folder.deletingLastPathComponent().appending(path: label)
            if !FileManager.default.fileExists(atPath: place.path(percentEncoded: false)) {
                let name = stem.replacing(recordingFolder, with: label)
                return place.appending(path: "delivery").appending(path: name + ".mp4")
            }
        }
        return nil
    }

    /// Writes the transcript for every export; BGM-only metadata stays conditional.
    static func write(_ job: ExportJob, cues: [TranscriptCue]) throws {
        let transcriptURL = DeliveryCaptions.sibling(of: job.output, ".srt")
        let markURL = bgmMark(of: job.output)
        guard !FileManager.default.fileExists(atPath: transcriptURL.path(percentEncoded: false)),
            !FileManager.default.fileExists(atPath: markURL.path(percentEncoded: false))
        else { throw CocoaError(.fileWriteFileExists) }
        // Foundation does not support combining .atomic and .withoutOverwriting.
        try Data(transcript(cues, ranges: job.ranges).utf8).write(
            to: transcriptURL, options: .withoutOverwriting)
        guard let music = job.music else { return }
        let mark = try JSONEncoder().encode(["file": music.file.lastPathComponent])
        try mark.write(to: markURL, options: .withoutOverwriting)
        try JSONEncoder().encode(SavedRanges(ranges: job.ranges)).write(
            to: rangesURL(of: job.movie), options: .atomic)
    }
}

/// Free and total bytes of the volume holding a folder, and whether it is the startup volume.
struct VolumeSpace: Equatable, Sendable {
    let available: Int64
    let total: Int64
    let isStartup: Bool
}

/// The ranges chosen for export of the open movie, and the export itself: estimated against
/// the destination's free space, reported as it runs, cancellable, and shown in Finder after.
@MainActor @Observable
final class ExportModel {
    typealias Exporter =
        @Sendable (ExportJob, @escaping @Sendable (Int, Int) -> Void) async throws -> Void
    /// The startup volume keeps 30 GiB or 5 % of its size free, whichever is larger.
    nonisolated static let startupFloor: Int64 = 30 << 30
    nonisolated static let startupFloorFraction = 0.05
    /// Output size per source byte of the same length, with headroom for re-encoding.
    nonisolated static let sizeMargin = 1.25

    /// The open movie's ranges in the selected group's order; links are not ranges.
    var ranges: [ExportRange] {
        get { items.compactMap(\.range) }
        set { replaceRanges(with: newValue) }
    }

    /// The selected group's pieces in play order: its ranges and the other movies' groups.
    var items: [GroupItem] {
        get { groups.indices.contains(selectedGroupIndex) ? groups[selectedGroupIndex].items : [] }
        set {
            guard groups.indices.contains(selectedGroupIndex) else { return }
            groups[selectedGroupIndex].items = newValue
        }
    }

    /// Puts `ranges` in place of the range items, keeping every link where it sits.
    private func replaceRanges(with ranges: [ExportRange]) {
        var remaining = ranges[...]
        var kept: [GroupItem] = []
        for item in items {
            guard item.range != nil else {
                kept.append(item)
                continue
            }
            guard let next = remaining.first else { continue }
            remaining = remaining.dropFirst()
            kept.append(.range(next))
        }
        kept += remaining.map(GroupItem.range)
        items = kept
    }
    /// Where the next range starts, once marked.
    var pendingStart: Double?
    /// Burns the captions again into a movie that already has them (chosen explicitly).
    var allowsBurned = false
    /// Mixes the video's BGM into the export so that the export loops with it.
    var includesBGM = false
    /// Scales the exported video so its short edge is at most 720 px (default on).
    var outputs720p = true
    /// Clip groups (1, 2, 3, ...) managed for the open movie; the active group's ranges are
    /// mirrored in `ranges`.
    var groups: [ExportGroup] = [ExportGroup(name: "1")]
    var selectedGroupIndex: Int = 0
    /// The waveform can be expanded this far; finer than that is not useful on the measured bins.
    static let maximumWaveformZoom = 1_024.0
    /// Timeline zoom factor (1 = whole movie; > 1 zooms in around the playhead or visible window).
    var waveformZoom: Double = 1.0
    /// Normalized start of the visible waveform window (0...1).
    var waveformWindowStart: Double = 0.0
    private(set) var movie: URL?
    private(set) var progress: Double?
    private(set) var status: String?
    private(set) var finished: URL?
    @ObservationIgnored private(set) var task: Task<Void, Never>?
    @ObservationIgnored private let exporter: Exporter
    @ObservationIgnored private let space: @Sendable (URL) throws -> VolumeSpace
    /// Shows a finished export in Finder.
    @ObservationIgnored var workspace = NSWorkspace.shared

    init(
        exporter: @escaping Exporter = ExportModel.run,
        space: @escaping @Sendable (URL) throws -> VolumeSpace = ExportModel.volumeSpace
    ) {
        self.exporter = exporter
        self.space = space
    }

    var isExporting: Bool { progress != nil }
    var duration: Double { ranges.reduce(0) { $0 + $1.duration } }

    /// The open movie's 9:16 window, nil when it is written whole: read with the movie, written
    /// beside it so a group of another movie that references it finds the same shape
    /// (user, 2026-11-21).
    var crop: CropWindow?

    /// Whether the player shows the whole frame with the window drawn on it instead of the
    /// cropped picture: the range is adjusted while the movie keeps playing (user, 2026-11-21).
    var showsCropEditor = false

    /// The open movie's frame size, and its largest centred 9:16 window: nil for a movie that is
    /// already portrait, which needs no crop.
    private(set) var frameSize: (width: Int, height: Int)?

    var cropAvailable: Bool {
        frameSize.flatMap { CropWindow.centered(width: $0.width, height: $0.height) } != nil
    }

    /// Turns the crop on with the largest centred window, or off again.
    func toggleCrop() {
        guard let movie else { return }
        if crop != nil {
            crop = nil
            showsCropEditor = false
            try? CropSettings.save(nil, for: movie)
            return
        }
        guard let frameSize,
            let window = CropWindow.centered(
                width: frameSize.width, height: frameSize.height)
        else { return }
        crop = window
        // The window it just drew is where it goes, so the editor opens on it.
        showsCropEditor = true
        try? CropSettings.save(window, for: movie)
    }

    /// Keeps the window the crop editor drew.
    func setCrop(_ window: CropWindow?) {
        crop = window
        guard let movie else { return }
        try? CropSettings.save(window, for: movie)
    }

    /// Another movie starts with no ranges; a running export carries on.
    func open(_ movie: URL?) {
        guard movie != self.movie else { return }
        self.movie = movie
        crop = movie.flatMap(CropSettings.load)
        showsCropEditor = false
        frameSize = nil
        if let movie {
            Task { [weak self] in
                let size = await CropSettings.frameSize(of: movie)
                guard let self, self.movie == movie else { return }
                frameSize = size
            }
        }
        let loadedGroups = movie.map(LoopClipFiles.savedGroups) ?? []
        if !loadedGroups.isEmpty {
            groups = loadedGroups
            selectedGroupIndex = 0
        } else {
            let legacy = movie.map(LoopClipFiles.savedRanges) ?? []
            groups = [ExportGroup(name: "1", ranges: legacy)]
            selectedGroupIndex = 0
        }
        if let movie, !ranges.isEmpty, !ranges.contains(where: \.showsMarshmallow),
            let data = try? Data(contentsOf: CaptionStandIn.marshmallowSidecarURL(beside: movie)),
            let sidecar = try? JSONDecoder().decode(
                CaptionStandIn.MarshmallowSidecar.self, from: data),
            !sidecar.intervals.isEmpty
        {
            let rate = Double(max(1, sidecar.rate))
            var chosen = ranges
            for index in chosen.indices {
                let startFrame = Int((chosen[index].start * rate).rounded())
                let endFrame = Int((chosen[index].end * rate).rounded())
                if let match = sidecar.intervals.first(where: {
                    $0.startFrame < endFrame && startFrame < $0.endFrame
                }) {
                    chosen[index].showsMarshmallow = true
                    chosen[index].showsCaptionsInMarshmallow = !(match.hidesCaptions ?? true)
                    let fullFrames = max(1, endFrame - startFrame)
                    let shownFrames = max(1, match.endFrame - match.startFrame)
                    if shownFrames < fullFrames - 1 {
                        chosen[index].marshmallowDurationSeconds = Double(shownFrames) / rate
                    }
                }
            }
            if !chosen.contains(where: \.showsMarshmallow) {
                chosen[0].showsMarshmallow = true
                chosen[0].showsCaptionsInMarshmallow =
                    !(sidecar.intervals[0].hidesCaptions ?? true)
            }
            ranges = chosen
            saveGroups()
        }
        // A movie whose own audio already carries music is exported with that music, never with a
        // library BGM on top: two beds at once is the doubling the viewer plays without.
        includesBGM = !ranges.isEmpty && !(movie.map(LoopClipFiles.holdsBGM) ?? false)
        pendingStart = nil
        allowsBurned = false
        waveformZoom = 1.0
        waveformWindowStart = 0.0
        if !isExporting {
            status = nil
            finished = nil
        }
    }

    /// Selects clip group `index`.
    func selectGroup(at index: Int) {
        guard groups.indices.contains(index) else { return }
        selectedGroupIndex = index
        pendingStart = nil
    }

    /// Adds a new numbered clip group (1, 2, 3, ...) and switches to it.
    func addGroup() {
        let next = groups.count + 1
        groups.append(ExportGroup(name: "\(next)"))
        selectedGroupIndex = groups.count - 1
        pendingStart = nil
        saveGroups()
    }

    /// The ranges picked with Cmd-click, for the context menu's new group (user, 2026-11-20).
    var pickedRanges: Set<UUID> = []

    /// The picked ranges, in the order the current group lists them.
    var pickedInOrder: [ExportRange] {
        ranges.filter { pickedRanges.contains($0.id) }
    }

    /// Cmd-click: pick a range or drop it from the picks.
    func togglePick(_ range: ExportRange) {
        if pickedRanges.contains(range.id) {
            pickedRanges.remove(range.id)
        } else {
            pickedRanges.insert(range.id)
        }
    }

    /// This interval's own transition: what the animation between it and the interval before it
    /// is, whatever the group says (user, 2026-11-20). Nil follows the group.
    func setTransition(_ transition: GroupTransition?, for range: ExportRange) {
        guard let index = items.firstIndex(where: { $0.range?.id == range.id }),
            var chosen = items[index].range
        else { return }
        chosen.transition = transition
        items[index] = .range(chosen)
        saveGroups()
    }

    /// This interval's own fade length, in seconds.
    func setFadeSeconds(_ seconds: Double?, for range: ExportRange) {
        guard let index = items.firstIndex(where: { $0.range?.id == range.id }),
            var chosen = items[index].range
        else { return }
        chosen.fadeSeconds = seconds.map { min(max($0, 0.1), 3) }
        items[index] = .range(chosen)
        saveGroups()
    }

    /// A movie dropped between the group's ranges, played whole where it lands. It goes after
    /// the picked ranges when some are picked, else at the end (user, 2026-11-20).
    func insertMovie(url: URL, duration: Double) {
        guard duration.isFinite, duration > 0, groups.indices.contains(selectedGroupIndex) else {
            return
        }
        let item = GroupItem.movie(InsertedMovie(url: url, duration: duration))
        if let last = items.lastIndex(where: {
            $0.range.map { pickedRanges.contains($0.id) } == true
        }) {
            items.insert(item, at: last + 1)
        } else {
            items.append(item)
        }
        saveGroups()
    }

    /// Reads a dropped movie's length; replaced in tests.
    @ObservationIgnored var movieDuration: @Sendable (URL) async -> Double? = { url in
        guard let duration = try? await AVURLAsset(url: url).load(.duration).seconds,
            duration.isFinite, duration > 0
        else { return nil }
        return duration
    }

    /// Drops `url` between the ranges once its length is known; a movie that cannot be read is
    /// left out rather than joining as an empty piece.
    func insertMovie(_ url: URL) async {
        guard let duration = await movieDuration(url) else { return }
        insertMovie(url: url, duration: duration)
    }

    /// Takes an item out of the group: a range, a link or a dropped movie.
    func remove(_ item: GroupItem) {
        items.removeAll { $0.id == item.id }
        saveGroups()
    }

    /// A new clip group holding `ranges`, in the order the current group lists them
    /// (user, 2026-11-20: Cmd-click ranges, then the range's context menu).
    func newGroup(from ranges: [ExportRange]) {
        let ids = Set(ranges.map(\.id))
        let chosen = items.compactMap(\.range).filter { ids.contains($0.id) }
        guard !chosen.isEmpty else { return }
        groups.append(ExportGroup(name: "\(groups.count + 1)", ranges: chosen))
        selectedGroupIndex = groups.count - 1
        pendingStart = nil
        saveGroups()
    }

    /// Removes clip group `index` when more than one exists, switching to a neighbour.
    func removeGroup(at index: Int) {
        guard groups.count > 1, groups.indices.contains(index) else { return }
        groups.remove(at: index)
        selectedGroupIndex = min(selectedGroupIndex, groups.count - 1)
        pendingStart = nil
        saveGroups()
    }

    /// How the current group meets the content before it: between the movie's groups and
    /// between the movie and its linked group.
    func setTransition(_ transition: GroupTransition) {
        guard groups.indices.contains(selectedGroupIndex) else { return }
        groups[selectedGroupIndex].transition = transition
        saveGroups()
    }

    /// The current group's fade length, kept inside the range the encoder joins cleanly.
    func setFadeSeconds(_ seconds: Double) {
        guard groups.indices.contains(selectedGroupIndex), seconds.isFinite else { return }
        groups[selectedGroupIndex].fadeSeconds = min(max(seconds, 0.1), 3)
        saveGroups()
    }

    /// Replaces the group's links with `link` (nil: none), keeping the ranges in place.
    func setLinked(_ link: LinkedGroup?) {
        guard groups.indices.contains(selectedGroupIndex) else { return }
        items = ranges.map(GroupItem.range) + (link.map { [GroupItem.link($0)] } ?? [])
        saveGroups()
    }

    /// Adds another movie's group to the selected group, after what it already exports.
    func addLink(_ link: LinkedGroup) {
        guard groups.indices.contains(selectedGroupIndex) else { return }
        items.append(.link(link))
        saveGroups()
    }

    /// Takes one linked group out, leaving the rest of the order as it is.
    func removeLink(_ id: UUID) {
        guard groups.indices.contains(selectedGroupIndex) else { return }
        items.removeAll { $0.id == id }
        saveGroups()
    }

    /// A range as the panel edits it: the item with this id, changed in place.
    func update(_ range: ExportRange) {
        guard groups.indices.contains(selectedGroupIndex),
            let index = items.firstIndex(where: { $0.id == range.id })
        else { return }
        items[index] = .range(range)
        saveGroups()
    }

    /// Persists all clip groups beside `movie`.
    func saveGroups() {
        guard let movie else { return }
        LoopClipFiles.saveGroups(groups, for: movie)
    }

    /// Adjusts `waveformZoom` around `anchorFraction` (0...1 of the movie) and clamps the window.
    func zoomWaveform(to factor: Double, anchorFraction: Double = 0.5) {
        let clamped = min(max(factor, 1.0), Self.maximumWaveformZoom)
        let oldSpan = 1.0 / max(waveformZoom, 1.0)
        let newSpan = 1.0 / clamped
        let anchor = min(max(anchorFraction, 0.0), 1.0)
        let target = waveformWindowStart + anchor * oldSpan
        waveformZoom = clamped
        waveformWindowStart = min(max(target - anchor * newSpan, 0.0), max(0.0, 1.0 - newSpan))
    }

    /// Moves the visible waveform window by `fraction` of the movie. Positive is later.
    func panWaveform(by fraction: Double) {
        guard fraction.isFinite else { return }
        let span = 1.0 / max(waveformZoom, 1.0)
        waveformWindowStart = min(max(waveformWindowStart + fraction, 0), max(0, 1 - span))
    }

    /// Centres the visible window on `fraction` of the movie (the playhead, while following it).
    func centerWaveform(on fraction: Double) {
        guard fraction.isFinite, waveformZoom > 1.01 else { return }
        let span = 1.0 / waveformZoom
        let start = min(max(fraction - span / 2, 0), max(0, 1 - span))
        guard start != waveformWindowStart else { return }
        waveformWindowStart = start
    }

    /// Follows the playhead by scrolling a page at a time: the window moves only once the
    /// playhead reaches its last quarter (or leaves it), so the waveform stays still while it
    /// plays and is not re-measured every frame.
    func followWaveform(on fraction: Double) {
        guard fraction.isFinite, waveformZoom > 1.01 else { return }
        let span = 1.0 / waveformZoom
        let offset = fraction - waveformWindowStart
        guard offset < 0 || offset > span * Self.followScrollAt else { return }
        centerWaveform(on: fraction)
    }

    /// Where in the visible window the playhead starts scrolling it.
    nonisolated static let followScrollAt = 0.75

    func markStart(at seconds: Double) { pendingStart = max(0, seconds) }

    /// Adds the range from the marked start to `seconds` (either way round).
    func markEnd(at seconds: Double) {
        guard let start = pendingStart, seconds != start else { return }
        items.append(.range(ExportRange(start: min(start, seconds), end: max(start, seconds))))
        pendingStart = nil
        saveGroups()
    }

    func add(_ clip: ClipPoint) {
        items += clip.ranges.map { .range(ExportRange(start: $0.start, end: $0.end)) }
        saveGroups()
    }

    /// Reorders the group's pieces, links and ranges alike.
    func move(from source: IndexSet, to destination: Int) {
        items.move(fromOffsets: source, toOffset: destination)
        saveGroups()
    }

    func remove(_ range: ExportRange) {
        items.removeAll { $0.id == range.id }
        saveGroups()
    }

    /// The selected group's pieces in the export's own order: its ranges and the other movies'
    /// groups, so 順に再生 plays what the join export writes.
    var joinPieces: [ExportJoin.Piece] {
        guard let movie, groups.indices.contains(selectedGroupIndex) else { return [] }
        return ExportJoin.pieces(groups: [groups[selectedGroupIndex]], movie: movie)
    }

    /// The ranges as a clip, to preview them with the clips' playback.
    func preview(_ chosen: [ExportRange]) -> ClipPoint {
        ClipPoint(
            id: "export", kind: "export", duration: chosen.reduce(0) { $0 + $1.duration },
            ranges: chosen.map { ClipRange(start: $0.start, end: $0.end) }, title: "書き出し範囲",
            summary: "")
    }

    /// Why the ranges cannot be exported with these captions now; nil when they can.
    func problem(captions: CaptionsModel) -> String? {
        if isExporting { return "書き出し中です" }
        if movie == nil { return "動画が開かれていません" }
        let group = groups.indices.contains(selectedGroupIndex) ? groups[selectedGroupIndex] : nil
        if ranges.isEmpty && group?.movies.isEmpty != false { return "書き出す範囲がありません" }
        if let missing = (group?.movies ?? []).first(where: {
            !FileManager.default.fileExists(atPath: $0.url.path(percentEncoded: false))
        }) {
            return "差し込んだ動画が見つかりません: \(missing.url.lastPathComponent)"
        }
        if ranges.contains(where: { !($0.start >= 0 && $0.start < $0.end) }) {
            return "開始が終了より前でない範囲があります"
        }
        if let missing = linkedProblem() { return missing }
        if captions.isShown, captions.captions?.plan.burned == true, !allowsBurned {
            return "この動画には字幕が焼き込み済みです。二重に書き込むなら「二重焼き込みを許可」をオンにしてください"
        }
        return nil
    }

    /// The first linked group that is gone, named so it can be unlinked or relinked.
    func linkedProblem() -> String? {
        for link in groups.flatMap(\.links) {
            if !FileManager.default.fileExists(atPath: link.movie.path(percentEncoded: false)) {
                return "リンクした動画が見つかりません: \(link.movie.lastPathComponent)"
            }
            if link.ranges == nil {
                return
                    "リンクしたグループ「\(link.group)」が\(link.movie.deletingPathExtension().lastPathComponent)にありません"
            }
        }
        return nil
    }

    /// The pieces this export joins: every group's items in order, a link's own movie included.
    func pieces() -> [ExportJoin.Piece] {
        guard let movie else { return [] }
        return ExportJoin.pieces(groups: groups, movie: movie)
    }

    /// Frame intervals where the marshmallow card is enabled in `ranges`, starting from each
    /// interval's first frame for its configured duration (or the full interval when unset).
    func marshmallowIntervals(rate: Int = 30) -> [CaptionStandIn.MarshmallowSidecar.Interval] {
        let fps = Double(max(1, rate))
        return ranges.filter(\.showsMarshmallow).compactMap { range in
            let first = Int((range.start * fps).rounded())
            let rangeEnd = Int((range.end * fps).rounded())
            let last = min(rangeEnd, Int((range.marshmallowEndSeconds * fps).rounded()))
            guard first < last else { return nil }
            return CaptionStandIn.MarshmallowSidecar.Interval(
                startFrame: first, endFrame: last,
                hidesCaptions: !range.showsCaptionsInMarshmallow)
        }
    }

    /// Where a debug export goes: the checkout's ignored work root, never the delivery's folder,
    /// so a verification run cannot be mistaken for a delivered clip.
    nonisolated static func debugDirectory(checkout: URL?) -> URL? {
        checkout?.appending(path: "edits/work/export-debug", directoryHint: .isDirectory)
    }

    /// The name a debug export of `movie` takes: the movie's stem and the first range's start.
    nonisolated static func debugOutput(movie: URL, ranges: [ExportRange], in directory: URL)
        -> URL
    {
        let start = ranges.first.map { Int($0.start) } ?? 0
        return directory.appending(
            path: "\(movie.deletingPathExtension().lastPathComponent)-debug-\(start)s.mp4")
    }

    /// Writes the configured ranges as one 720p movie in the work root, for checking the export
    /// without publishing a clip: the same ranges, captions, BGM loop and 720p switch a real
    /// export uses. Returns the output, or nil with `status` set when it cannot start.
    @discardableResult
    func debugExport(
        captions: CaptionsModel, music: CaptionExportMusic? = nil, cues: [TranscriptCue] = [],
        checkout: URL? = BGMLibraryModel.checkout
    ) -> URL? {
        guard let movie else {
            status = "書き出せません: 動画が開かれていません"
            return nil
        }
        guard let directory = Self.debugDirectory(checkout: checkout) else {
            status = "書き出せません: チェックアウトが見つかりません"
            return nil
        }
        do {
            try FileManager.default.createDirectory(
                at: directory, withIntermediateDirectories: true)
        } catch {
            status = "書き出せません: \(Self.reason(error))"
            return nil
        }
        outputs720p = true
        let output = Self.debugOutput(movie: movie, ranges: ranges, in: directory)
        // A debug run replaces its own earlier output; nothing else is ever overwritten.
        if FileManager.default.fileExists(atPath: output.path(percentEncoded: false)) {
            do {
                try FileManager.default.removeItem(at: output)
            } catch {
                status = "書き出せません: \(Self.reason(error))"
                return nil
            }
        }
        export(to: output, captions: captions, music: music, cues: cues)
        return status?.hasPrefix("書き出せません") == true ? nil : output
    }

    /// Exports the ranges to `output` with the captions as `captions` shows them.
    func export(
        to output: URL, captions: CaptionsModel, music: CaptionExportMusic? = nil,
        cues: [TranscriptCue] = []
    ) {
        guard problem(captions: captions) == nil, let movie else { return }
        let transcriptURL = DeliveryCaptions.sibling(of: output, ".srt")
        let markURL = LoopClipFiles.bgmMark(of: output)
        guard !FileManager.default.fileExists(atPath: transcriptURL.path(percentEncoded: false)),
            !FileManager.default.fileExists(atPath: markURL.path(percentEncoded: false))
        else {
            finished = nil
            status = "書き出せません:出力先の字幕またはBGM記録が既にあります"
            return
        }
        // Prove the destination accepts a write before minutes of encoding: a folder the app may
        // not write (an unpermitted volume, a read-only folder) fails at once and says why.
        if let problem = Self.writeProblem(in: output.deletingLastPathComponent()) {
            finished = nil
            status = "書き出せません: \(problem)"
            return
        }
        if FileManager.default.fileExists(atPath: output.path(percentEncoded: false)) {
            finished = nil
            status = "書き出せません: 同じ名前のファイルが既にあります: \(output.lastPathComponent)"
            return
        }
        // The plan as the player shows it: placed, without hidden speakers.
        if captions.marshmallowEnabled {
            let rate = captions.captions?.plan.rate ?? captions.marshmallowSidecar?.rate ?? 30
            let chosen = marshmallowIntervals(rate: rate)
            if !chosen.isEmpty {
                captions.updateMarshmallowIntervals(chosen)
            }
        }
        let shown = captions.isShown ? captions.placed : nil
        let standIn = captions.effectiveStandIn.flatMap { image in
            captions.standInSlot.map { slot in
                CaptionExportStandIn(
                    image: image, slot: slot,
                    windows: captions.effectiveStandInWindows,
                    hiddenCaptionWindows: captions.effectiveStandInHiddenCaptionWindows,
                    fadeSeconds: captions.effectiveStandInFadeSeconds)
            }
        }
        let countdown: CaptionExportCountdown? =
            captions.countdownFrames.flatMap { span in
                captions.countdown.isEmpty
                    ? nil
                    : CaptionExportCountdown(
                        images: captions.countdown, startFrame: span.start, endFrame: span.end,
                        box: captions.countdownBox, fadeSeconds: CaptionStandIn.fadeSeconds)
            }
        var job = ExportJob(
            movie: movie, plan: shown,
            ranges: ranges.map { CaptionExportRange(start: $0.start, end: $0.end) },
            fill: captions.fill, shadow: captions.shadow,
            speakerFills: captions.speakerFills,
            nameplate: shown == nil ? nil : captions.underlay?.bitmap,
            iconless: shown == nil ? nil : captions.iconless?.bitmap,
            spanIcons: shown == nil ? [] : captions.spanIcons,
            standIn: captions.isShown ? standIn : nil,
            countdown: captions.isShown ? countdown : nil,
            allowBurned: allowsBurned, output: output, music: music,
            maxShortEdge: outputs720p ? 720 : nil, crop: crop?.crop)
        // Every joined piece is written once, so the space check covers them all.
        let seconds = max(duration, pieces().reduce(0) { $0 + $1.seconds })
        progress = 0
        status = "書き出し中…"
        finished = nil
        task = Task { [exporter, space] in
            // Every path clears the progress, or the button stays disabled for good.
            defer { progress = nil }
            do {
                try await Self.checkSpace(job, seconds: seconds, space: space)
                if music != nil {
                    // What is cut at the wrap must be a pause, whatever was marked.
                    let flags = ranges.map {
                        (
                            $0.showsMarshmallow, $0.showsCaptionsInMarshmallow,
                            $0.marshmallowDurationSeconds
                        )
                    }
                    job.ranges = try await LoopBoundary.snapped(movie: movie, ranges: job.ranges)
                    ranges = job.ranges.enumerated().map { index, item in
                        let saved =
                            flags.indices.contains(index) ? flags[index] : (false, false, nil)
                        return ExportRange(
                            start: item.start, end: item.end,
                            showsMarshmallow: saved.0, showsCaptionsInMarshmallow: saved.1,
                            marshmallowDurationSeconds: saved.2)
                    }
                    if captions.marshmallowEnabled {
                        let rate =
                            captions.captions?.plan.rate ?? captions.marshmallowSidecar?.rate ?? 30
                        let updated = marshmallowIntervals(rate: rate)
                        if !updated.isEmpty {
                            captions.updateMarshmallowIntervals(updated)
                            if let old = job.standIn {
                                job.standIn = CaptionExportStandIn(
                                    image: old.image, slot: old.slot,
                                    windows: captions.effectiveStandInWindows,
                                    hiddenCaptionWindows: captions
                                        .effectiveStandInHiddenCaptionWindows,
                                    fadeSeconds: old.fadeSeconds)
                            }
                        }
                    }
                }
                let job = job
                let (fractions, continuation) = AsyncStream.makeStream(
                    of: Double.self, bufferingPolicy: .bufferingNewest(1))
                let pieces = self.pieces()
                async let done: Void =
                    ExportJoin.joins(pieces, movie: movie)
                    ? Self.join(
                        pieces, job: job, output: output,
                        jingle: JingleLibrary.firstMovieURL(),
                        progress: { done, total in
                            continuation.yield(total > 0 ? Double(done) / Double(total) : 0)
                        }, finish: { continuation.finish() })
                    : Self.write(job, exporter, continuation)
                for await fraction in fractions { progress = fraction }
                try await done
                do {
                    try LoopClipFiles.write(job, cues: cues)
                } catch {
                    // The movie is the deliverable: keep it, show it, and say what was left out
                    // rather than reporting a failed export over a written file.
                    finished = output
                    status =
                        "動画は書き出しましたが、字幕を書き出せませんでした: \(Self.reason(error))"
                    workspace.activateFileViewerSelecting([output])
                    return
                }
                finished = output
                status = "書き出しました: \(output.lastPathComponent)"
                if music != nil, let check = try? await LoopAudioCheck.measure(output),
                    !check.isClean
                {
                    status! += "（ループの音声に問題: \(check.problems.joined(separator: "; "))）"
                }
                workspace.activateFileViewerSelecting([output])
            } catch is CancellationError {
                status = "書き出しをキャンセルしました"
            } catch {
                status = "書き出せません: \(Self.describe(error))"
            }
        }
    }

    func cancel() { task?.cancel() }

    /// Our errors' Japanese text; CaptionRender's own description otherwise.
    nonisolated static func describe(_ error: any Error) -> String {
        reason(error)
    }

    /// An error in the words the user can act on: our own text; a file system error's localized
    /// description, which names the permission or volume at fault; else the error's own
    /// description, since a Swift error only has the generic "operation couldn’t be completed".
    nonisolated static func reason(_ error: any Error) -> String {
        if let described = (error as? LocalizedError)?.errorDescription { return described }
        let ns = error as NSError
        let system = [NSCocoaErrorDomain, NSPOSIXErrorDomain].contains(ns.domain)
        return system && !ns.localizedDescription.isEmpty
            ? ns.localizedDescription : String(describing: error)
    }

    /// Why an export cannot write into `directory` now, nil when it can: an empty probe file
    /// proves the permission, and names the folder and the system's reason when it fails.
    nonisolated static func writeProblem(
        in directory: URL, fileManager: FileManager = .default
    ) -> String? {
        var isDirectory: ObjCBool = false
        guard
            fileManager.fileExists(
                atPath: directory.path(percentEncoded: false), isDirectory: &isDirectory),
            isDirectory.boolValue
        else { return "保存先のフォルダがありません: \(directory.path(percentEncoded: false))" }
        let probe = directory.appending(path: ".write-probe-\(UUID().uuidString)")
        do {
            try Data().write(to: probe, options: .withoutOverwriting)
        } catch {
            return "保存先に書き込めません: \(directory.path(percentEncoded: false))（\(reason(error))）"
        }
        try? fileManager.removeItem(at: probe)
        return nil
    }

    func revealFinished() {
        if let finished { workspace.activateFileViewerSelecting([finished]) }
    }

    /// Shows `url` in Finder (a debug export, before its run finishes recording it).
    func reveal(_ url: URL) { workspace.activateFileViewerSelecting([url]) }

    nonisolated static func write(
        _ job: ExportJob, _ exporter: Exporter, _ progress: AsyncStream<Double>.Continuation
    ) async throws {
        defer { progress.finish() }
        try await exporter(job) { done, total in
            progress.yield(total > 0 ? Double(done) / Double(total) : 0)
        }
    }

    /// ffmpeg, which joins the pieces; the Homebrew one this machine installs.
    nonisolated static var ffmpeg: URL {
        let homebrew = URL(fileURLWithPath: "/opt/homebrew/bin/ffmpeg")
        return FileManager.default.isExecutableFile(atPath: homebrew.path(percentEncoded: false))
            ? homebrew : URL(fileURLWithPath: "/usr/local/bin/ffmpeg")
    }

    /// What one piece draws: the open movie's own panel state, or another movie's own saved look.
    /// The other movie's plan alone would draw the delivery's default style, not the style the
    /// viewer saved for that movie (user, 2026-11-21).
    nonisolated static func pieceLook(
        same: Bool,
        open: (fill: CaptionFill?, shadow: CaptionShadow?, fills: [String: CaptionFill]),
        look: SavedCaptionLook?, plan: CaptionPlan?
    ) -> (fill: CaptionFill?, shadow: CaptionShadow?, fills: [String: CaptionFill]) {
        same
            ? open
            : (look?.fill(plan: plan), look?.shadow, look?.speakerFills(plan: plan) ?? [:])
    }

    /// Renders every piece on its own movie, then joins them with the effects their groups ask
    /// for. The temporary folder beside the output is removed whatever happens; the output name
    /// was checked to be free before the render started.
    /// The movie seconds a join's pieces make, which its BGM loop must span.
    nonisolated static func joinSeconds(_ pieces: [ExportJoin.Piece]) -> Double {
        pieces.reduce(0.0) { total, piece in
            total + piece.ranges.reduce(0.0) { $0 + $1.end - $1.start }
        }
    }

    nonisolated static func join(
        _ pieces: [ExportJoin.Piece], job: ExportJob, output: URL, jingle: URL?,
        progress: @escaping @Sendable (Int, Int) -> Void,
        finish: @escaping @Sendable () -> Void
    ) async throws {
        defer { finish() }
        let folder = output.deletingLastPathComponent()
            .appending(path: ".join-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        var rendered: [URL] = []
        var durations: [Double] = []
        var canvas: (width: Int, height: Int)?
        var rate = 0
        // One loop under the whole join, so the bed carries on across a piece switch: the join's
        // length chooses it once and each piece starts where the one before it ended
        // (user, 2026-11-21).
        let joinSeconds = Self.joinSeconds(pieces)
        let music = (try? await job.music?.fitted(seconds: joinSeconds)) ?? job.music
        // Where each piece's audio begins once the crossfades have overlapped them: the bed
        // starts there, not a fade later, so the music keeps its place across a switch instead
        // of skipping by the fade length (user, 2026-11-21).
        let begins = ExportJoin.bedStarts(pieces)
        for (index, piece) in pieces.enumerated() {
            progress(index, pieces.count + 1)
            let same = piece.movie == job.movie
            // The open movie keeps the fills and placement the panel shows; another movie's own
            // plan draws its captions, nameplate and icons as its delivery does. An unreadable
            // plan stops the join: a piece without its captions is not the export asked for.
            let own = same ? nil : try DeliveryCaptions.load(movie: piece.movie)
            let layers =
                own.map(Self.layers) ?? (job.nameplate, job.iconless, job.spanIcons)
            let drawn = (nameplate: layers.0, iconless: layers.1, spanIcons: layers.2)
            let look = same ? nil : SavedCaptionLook.saved(for: piece.movie)
            let drawnLook = Self.pieceLook(
                same: same, open: (job.fill, job.shadow, job.speakerFills), look: look,
                plan: own?.plan)
            let file = folder.appending(path: String(format: "piece-%03d.mp4", index))
            let piecePlan = same ? job.plan : own?.plan
            let pieceRanges = piece.ranges.map { CaptionExportRange(start: $0.start, end: $0.end) }
            let pieceCrop = same ? job.crop : nil
            if await CropExport.isFractional(piece.movie) {
                // The caption renderer's grid is whole-number: a piece from a 23.976 fps movie is
                // written by ffmpeg, which cannot draw its captions (user, 2026-11-21).
                guard piecePlan == nil else {
                    throw CropExportError.captionsNeedWholeRate(piece.movie.lastPathComponent)
                }
                // The bed is mixed by the caption renderer, so a piece it cannot write would
                // leave a hole in it: say so instead of writing one.
                guard music == nil else { throw CropExportError.musicNeedsWholeRate }
                let pieceJob = ExportJob(
                    movie: piece.movie, plan: nil, ranges: pieceRanges, fill: nil, shadow: nil,
                    speakerFills: [:], nameplate: nil, allowBurned: false, output: file,
                    maxShortEdge: job.maxShortEdge, crop: pieceCrop)
                try await CropExport.run(pieceJob, progress: { _, _ in })
                rendered.append(file)
                durations.append(
                    (try? await AVURLAsset(url: file).load(.duration).seconds)
                        ?? piece.seconds)
                if canvas == nil {
                    let track = try await AVURLAsset(url: file).loadTracks(withMediaType: .video)
                        .first
                    guard let track else {
                        throw ExportJoinError.noVideo(piece.movie.lastPathComponent)
                    }
                    let size = try await track.load(.naturalSize)
                    canvas = (Int(size.width.rounded()), Int(size.height.rounded()))
                    rate = max(1, Int((try await track.load(.nominalFrameRate)).rounded()))
                }
                continue
            }
            let report = try await CaptionExport.export(
                movie: piece.movie, plan: same ? job.plan : own?.plan,
                ranges: piece.ranges.map { CaptionExportRange(start: $0.start, end: $0.end) },
                layout: same ? nil : own?.layout, faces: same ? nil : own?.faces,
                fill: drawnLook.fill, shadow: drawnLook.shadow,
                speakerFills: drawnLook.fills,
                nameplate: drawn.nameplate, iconless: drawn.iconless,
                spanIcons: drawn.spanIcons,
                standIn: same ? job.standIn : nil, countdown: same ? job.countdown : nil,
                output: file, allowBurned: same && job.allowBurned,
                // The written movie keeps the open movie's BGM for every piece, other movies'
                // footage included (user, 2026-11-21): one track, one gain, throughout.
                music: music?.starting(at: begins[index]),
                // The open movie's 9:16 window is how its own pieces are written; another movie's
                // footage keeps its own frame and the join pads it onto the canvas.
                maxShortEdge: job.maxShortEdge, crop: same ? job.crop : nil)
            rendered.append(file)
            durations.append(report.duration)
            if canvas == nil {
                let asset = AVURLAsset(url: file)
                guard let track = try await asset.loadTracks(withMediaType: .video).first else {
                    throw ExportJoinError.noVideo(piece.movie.lastPathComponent)
                }
                let size = try await track.load(.naturalSize)
                canvas = (Int(size.width.rounded()), Int(size.height.rounded()))
                rate = max(1, Int((try await track.load(.nominalFrameRate)).rounded()))
            }
        }
        guard let canvas, rate > 0 else {
            throw ExportJoinError.noVideo(output.lastPathComponent)
        }
        let arguments = ExportJoin.arguments(
            pieces: pieces, rendered: rendered, durations: durations, canvas: canvas, rate: rate,
            jingle: jingle, output: output)
        let result = await BGMLibraryModel.run(
            ffmpeg, arguments, in: folder,
            environment: ["PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"])
        guard result.status == 0 else { throw ExportJoinError.ffmpeg(result.output) }
        progress(pieces.count + 1, pieces.count + 1)
    }

    /// Another movie's captions as its own delivery draws them: its nameplate with the speakers'
    /// icons, the icons that show only on their captions, and its placed spans.
    nonisolated static func layers(_ captions: DeliveryCaptions) -> (
        nameplate: MotionCaptionBitmap?, iconless: MotionCaptionBitmap?,
        spanIcons: [CaptionSpanIcon]
    ) {
        let plan = captions.plan
        let showing = Set(captions.speakerIcons.keys)
        let icons = try? CaptionSpeakerIcons.bitmap(
            plan, icons: captions.speakerIcons, showing: showing)
        let iconlessIcons = try? CaptionSpeakerIcons.bitmap(
            plan, icons: captions.speakerIcons, showing: [])
        let placed =
            (try? CaptionPlacement.resolve(
                plan: plan, layout: captions.layout, faces: captions.faces)) ?? plan
        return (
            CaptionUnderlay.bitmap(
                nameplate: captions.nameplate, icons: icons,
                width: plan.width, height: plan.height),
            plan.iconsHidden == nil
                ? nil
                : CaptionUnderlay.bitmap(
                    nameplate: captions.nameplate, icons: iconlessIcons,
                    width: plan.width, height: plan.height),
            (try? CaptionSpeakerIcons.spanIcons(
                placed, icons: captions.speakerIcons, showing: showing)) ?? []
        )
    }

    /// Refuses an export whose estimated size (the source's bytes per second over the
    /// exported length, with margin) would leave the destination below its floor.
    nonisolated static func checkSpace(
        _ job: ExportJob, seconds: Double, space: @Sendable (URL) throws -> VolumeSpace
    ) async throws {
        let length = try await AVURLAsset(url: job.movie).load(.duration).seconds
        guard let source = try job.movie.resourceValues(forKeys: [.fileSizeKey]).fileSize,
            length.isFinite, length > 0
        else { throw ExportSpaceError.unknownLength }
        let estimate = Int64(Double(source) / length * seconds * sizeMargin)
        let volume = try space(job.output.deletingLastPathComponent())
        let floor =
            volume.isStartup
            ? max(startupFloor, Int64(Double(volume.total) * startupFloorFraction)) : 0
        guard volume.available - estimate >= floor else {
            throw ExportSpaceError.insufficient(
                needed: estimate + floor, available: volume.available)
        }
    }

    nonisolated static func volumeSpace(_ folder: URL) throws -> VolumeSpace {
        let values = try folder.resourceValues(forKeys: [
            .volumeAvailableCapacityForImportantUsageKey, .volumeAvailableCapacityKey,
            .volumeAvailableCapacityForOpportunisticUsageKey, .volumeTotalCapacityKey,
            .volumeIsRootFileSystemKey,
        ])
        guard
            let available = availableBytes(
                important: values.volumeAvailableCapacityForImportantUsage,
                plain: values.volumeAvailableCapacity,
                opportunistic: values.volumeAvailableCapacityForOpportunisticUsage)
        else { throw ExportSpaceError.unknownVolume }
        return VolumeSpace(
            available: available, total: Int64(values.volumeTotalCapacity ?? 0),
            isStartup: values.volumeIsRootFileSystem ?? false)
    }

    /// A volume's free bytes from the system's three readings, each in bytes.
    ///
    /// `volumeAvailableCapacityForImportantUsage` is the one to trust on the startup volume, but
    /// an external APFS volume reports 0 there while `volumeAvailableCapacity` knows the truth
    /// (`/Volumes/m.2-ssd`: 0 against 271 GB free, 2026-11-18), so the first positive reading
    /// wins. 0 only when no reading is positive, which then means the volume is full.
    nonisolated static func availableBytes(
        important: Int64?, plain: Int?, opportunistic: Int64?
    ) -> Int64? {
        if let important, important > 0 { return important }
        if let plain, plain > 0 { return Int64(plain) }
        if let opportunistic, opportunistic > 0 { return opportunistic }
        return [important, plain.map(Int64.init), opportunistic].contains { $0 != nil }
            ? 0 : nil
    }

    /// The real export: `CaptionExport` (no plan: without captions), which never overwrites
    /// `output`. A movie whose frame rate is fractional is written by ffmpeg instead: the caption
    /// renderer's grid is whole-number, so a crop (or a caption-less cut) keeps the source's own
    /// timing and is written on a whole grid (user, 2026-11-21).
    nonisolated static func run(
        _ job: ExportJob, progress: @escaping @Sendable (Int, Int) -> Void
    ) async throws {
        if await CropExport.isFractional(job.movie) {
            guard job.music == nil else { throw CropExportError.musicNeedsWholeRate }
            guard job.plan == nil else {
                throw CropExportError.captionsNeedWholeRate(job.movie.lastPathComponent)
            }
            return try await CropExport.run(job, progress: progress)
        }
        _ = try await CaptionExport.export(
            movie: job.movie, plan: job.plan, ranges: job.ranges, fill: job.fill,
            shadow: job.shadow, speakerFills: job.speakerFills,
            nameplate: job.nameplate, iconless: job.iconless, spanIcons: job.spanIcons,
            standIn: job.standIn, countdown: job.countdown,
            output: job.output, allowBurned: job.allowBurned,
            music: job.music, maxShortEdge: job.maxShortEdge, crop: job.crop,
            progress: progress)
    }
}

enum ExportJoinError: Error, LocalizedError, Equatable {
    case noVideo(String)
    case ffmpeg(String)

    var errorDescription: String? {
        switch self {
        case .noVideo(let name): "\(name) に映像トラックがありません"
        case .ffmpeg(let output): "つなぎ合わせに失敗しました: \(output.suffix(400))"
        }
    }
}

enum ExportSpaceError: Error, LocalizedError, Equatable {
    case unknownLength
    case unknownVolume
    case insufficient(needed: Int64, available: Int64)

    var errorDescription: String? {
        switch self {
        case .unknownLength: "動画の長さか大きさを読めません"
        case .unknownVolume: "保存先の空き容量を読めません"
        case .insufficient(let needed, let available):
            "保存先の空き容量が足りません（必要 \(Self.gib(needed))・空き \(Self.gib(available))）"
        }
    }

    static func gib(_ bytes: Int64) -> String {
        String(format: "%.1f GiB", Double(bytes) / Double(1 << 30))
    }
}
