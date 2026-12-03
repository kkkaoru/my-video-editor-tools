import AVFoundation
import AppKit
import CaptionRender
import Foundation
import Observation
import TranscriptCore

/// A named group (1, 2, 3, ...) representing one clip movie for the open video.
/// One sound effect placed inside a cut section: the library sound, where it starts from the
/// section's first frame, and how loud it plays (user, 2026-11-29).
struct ClipSound: Identifiable, Equatable, Codable, Sendable {
    /// Stable across saves, so two placements of one sound stay apart.
    let id: UUID
    /// The sound's library id (`edits/se-library/<id>.mp3`).
    var track: String
    /// Seconds from the section's first frame; clamped into the section when it is used.
    var offset: Double
    /// 0...2; 1 plays the sound as registered.
    var gain: Double

    init(id: UUID = UUID(), track: String, offset: Double = 0, gain: Double = 1) {
        self.id = id
        self.track = track
        self.offset = max(0, offset)
        self.gain = min(max(gain, 0), 2)
    }
}

/// One sound effect placed on a clipping group's waveform, at a source-movie second. It is not
/// an offset inside a cut interval, so editing a range does not move it (user, 2026-11-30).
struct GroupSound: Identifiable, Equatable, Codable, Sendable {
    let id: UUID
    var track: String
    /// Seconds on the open movie's waveform.
    var at: Double
    var gain: Double

    init(id: UUID = UUID(), track: String, at: Double = 0, gain: Double = 1) {
        self.id = id
        self.track = track
        self.at = max(0, at)
        self.gain = min(max(gain, 0), 2)
    }
}

/// One cut group's own BGM: which library track the bed is, whether it sounds at all, and its
/// level. A nil field follows the video's BGM setting, so a group nobody changed exports exactly
/// as it did before (user, 2026-11-29).
struct GroupBGM: Equatable, Codable, Sendable {
    /// A BGM library track id; nil keeps the video's own bed.
    var track: String? = nil
    /// Plays this group without a bed at all.
    var off: Bool = false
    /// The bed's level 0...1; nil keeps the video's mode (automatic, or its manual volume).
    var volume: Double? = nil

    /// Whether this group says nothing about its bed.
    var isDefault: Bool { track == nil && !off && volume == nil }
}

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
    /// Where this group's clip images sit on the frame (user, 2026-11-22).
    var imageAnchor: ImageAnchor = .center
    /// Seconds the BGM takes to come in or go out at a segment's edge when that segment does not
    /// say otherwise; 0 would be a hard edge, so the default is audible (user, 2026-11-26).
    var bgmFadeSeconds: Double = ExportGroup.defaultBGMFade
    /// This group's own BGM track and level (user, 2026-11-29).
    var bgm: GroupBGM = GroupBGM()
    /// Sound effects on this group's waveform, at source-movie seconds, not inside a cut interval.
    var sounds: [GroupSound] = []
    /// The picture this group was last exported with, kept with the group so the choice is not
    /// lost when it is selected again (user, 2026-11-30). nil is the app's own default.
    var highQuality: Bool? = nil
    var outputs720p: Bool? = nil

    /// The fade a segment gets when neither it nor its group was changed: long enough to hear as
    /// a fade, short enough not to cover the start of the next segment's speech.
    static let defaultBGMFade = 0.35

    init(
        id: UUID = UUID(), name: String, items: [GroupItem] = [],
        transition: GroupTransition = .cut, fadeSeconds: Double = 0.5,
        imageAnchor: ImageAnchor = .center, bgmFadeSeconds: Double = ExportGroup.defaultBGMFade,
        bgm: GroupBGM = GroupBGM(), sounds: [GroupSound] = [],
        highQuality: Bool? = nil, outputs720p: Bool? = nil
    ) {
        self.id = id
        self.name = name
        self.items = items
        self.transition = transition
        self.fadeSeconds = fadeSeconds
        self.imageAnchor = imageAnchor
        self.bgmFadeSeconds = bgmFadeSeconds
        self.bgm = bgm
        self.sounds = sounds
        self.highQuality = highQuality
        self.outputs720p = outputs720p
    }

    /// A group written as its ranges followed by its links.
    init(
        id: UUID = UUID(), name: String, ranges: [ExportRange],
        transition: GroupTransition = .cut, fadeSeconds: Double = 0.5,
        links: [LinkedGroup] = [], imageAnchor: ImageAnchor = .center,
        bgmFadeSeconds: Double = ExportGroup.defaultBGMFade, bgm: GroupBGM = GroupBGM(),
        sounds: [GroupSound] = [], highQuality: Bool? = nil, outputs720p: Bool? = nil
    ) {
        self.init(
            id: id, name: name, items: ranges.map(GroupItem.range) + links.map(GroupItem.link),
            transition: transition, fadeSeconds: fadeSeconds, imageAnchor: imageAnchor,
            bgmFadeSeconds: bgmFadeSeconds, bgm: bgm, sounds: sounds,
            highQuality: highQuality, outputs720p: outputs720p)
    }

    var ranges: [ExportRange] { items.compactMap(\.range) }
    var links: [LinkedGroup] { items.compactMap(\.link) }
    var movies: [InsertedMovie] { items.compactMap(\.inserted) }

    /// This group's bed at `seconds`: the segment's own level, and a ramp only where the
    /// neighbour's gain differs, so a bed playing straight across a join never dips there — the
    /// same rule the mixer schedules, so the viewer plays what the export writes (user, 2026-11-26).
    func bgmFactor(at seconds: Double) -> Double {
        Self.bgmFactor(ranges: ranges, groupFade: bgmFadeSeconds, at: seconds)
    }

    /// Whether the segment under `seconds` plays without the speaker's audio (user, 2026-12-03).
    func speakerMuted(at seconds: Double) -> Bool {
        Self.speakerMuted(ranges: ranges, at: seconds)
    }

    /// `speakerMuted(at:)` for ranges whose group is not to hand (a joined piece).
    static func speakerMuted(ranges: [ExportRange], at seconds: Double) -> Bool {
        ranges.first { seconds >= $0.start && seconds < $0.end }?.speakerMuted ?? false
    }

    /// `bgmFactor(at:)` for ranges whose group is not to hand (a joined piece).
    static func bgmFactor(ranges: [ExportRange], groupFade: Double, at seconds: Double) -> Double {
        guard let index = ranges.firstIndex(where: { seconds >= $0.start && seconds < $0.end })
        else { return 1 }
        let range = ranges[index]
        let segment = range.bgmSegment(groupFade: groupFade)
        let gain = Double(segment.gain)
        guard gain > 0 else { return 0 }
        let length = max(range.end - range.start, 0)
        guard length > 0 else { return gain }
        let position = min(max(seconds - range.start, 0), length)
        // -1 is "no neighbour": the movie's own first and last edges fade like a join does.
        let before =
            index > 0 ? Double(ranges[index - 1].bgmSegment(groupFade: groupFade).gain) : -1
        let after =
            index + 1 < ranges.count
            ? Double(ranges[index + 1].bgmSegment(groupFade: groupFade).gain) : -1
        var factor = gain
        let fadeIn = min(Double(segment.fadeIn), length)
        if before != gain, fadeIn > 0 { factor = min(factor, gain * position / fadeIn) }
        let fadeOut = min(Double(segment.fadeOut), length)
        if after != gain, fadeOut > 0 { factor = min(factor, gain * (length - position) / fadeOut) }
        return max(0, factor)
    }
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
    /// How this linked group meets what comes before it; nil follows the group it sits in
    /// (user, 2026-11-23: a link's own animation, not only the open movie's ranges).
    var transition: GroupTransition?
    /// This link's fade length; nil follows the group's.
    var fadeSeconds: Double?

    init(
        id: UUID = UUID(), movie: URL, group: String,
        transition: GroupTransition? = nil, fadeSeconds: Double? = nil
    ) {
        self.id = id
        self.movie = movie
        self.group = group
        self.transition = transition
        self.fadeSeconds = fadeSeconds
    }

    static func movie(_ movie: URL, group: String) -> LinkedGroup {
        LinkedGroup(movie: movie, group: group)
    }

    /// The same other group with the same animation, however it was made: its file, its group
    /// name and its own transition.
    static func == (left: LinkedGroup, right: LinkedGroup) -> Bool {
        left.movie == right.movie && left.group == right.group
            && left.transition == right.transition && left.fadeSeconds == right.fadeSeconds
    }

    /// The transition this link meets the piece before it with, when it has no say of its own.
    func transition(group: GroupTransition) -> GroupTransition { transition ?? group }

    /// The fade length for that transition.
    func fadeSeconds(group: Double) -> Double { fadeSeconds ?? group }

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

/// How a clip range's image comes in or goes out (user, 2026-11-23). `none` draws it as it is;
/// the others animate it over `animationSeconds`.
enum ClipImageAnimation: String, CaseIterable, Codable, Identifiable, Sendable {
    case none, fade, slide, scale

    var id: String { rawValue }

    var label: String {
        switch self {
        case .none: "なし"
        case .fade: "フェード"
        case .slide: "スライド"
        case .scale: "ズーム"
        }
    }

    /// How long an entry or exit animation takes, in seconds.
    static let animationSeconds = 0.3
}

/// The shape a clip image's animation takes: the shared curves, so the player, the sheet and the
/// renderer all read the same numbers (user, 2026-11-29).
typealias ClipImageEasing = CaptionStandInEasing

extension CaptionStandInEasing {
    var label: String {
        switch self {
        case .linear: "直線"
        case .sineIn: "sine in"
        case .sineOut: "sine out"
        case .sineInOut: "sine in-out"
        case .quadIn: "quad in"
        case .quadOut: "quad out"
        case .quadInOut: "quad in-out"
        case .cubicIn: "cubic in"
        case .cubicOut: "cubic out"
        case .cubicInOut: "cubic in-out"
        case .quartIn: "quart in"
        case .quartOut: "quart out"
        case .quartInOut: "quart in-out"
        case .quintIn: "quint in"
        case .quintOut: "quint out"
        case .quintInOut: "quint in-out"
        case .expoIn: "expo in"
        case .expoOut: "expo out"
        case .expoInOut: "expo in-out"
        }
    }
}

/// Which end of a segment a BGM fade belongs to (user, 2026-11-26).
enum BGMFadeEdge {
    case start
    case end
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
    /// The image registered for this interval alone: a file name in the movie's clip-image
    /// folder (user, 2026-11-22). Nil draws none.
    var imagePath: String?
    /// This interval's fine settings for that image: nil keeps it full size and where the
    /// group's anchor puts it.
    var imageScale: Double?
    var imageOffsetX: Double?
    var imageOffsetY: Double?
    /// When that image shows inside this interval, in seconds from the interval's first frame;
    /// nil starts at that frame (user, 2026-11-23).
    var imageStart: Double?
    /// When it goes away; nil keeps it to the interval's end.
    var imageEnd: Double?
    /// How it comes in; nil draws it as it is, from the first frame.
    var imageEntryAnimation: ClipImageAnimation?
    /// How it goes away; nil takes it away as it is, on the window's last frame.
    var imageExitAnimation: ClipImageAnimation?
    /// How long the entry takes; nil uses `ClipImageAnimation.animationSeconds` (user, 2026-11-29).
    var imageEntrySeconds: Double?
    /// How long the exit takes; nil uses the same default.
    var imageExitSeconds: Double?
    /// The shape each ramp takes; nil is the straight ramp every clip drew before
    /// (user, 2026-11-29).
    var imageEntryEasing: ClipImageEasing?
    var imageExitEasing: ClipImageEasing?
    /// Whether this segment plays without the BGM (user, 2026-11-26).
    var bgmMuted: Bool
    /// The bed's level while it sounds, 0...1; nil is full level.
    var bgmLevel: Double?
    /// Seconds the BGM takes to come in at this segment's start; nil follows the group's, and 0
    /// is a hard edge.
    var bgmFadeIn: Double?
    /// Seconds the BGM takes to go out at this segment's end; nil follows the group's, and 0 is a
    /// hard edge.
    var bgmFadeOut: Double?
    /// Whether this segment plays without the speaker's own audio: the movie's sound, voices
    /// and room alike (user, 2026-12-03). The bed and the placed effects still play, in the
    /// viewer and in the written movie.
    var speakerMuted: Bool
    /// Sound effects placed inside this section, each at its own offset from its first frame
    /// (user, 2026-11-29).
    var sounds: [ClipSound] = []

    init(
        start: Double, end: Double,
        showsMarshmallow: Bool = false, showsCaptionsInMarshmallow: Bool = false,
        marshmallowDurationSeconds: Double? = nil,
        transition: GroupTransition? = nil, fadeSeconds: Double? = nil,
        imagePath: String? = nil, imageScale: Double? = nil,
        imageOffsetX: Double? = nil, imageOffsetY: Double? = nil,
        imageStart: Double? = nil, imageEnd: Double? = nil,
        imageEntryAnimation: ClipImageAnimation? = nil,
        imageExitAnimation: ClipImageAnimation? = nil,
        imageEntrySeconds: Double? = nil, imageExitSeconds: Double? = nil,
        imageEntryEasing: ClipImageEasing? = nil, imageExitEasing: ClipImageEasing? = nil,
        bgmMuted: Bool = false, bgmLevel: Double? = nil, bgmFadeIn: Double? = nil,
        bgmFadeOut: Double? = nil, speakerMuted: Bool = false, sounds: [ClipSound] = []
    ) {
        id = UUID()
        self.start = start
        self.end = end
        self.showsMarshmallow = showsMarshmallow
        self.showsCaptionsInMarshmallow = showsCaptionsInMarshmallow
        self.marshmallowDurationSeconds = marshmallowDurationSeconds
        self.transition = transition
        self.fadeSeconds = fadeSeconds
        self.imagePath = imagePath
        self.imageScale = imageScale
        self.imageOffsetX = imageOffsetX
        self.imageOffsetY = imageOffsetY
        self.imageStart = imageStart
        self.imageEnd = imageEnd
        self.imageEntryAnimation = imageEntryAnimation
        self.imageExitAnimation = imageExitAnimation
        self.imageEntrySeconds = imageEntrySeconds
        self.imageExitSeconds = imageExitSeconds
        self.imageEntryEasing = imageEntryEasing
        self.imageExitEasing = imageExitEasing
        self.bgmMuted = bgmMuted
        self.bgmLevel = bgmLevel
        self.bgmFadeIn = bgmFadeIn
        self.bgmFadeOut = bgmFadeOut
        self.speakerMuted = speakerMuted
        self.sounds = sounds
    }

    /// How long this range's image takes to come in and to go out, and the shape each ramp takes
    /// (user, 2026-11-29). A clip with neither recorded draws as it always did.
    var entrySeconds: Double { max(0, imageEntrySeconds ?? ClipImageAnimation.animationSeconds) }
    var exitSeconds: Double { max(0, imageExitSeconds ?? ClipImageAnimation.animationSeconds) }
    var entryEasing: ClipImageEasing { imageEntryEasing ?? .linear }
    var exitEasing: ClipImageEasing { imageExitEasing ?? .linear }

    /// This segment's bed: whether it sounds, how loud, and the fades its own settings or its
    /// group's give it. Zero is kept as zero, so "no fade" is a hard edge rather than a hidden
    /// smoothing.
    func bgmSegment(groupFade: Double) -> CaptionExportMusicSegment {
        CaptionExportMusicSegment(
            muted: bgmMuted,
            level: bgmLevel ?? 1,
            fadeIn: max(0, bgmFadeIn ?? groupFade),
            fadeOut: max(0, bgmFadeOut ?? groupFade))
    }

    /// Whether `next` carries this range's image straight on: the same file in the same place,
    /// this window reaching this range's last frame and the next window starting at its own
    /// first frame. Neither side animates it then (user, 2026-11-23).
    func carriesImage(
        into next: ExportRange?, sameImage: (String, String) -> Bool = { $0 == $1 }
    ) -> Bool {
        guard let next, let path = imagePath, let other = next.imagePath,
            sameImage(path, other),
            imageScale == next.imageScale, imageOffsetX == next.imageOffsetX,
            imageOffsetY == next.imageOffsetY
        else { return false }
        return imageWindow.end >= end - 0.0005 && next.imageWindow.start <= next.start + 0.0005
    }

    /// The image's own window inside this interval, clamped to it: from the interval's first
    /// frame unless the range says otherwise.
    var imageWindow: (start: Double, end: Double) {
        let length = max(0, end - start)
        let from = start + min(max(imageStart ?? 0, 0), length)
        let to = start + min(max(imageEnd ?? length, 0), length)
        return (from, max(from, to))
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
    /// The movie's registered subtitle preset, drawn instead of its plan's own style.
    var style: MotionCaptionStyle? = nil
    let nameplate: MotionCaptionBitmap?
    /// Drawn instead of `nameplate` on the plan's `iconsHidden` frames.
    var iconless: MotionCaptionBitmap? = nil
    /// Speaker icons drawn only on their own frames (the plan's `iconSpans`).
    var spanIcons: [CaptionSpanIcon] = []
    /// Stand-in image shown when no caption is on screen.
    var standIn: CaptionExportStandIn? = nil
    /// Each clip range's registered image, drawn on that range's frames (user, 2026-11-22).
    var standIns: [CaptionExportStandIn] = []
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
    /// What a clip exported with BGM records: the track, the loop its bed wraps in, and the gain
    /// it was mixed at, so the level is checked against what was configured (user, 2026-11-28).
    struct BGMMark: Codable, Equatable {
        let file: String
        let loop: CaptionExportMusicFit?
        let gain: Float
    }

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
        /// Version 4: this interval's own registered image and its fine settings.
        var image: String? = nil
        var imageScale: Double? = nil
        var imageOffsetX: Double? = nil
        var imageOffsetY: Double? = nil
        /// Version 5: when this interval's image shows and how it comes in.
        var imageStart: Double? = nil
        var imageEnd: Double? = nil
        var imageAnimation: String? = nil
        /// Version 6: how it goes out.
        var imageExitAnimation: String? = nil
        /// Version 9: how long each ramp takes and the curve it follows (user, 2026-11-29).
        var imageEntrySeconds: Double? = nil
        var imageExitSeconds: Double? = nil
        var imageEntryEasing: String? = nil
        var imageExitEasing: String? = nil
        /// Version 3: this range's own transition, and a movie dropped between ranges.
        var transition: String? = nil
        var fadeSeconds: Double? = nil
        var insertedMovie: String? = nil
        var insertedDuration: Double? = nil
        /// Version 7: this link's own transition and fade length (user, 2026-11-23).
        var linkTransition: String? = nil
        var linkFadeSeconds: Double? = nil
        /// Version 8: this segment's BGM, and its own fades at the segment's edges
        /// (user, 2026-11-26).
        var bgmMuted: Bool? = nil
        var bgmLevel: Double? = nil
        var bgmFadeIn: Double? = nil
        var bgmFadeOut: Double? = nil
        /// Version 10: the sound effects placed inside this section (user, 2026-11-29).
        var sounds: [SavedSound]? = nil
        /// Version 12: this segment plays without the speaker's audio (user, 2026-12-03).
        var speakerMuted: Bool? = nil
    }

    /// One sound effect as the sidecar keeps it: the library id, where it starts in its section
    /// and its level.
    struct SavedSound: Codable, Equatable {
        var id: UUID? = nil
        let track: String
        let offset: Double
        let gain: Double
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
        /// Version 4: where this group's clip images sit.
        var imageAnchor: String? = nil
        /// Version 8: the fade a segment gets at its edges unless it sets its own.
        var bgmFadeSeconds: Double? = nil
        /// Version 10: this group's own BGM track, whether it sounds, and its level.
        var bgmTrack: String? = nil
        var bgmOff: Bool? = nil
        var bgmVolume: Double? = nil
        /// Version 11: this group's sound effects, at source-movie seconds (`offset` is that second).
        var sounds: [SavedSound]? = nil
        /// Ranges and links in the order they play; nil in a file written before links moved
        /// between ranges (version 1: ranges, then the one link).
        var items: [SavedItem]? = nil
        /// The picture this group was last exported with (user, 2026-11-30).
        var highQuality: Bool? = nil
        var outputs720p: Bool? = nil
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
                        ? group.marshmallowDurations![index] : nil,
                    // The mark lives on the saved range as well as on its item: a group written
                    // before items carried it would otherwise lose the mute (user, 2026-12-03).
                    speakerMuted: item.speakerMuted)
            }
            let linked = Self.linked(movie: group.linkedMovie, group: group.linkedGroup)
            let adopted = Self.adoptedSounds(
                group, items: Self.items(group, ranges: ranges, linked: linked))
            return ExportGroup(
                name: group.name,
                items: adopted.items,
                transition: group.transition.flatMap(GroupTransition.init(rawValue:)) ?? .cut,
                fadeSeconds: group.fadeSeconds ?? 0.5,
                imageAnchor: group.imageAnchor.flatMap(ImageAnchor.init(rawValue:)) ?? .center,
                bgmFadeSeconds: group.bgmFadeSeconds ?? ExportGroup.defaultBGMFade,
                bgm: GroupBGM(
                    track: group.bgmTrack, off: group.bgmOff ?? false,
                    volume: group.bgmVolume),
                sounds: adopted.sounds,
                highQuality: group.highQuality, outputs720p: group.outputs720p)
        }
    }

    /// Sounds written for a group: its own waveform placements, or, when it has none, the
    /// interval placements lifted to source-movie seconds so an older in-memory group is not lost.
    private static func persistedSounds(_ group: ExportGroup) -> [GroupSound] {
        if !group.sounds.isEmpty { return group.sounds }
        return group.ranges.flatMap { range in
            range.sounds.map {
                GroupSound(id: $0.id, track: $0.track, at: range.start + $0.offset, gain: $0.gain)
            }
        }
    }

    /// Group-level sounds win. A file that only stored sounds inside a cut interval is lifted
    /// onto the group at `start + offset`, and those interval copies are dropped so they are not
    /// played twice (user, 2026-11-30).
    private static func adoptedSounds(_ group: SavedGroup, items: [GroupItem])
        -> (sounds: [GroupSound], items: [GroupItem])
    {
        if let saved = group.sounds, !saved.isEmpty {
            return (
                saved.map {
                    GroupSound(id: $0.id ?? UUID(), track: $0.track, at: $0.offset, gain: $0.gain)
                },
                items.map(strippingSounds)
            )
        }
        var sounds: [GroupSound] = []
        let stripped = items.map { item -> GroupItem in
            guard var range = item.range else { return item }
            for sound in range.sounds {
                sounds.append(
                    GroupSound(
                        id: sound.id, track: sound.track, at: range.start + sound.offset,
                        gain: sound.gain))
            }
            range.sounds = []
            return .range(range)
        }
        return (sounds, stripped)
    }

    private static func strippingSounds(_ item: GroupItem) -> GroupItem {
        guard var range = item.range else { return item }
        range.sounds = []
        return .range(range)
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
            if let link = Self.linked(
                movie: item.linkedMovie, group: item.linkedGroup,
                transition: item.linkTransition.flatMap(GroupTransition.init(rawValue:)),
                fadeSeconds: item.linkFadeSeconds)
            {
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
                range.imagePath = item.image
                range.imageScale = item.imageScale
                range.imageOffsetX = item.imageOffsetX
                range.imageOffsetY = item.imageOffsetY
                range.imageStart = item.imageStart
                range.imageEnd = item.imageEnd
                range.imageEntryAnimation = item.imageAnimation.flatMap(
                    ClipImageAnimation.init(rawValue:))
                range.imageExitAnimation = item.imageExitAnimation.flatMap(
                    ClipImageAnimation.init(rawValue:))
                range.imageEntrySeconds = item.imageEntrySeconds
                range.imageExitSeconds = item.imageExitSeconds
                range.imageEntryEasing = item.imageEntryEasing.flatMap(
                    ClipImageEasing.init(rawValue:))
                range.imageExitEasing = item.imageExitEasing.flatMap(
                    ClipImageEasing.init(rawValue:))
                range.bgmMuted = item.bgmMuted ?? false
                range.bgmLevel = item.bgmLevel
                range.bgmFadeIn = item.bgmFadeIn
                range.bgmFadeOut = item.bgmFadeOut
                range.speakerMuted = item.speakerMuted ?? false
                range.sounds = (item.sounds ?? []).map {
                    ClipSound(
                        id: $0.id ?? UUID(), track: $0.track, offset: $0.offset, gain: $0.gain)
                }
                items.append(.range(range))
            }
        }
        items += order.map(GroupItem.range)
        return items
    }

    /// The linked group a saved file names, when it names both halves.
    static func linked(
        movie: String?, group: String?, transition: GroupTransition? = nil,
        fadeSeconds: Double? = nil
    ) -> LinkedGroup? {
        guard let movie, let group, !movie.isEmpty, !group.isEmpty else { return nil }
        return LinkedGroup(
            movie: URL(fileURLWithPath: movie), group: group, transition: transition,
            fadeSeconds: fadeSeconds)
    }

    static func saveGroups(_ groups: [ExportGroup], for movie: URL) {
        let payload = SavedGroups(
            version: 12,
            groups: groups.map { group in
                let hasMarshmallow = group.ranges.contains(where: \.showsMarshmallow)
                let hasDuration = group.ranges.contains { $0.marshmallowDurationSeconds != nil }
                return SavedGroup(
                    name: group.name,
                    ranges: group.ranges.map {
                        CaptionExportRange(
                            start: $0.start, end: $0.end,
                            speakerMuted: $0.speakerMuted)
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
                    imageAnchor: group.imageAnchor == .center ? nil : group.imageAnchor.rawValue,
                    bgmFadeSeconds: group.bgmFadeSeconds == ExportGroup.defaultBGMFade
                        ? nil : group.bgmFadeSeconds,
                    bgmTrack: group.bgm.track,
                    bgmOff: group.bgm.off ? true : nil,
                    bgmVolume: group.bgm.volume,
                    sounds: {
                        let sounds = Self.persistedSounds(group)
                        return sounds.isEmpty
                            ? nil
                            : sounds.map {
                                SavedSound(id: $0.id, track: $0.track, offset: $0.at, gain: $0.gain)
                            }
                    }(),
                    items: group.items.map { item in
                        if let link = item.link {
                            return SavedItem(
                                linkedMovie: link.movie.path(percentEncoded: false),
                                linkedGroup: link.group,
                                linkTransition: link.transition?.rawValue,
                                linkFadeSeconds: link.fadeSeconds)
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
                            image: range.imagePath,
                            imageScale: range.imageScale,
                            imageOffsetX: range.imageOffsetX,
                            imageOffsetY: range.imageOffsetY,
                            imageStart: range.imageStart,
                            imageEnd: range.imageEnd,
                            imageAnimation: range.imageEntryAnimation?.rawValue,
                            imageExitAnimation: range.imageExitAnimation?.rawValue,
                            imageEntrySeconds: range.imageEntrySeconds,
                            imageExitSeconds: range.imageExitSeconds,
                            imageEntryEasing: range.imageEntryEasing?.rawValue,
                            imageExitEasing: range.imageExitEasing?.rawValue,
                            transition: range.transition?.rawValue,
                            fadeSeconds: range.fadeSeconds,
                            bgmMuted: range.bgmMuted ? true : nil,
                            bgmLevel: range.bgmLevel,
                            bgmFadeIn: range.bgmFadeIn,
                            bgmFadeOut: range.bgmFadeOut,
                            sounds: nil,
                            speakerMuted: range.speakerMuted ? true : nil)
                    },
                    highQuality: group.highQuality,
                    outputs720p: group.outputs720p)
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
        return saved.ranges.map {
            ExportRange(start: $0.start, end: $0.end, speakerMuted: $0.speakerMuted)
        }
    }

    /// The cues the ranges show, on the clip's clock; a cue across a range's edge is cut there. A
    /// cue with less than half inside is left out: only its display's end falls there, not its
    /// speech (user, 2026-11-08).
    /// shortcut: cues hold no word times, so half stands in for "speech inside"; a range well
    /// inside one long cue loses it. Read the plan's onsets if clip transcripts come to matter.
    static func clipped(_ cues: [TranscriptCue], ranges: [CaptionExportRange])
        -> [(start: Double, end: Double, text: String)]
    {
        var blocks: [(start: Double, end: Double, text: String)] = []
        var offset = 0.0
        for range in ranges {
            for cue in cues {
                let start = max(cue.startSeconds, range.start) - range.start + offset
                let end = min(cue.endSeconds, range.end) - range.start + offset
                guard end - start >= (cue.endSeconds - cue.startSeconds) / 2, end > start
                else { continue }
                blocks.append((start, end, cue.text))
            }
            offset += range.end - range.start
        }
        return blocks
    }

    /// `cues` as the SRT text of `ranges`.
    static func transcript(_ cues: [TranscriptCue], ranges: [CaptionExportRange]) -> String {
        clipped(cues, ranges: ranges).enumerated().map { index, block in
            "\(index + 1)\n\(stamp(block.start)) --> \(stamp(block.end))\n\(block.text)\n"
        }.joined(separator: "\n")
    }

    /// The ways `srt` is not the captions `drawn` (from `clipped`): a drawn block whose cues say
    /// something else or nothing, and a cue no drawn block covers. Empty when it matches. Line
    /// breaks are display wrapping, so they do not count as a difference (user, 2026-11-24).
    static func srtMismatches(
        _ srt: String, drawn: [(start: Double, end: Double, text: String)]
    ) -> [String] {
        let unbroken = { (text: String) in text.filter { $0 != "\n" } }
        guard let cues = try? TranscriptSRT.cues(from: srt) else {
            return ["the SRT is unreadable"]
        }
        var mismatches: [String] = []
        var covered: Set<Int> = []
        for block in drawn {
            let inside = cues.filter { cue in
                let middle = (cue.startSeconds + cue.endSeconds) / 2
                return middle >= block.start - 0.001 && middle <= block.end + 0.001
            }
            covered.formUnion(inside.map(\.id))
            let said = unbroken(inside.map(\.text).joined())
            if said != unbroken(block.text) {
                mismatches.append(
                    "\(stamp(block.start)) draws \"\(unbroken(block.text))\" but the SRT says \"\(said)\""
                )
            }
        }
        for cue in cues where !covered.contains(cue.id) {
            mismatches.append(
                "\(stamp(cue.startSeconds)) the SRT says \"\(unbroken(cue.text))\" where nothing is drawn"
            )
        }
        return mismatches
    }

    /// The movie's own cues with only the corrections merged in: a plan title whose text is not
    /// the text of the cues it covers replaces them with the caption the viewer draws, every other
    /// cue keeps the source SRT's own text and timing, a cue no title draws is dropped and a title
    /// with no cue under it writes its own, so the SRT says exactly what the movie shows (user,
    /// 2026-11-24). Falls back to the
    /// plan's titles when the movie has no transcript of its own.
    static func cues(from plan: CaptionPlan?, merging source: [TranscriptCue]) -> [TranscriptCue] {
        guard let plan, plan.rate > 0, !plan.titles.isEmpty else { return source }
        guard !source.isEmpty else { return cues(from: plan) ?? [] }
        let rate = Double(plan.rate)
        let unbroken = { (text: String) in text.filter { $0 != "\n" } }
        let ordered = source.sorted { $0.startSeconds < $1.startSeconds }
        var merged: [TranscriptCue] = []
        var next = 0
        for title in plan.titles.sorted(by: { $0.startFrame < $1.startFrame })
        where title.endFrame > title.startFrame {
            let start = Double(title.startFrame) / rate
            let end = Double(title.endFrame) / rate
            var covered: [TranscriptCue] = []
            while next < ordered.count {
                let cue = ordered[next]
                let middle = (cue.startSeconds + cue.endSeconds) / 2
                guard middle < end else { break }
                next += 1
                // A cue in a gap between titles, or past the last one, is drawn by nothing.
                if middle >= start { covered.append(cue) }
            }
            if covered.isEmpty
                || unbroken(covered.map(\.text).joined()) != unbroken(title.text)
            {
                merged.append(
                    TranscriptCue(
                        id: merged.count, startSeconds: start, endSeconds: end, startLabel: "",
                        endLabel: "", text: title.text))
            } else {
                merged.append(contentsOf: covered)
            }
        }
        return merged
    }

    /// The captions the viewer draws — the plan with its `CaptionEdits` already applied — as
    /// cues. Nil when the movie has no plan.
    static func cues(from plan: CaptionPlan?) -> [TranscriptCue]? {
        guard let plan, plan.rate > 0, !plan.titles.isEmpty else { return nil }
        let rate = Double(plan.rate)
        return plan.titles.enumerated().compactMap { index, title in
            guard title.endFrame > title.startFrame else { return nil }
            return TranscriptCue(
                id: index, startSeconds: Double(title.startFrame) / rate,
                endSeconds: Double(title.endFrame) / rate, startLabel: "", endLabel: "",
                text: title.text)
        }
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
        let mark = try JSONEncoder().encode(
            BGMMark(
                file: music.file.lastPathComponent, loop: music.fit, gain: music.gain))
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
    /// Which of the group's audio tabs the panel shows: its bed, or its sound effects. On the
    /// model so the running window's check can flip it and see the panel change
    /// (user, 2026-11-30).
    var groupAudioTab: GroupAudioTab = .bgm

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
    /// Mixes the video's BGM into the export so that the export loops with it (default on).
    var includesBGM = true
    /// Repeats that BGM under the whole export (default on); off plays the track once.
    var loopsBGM = true
    /// Burns the captions as the viewer shows them (default on).
    var includesCaptions = true
    /// Upscales the written movie with `replay.export_upscale` (default on).
    var highQuality = true
    /// The edge the high-quality pass left before the 720p switch's picture was made from it, or nil when
    /// no high-quality pass ran. The 720p output is written after this pass, so the check can prove the
    /// order instead of reading the settings (user, 2026-11-30).
    private(set) var qualityEdge: Int?
    /// Whether that pass raised the picture itself, rather than finding it already at the edge.
    private(set) var highQualityApplied = false
    /// Where the high-quality pass's parts are made (user, 2026-11-22).
    var qualityTarget: QualityTarget = .auto
    /// Scales the exported video so its short edge is at most 720 px (default on).
    var outputs720p = true
    /// Whether the write is capped at 720p. The high-quality pass asks for a bigger picture, so it wins over
    /// the 720p switch: an export with the high-quality pass on is never written at 720p and then reported
    /// as "already 720p, no high-quality pass needed" (user, 2026-12-02).
    var capsAt720p: Bool { outputs720p && !highQuality }
    /// Clip groups (1, 2, 3, ...) managed for the open movie; the active group's ranges are
    /// mirrored in `ranges`.
    var groups: [ExportGroup] = [ExportGroup(name: "1")]
    var selectedGroupIndex: Int = 0
    /// The waveform can be expanded this far; finer than that is not useful on the measured bins.
    static let maximumWaveformZoom = 1_024.0
    /// Timeline zoom factor (1 = whole movie; > 1 zooms in around the playhead or visible window).
    /// Clipping opens at 512x so a cut is placed on the sample-level detail, not the whole movie
    /// (user, 2026-11-29).
    var waveformZoom: Double = ExportModel.defaultWaveformZoom
    /// Where the clipping waveform opens unless the user zooms out.
    static let defaultWaveformZoom = 512.0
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
        loopsBGM = true
        includesCaptions = true
        pendingStart = nil
        allowsBurned = false
        waveformZoom = Self.defaultWaveformZoom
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
        // The group keeps the picture it was last exported with (user, 2026-11-30).
        highQuality = groups[index].highQuality ?? highQuality
        outputs720p = groups[index].outputs720p ?? outputs720p
        pendingStart = nil
    }

    /// Adds a new numbered clip group (1, 2, 3, ...) and switches to it.
    func addGroup() {
        undoable("グループを追加") {
            let next = groups.count + 1
            groups.append(ExportGroup(name: "\(next)"))
            selectedGroupIndex = groups.count - 1
            pendingStart = nil
            saveGroups()
        }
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

    /// Whether this segment plays with the BGM (user, 2026-11-26). Saved with the group, so it
    /// is heard again the next time the group is opened or exported.
    func setBGM(muted: Bool, for range: ExportRange) {
        guard let index = items.firstIndex(where: { $0.range?.id == range.id }),
            var chosen = items[index].range
        else { return }
        chosen.bgmMuted = muted
        items[index] = .range(chosen)
        saveGroups()
    }

    /// Whether this segment plays with the speaker's own audio (user, 2026-12-03). Saved with
    /// the group, so the section is heard the same way the next time it plays.
    func setSpeakerMuted(_ muted: Bool, for range: ExportRange) {
        guard let index = items.firstIndex(where: { $0.range?.id == range.id }),
            var chosen = items[index].range
        else { return }
        chosen.speakerMuted = muted
        items[index] = .range(chosen)
        saveGroups()
    }

    /// This segment's own BGM level, 0...1, under the speech; nil is full level.
    func setBGMLevel(_ level: Double?, for range: ExportRange) {
        guard let index = items.firstIndex(where: { $0.range?.id == range.id }),
            var chosen = items[index].range
        else { return }
        chosen.bgmLevel = level.map { min(max($0, 0), 1) }
        items[index] = .range(chosen)
        saveGroups()
    }

    /// This segment's own BGM fades at its start and end, in seconds; 0 is a hard edge and nil
    /// follows the group's default.
    func setBGMFade(_ seconds: Double?, edge: BGMFadeEdge, for range: ExportRange) {
        guard let index = items.firstIndex(where: { $0.range?.id == range.id }),
            var chosen = items[index].range
        else { return }
        let clamped = seconds.map { min(max($0, 0), 3) }
        switch edge {
        case .start: chosen.bgmFadeIn = clamped
        case .end: chosen.bgmFadeOut = clamped
        }
        items[index] = .range(chosen)
        saveGroups()
    }

    /// The fade the current group's segments get when they set none.
    /// The fade the current group's segments get when they set none.
    var bgmDefaultFade: Double {
        groups.indices.contains(selectedGroupIndex)
            ? groups[selectedGroupIndex].bgmFadeSeconds : ExportGroup.defaultBGMFade
    }

    func setBGMDefaultFade(_ seconds: Double) {
        guard groups.indices.contains(selectedGroupIndex) else { return }
        groups[selectedGroupIndex].bgmFadeSeconds = min(max(seconds, 0), 3)
        saveGroups()
    }

    /// The selected group's own bed as the panel shows it.
    var groupBGM: GroupBGM {
        groups.indices.contains(selectedGroupIndex) ? groups[selectedGroupIndex].bgm : GroupBGM()
    }

    /// One of the group's sections, so a sheet reads the settings it is editing live.
    func range(_ id: UUID) -> ExportRange? {
        items.compactMap(\.range).first { $0.id == id }
    }

    /// This group's own BGM track, or nil to keep the video's bed (user, 2026-11-29).
    func setGroupBGM(track: String?) {
        guard groups.indices.contains(selectedGroupIndex) else { return }
        groups[selectedGroupIndex].bgm.track = track
        saveGroups()
    }

    /// This group's own bed level, 0...1.
    func setGroupBGMVolume(_ level: Double) {
        guard groups.indices.contains(selectedGroupIndex) else { return }
        groups[selectedGroupIndex].bgm.volume = min(max(level, 0), 1)
        saveGroups()
    }

    /// This group plays without a bed at all.
    func setGroupBGMOff(_ off: Bool) {
        guard groups.indices.contains(selectedGroupIndex) else { return }
        groups[selectedGroupIndex].bgm.off = off
        saveGroups()
    }

    /// Changes one of this group's sections, then saves the group exactly as the panel does.
    private func updating(_ range: ExportRange, _ change: (inout ExportRange) -> Void) {
        guard let index = items.firstIndex(where: { $0.range?.id == range.id }),
            var chosen = items[index].range
        else { return }
        change(&chosen)
        items[index] = .range(chosen)
        saveGroups()
    }

    /// The selected group's waveform placements.
    var groupSounds: [GroupSound] {
        groups.indices.contains(selectedGroupIndex) ? groups[selectedGroupIndex].sounds : []
    }

    /// The library sound a waveform click places again, so several land at arbitrary times.
    var armedSound: String?
    /// The waveform second the sheet will use for the next placement.
    var seInsertAt: Double = 0

    /// Places `track` on the selected group at a source-movie second. It is not clamped into a
    /// cut interval (user, 2026-11-30).
    func addGroupSound(_ track: String, at seconds: Double, gain: Double = 1) {
        guard groups.indices.contains(selectedGroupIndex) else { return }
        armedSound = track
        seInsertAt = max(0, seconds)
        groups[selectedGroupIndex].sounds.append(
            GroupSound(track: track, at: seInsertAt, gain: gain))
        saveGroups()
    }

    /// A waveform click: remember the second, and place the armed sound there when there is one.
    func placeArmedSound(at seconds: Double) {
        seInsertAt = max(0, seconds)
        guard let armedSound else { return }
        addGroupSound(armedSound, at: seInsertAt)
    }

    func setGroupSoundAt(_ seconds: Double, sound: UUID) {
        guard groups.indices.contains(selectedGroupIndex),
            let index = groups[selectedGroupIndex].sounds.firstIndex(where: { $0.id == sound })
        else { return }
        groups[selectedGroupIndex].sounds[index].at = max(0, seconds)
        saveGroups()
    }

    func setGroupSoundGain(_ gain: Double, sound: UUID) {
        guard groups.indices.contains(selectedGroupIndex),
            let index = groups[selectedGroupIndex].sounds.firstIndex(where: { $0.id == sound })
        else { return }
        groups[selectedGroupIndex].sounds[index].gain = min(max(gain, 0), 2)
        saveGroups()
    }

    func removeGroupSound(_ sound: UUID) {
        guard groups.indices.contains(selectedGroupIndex) else { return }
        groups[selectedGroupIndex].sounds.removeAll { $0.id == sound }
        saveGroups()
    }

    /// Places a library sound on the selected group at `range.start + seconds`, so a section
    /// button still lands on the waveform instead of storing an interval offset.
    func addSound(_ track: String, to range: ExportRange, at seconds: Double = 0) {
        addGroupSound(track, at: range.start + max(0, seconds))
    }

    func setSoundOffset(_ seconds: Double, sound: UUID, in range: ExportRange) {
        setGroupSoundAt(range.start + max(0, seconds), sound: sound)
    }

    func setSoundGain(_ gain: Double, sound: UUID, in range: ExportRange) {
        setGroupSoundGain(gain, sound: sound)
    }

    func removeSound(_ sound: UUID, from range: ExportRange) {
        removeGroupSound(sound)
    }

    /// The group's own segments as the bed mixer takes them, in the order the group plays them.
    static func bgmSegments(_ group: ExportGroup) -> [CaptionExportMusicSegment] {
        bgmSegments(
            group.ranges, groupFade: group.bgmFadeSeconds, playsBefore: false, playsAfter: false)
    }

    /// The bed's segments for `ranges`. The group's fade belongs where the bed starts, where it
    /// ends, and where a segment silences it — not at a plain cut between two segments that both
    /// play it: fading at every cut cut the bed off at every other segment (user, 2026-12-02).
    /// `playsBefore`/`playsAfter` say whether the bed carries on from the piece before these
    /// ranges and into the one after them, so a join between two pieces keeps it continuous.
    nonisolated static func bgmSegments(
        _ ranges: [ExportRange], groupFade: Double, playsBefore: Bool, playsAfter: Bool
    ) -> [CaptionExportMusicSegment] {
        ranges.enumerated().map { index, range in
            let comesIn = index == 0 ? !playsBefore : ranges[index - 1].bgmMuted
            let goesOut =
                index == ranges.count - 1 ? !playsAfter : ranges[index + 1].bgmMuted
            return CaptionExportMusicSegment(
                muted: range.bgmMuted,
                level: range.bgmLevel ?? 1,
                fadeIn: max(0, range.bgmFadeIn ?? (comesIn ? groupFade : 0)),
                fadeOut: max(0, range.bgmFadeOut ?? (goesOut ? groupFade : 0)))
        }
    }

    /// `music` with the group's bed settings attached, so the write silences exactly the segments
    /// the group marks off (user, 2026-11-26). No group leaves the bed at one gain.
    static func withBGM(_ music: CaptionExportMusic?, _ group: ExportGroup?)
        -> CaptionExportMusic?
    {
        guard let group else { return music }
        return music?.segmenting(bgmSegments(group))
    }

    /// The gain a group's own track plays at until its volume is set.
    nonisolated static let groupBGMDefaultGain = 0.3

    /// The bed one piece is written with: the piece's own group BGM (track and level), else the
    /// video's bed, with that piece's ranges' own segment settings on top. A link carries the
    /// linked group's bed, so Video B's BGM never reaches it (user, 2026-11-29).
    /// The level is the one playback uses — the movie's automatic offset and ducking, or its manual
    /// volume — so the written mix is what the viewer plays (user, 2026-12-03).
    nonisolated static func pieceBed(
        _ piece: ExportJoin.Piece, video: CaptionExportMusic?, joinSeconds: Double,
        playsBefore: Bool = false, playsAfter: Bool = false,
        root: URL? = BGMLibrary.runningRoot()
    ) async -> CaptionExportMusic? {
        let segments = bgmSegments(
            piece.ranges, groupFade: piece.bgmFade, playsBefore: playsBefore,
            playsAfter: playsAfter)
        guard !piece.bgm.off else { return nil }
        var bed = video
        if let identifier = piece.bgm.track,
            let track = root.map({ BGMLibrary.load(in: $0).tracks })?.first(where: {
                $0.id == identifier
            })
        {
            // A group's own track plays at the level the movie plays its bed at, so the export
            // and the playback mix are the same (user, 2026-12-03).
            bed = await VideoBGMModel.music(
                for: piece.movie, ranges: piece.ranges, track: track)
        }
        // A level the group names is the group's own; nil keeps the movie's playback level.
        if let volume = piece.bgm.volume {
            bed = bed?.withGain(Float(volume))
        }
        let fitted = (try? await bed?.fitted(seconds: joinSeconds)) ?? bed
        return fitted?.segmenting(segments)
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
        undoable("項目を削除") {
            items.removeAll { $0.id == item.id }
            saveGroups()
        }
    }

    /// A new clip group holding `ranges`, in the order the current group lists them
    /// (user, 2026-11-20: Cmd-click ranges, then the range's context menu).
    func newGroup(from ranges: [ExportRange]) {
        let ids = Set(ranges.map(\.id))
        let chosen = items.compactMap(\.range).filter { ids.contains($0.id) }
        guard !chosen.isEmpty else { return }
        undoable("グループを作成") {
            groups.append(ExportGroup(name: "\(groups.count + 1)", ranges: chosen))
            selectedGroupIndex = groups.count - 1
            pendingStart = nil
            saveGroups()
        }
    }

    /// Removes clip group `index` when more than one exists, switching to a neighbour.
    func removeGroup(at index: Int) {
        guard groups.count > 1, groups.indices.contains(index) else { return }
        undoable("グループを削除") {
            groups.remove(at: index)
            selectedGroupIndex = min(selectedGroupIndex, groups.count - 1)
            pendingStart = nil
            saveGroups()
        }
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

    /// A linked group's own transition: what animates the boundary in front of it, whatever the
    /// group it sits in says (user, 2026-11-23). Nil follows that group.
    func setTransition(_ transition: GroupTransition?, forLink id: UUID) {
        guard groups.indices.contains(selectedGroupIndex),
            let index = items.firstIndex(where: { $0.link?.id == id }), var link = items[index].link
        else { return }
        link.transition = transition
        items[index] = .link(link)
        saveGroups()
    }

    /// A linked group's own fade length, in seconds.
    func setFadeSeconds(_ seconds: Double?, forLink id: UUID) {
        guard groups.indices.contains(selectedGroupIndex),
            let index = items.firstIndex(where: { $0.link?.id == id }), var link = items[index].link
        else { return }
        link.fadeSeconds = seconds.map { min(max($0, 0.1), 3) }
        items[index] = .link(link)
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

    /// The image registered for `range` alone, if any.
    func image(for range: ExportRange) -> CGImage? {
        guard let name = range.imagePath, let movie else { return nil }
        return ClipImages.image(named: name, beside: movie)
    }

    /// Registers `image` for `range` alone, replacing the range's earlier one.
    func register(image: CGImage, for range: ExportRange) throws {
        guard let movie else { return }
        var changed = range
        changed.imagePath = try ClipImages.register(
            image: image, start: range.start, beside: movie)
        update(changed)
    }

    /// Takes `range`'s image out of the export (the file stays for the ranges that still use it).
    func clearImage(for range: ExportRange) {
        var changed = range
        changed.imagePath = nil
        update(changed)
    }

    /// Where the selected group's clip images sit; moving it moves every range of the group.
    var imageAnchor: ImageAnchor {
        get {
            groups.indices.contains(selectedGroupIndex)
                ? groups[selectedGroupIndex].imageAnchor : .center
        }
        set {
            guard groups.indices.contains(selectedGroupIndex) else { return }
            groups[selectedGroupIndex].imageAnchor = newValue
            saveGroups()
        }
    }

    /// Where `range`'s image sits on the plan's canvas, as the export draws it.
    nonisolated func imageSlot(
        for range: ExportRange, image: CGImage, plan: CaptionPlan?, anchor: ImageAnchor
    ) -> CGRect? {
        guard let plan else { return nil }
        return CaptionStandIn.imageSlot(
            width: plan.width, height: plan.height,
            imageWidth: image.width, imageHeight: image.height,
            anchor: anchor, scale: range.imageScale ?? 1,
            offsetX: range.imageOffsetX ?? 0, offsetY: range.imageOffsetY ?? 0)
    }

    /// Draws the image of the range the playhead is inside in the player, or clears it. The
    /// range's timing window decides whether it is on screen, and its animation where it is
    /// while it comes in (user, 2026-11-23).
    func previewImage(at seconds: Double, captions: CaptionsModel) {
        guard let index = ranges.firstIndex(where: { seconds >= $0.start && seconds < $0.end }),
            let image = image(for: ranges[index]),
            seconds >= ranges[index].imageWindow.start, seconds < ranges[index].imageWindow.end,
            let slot = imageSlot(
                for: ranges[index], image: image, plan: captions.captions?.plan,
                anchor: imageAnchor)
        else {
            captions.previewClipImage(nil, slot: nil)
            return
        }
        let animations = Self.animations(ranges, at: index)
        captions.previewClipImage(
            image,
            slot: Self.animated(
                slot, range: ranges[index], at: seconds,
                entry: animations.entry, exit: animations.exit))
    }

    /// The animations this range actually plays: where the next range carries the same image in
    /// the same place, the picture carries straight on and neither side animates it (user,
    /// 2026-11-23).
    nonisolated static func animations(
        _ ranges: [ExportRange], at index: Int, sameImage: (String, String) -> Bool = { $0 == $1 }
    ) -> (entry: ClipImageAnimation?, exit: ClipImageAnimation?) {
        guard ranges.indices.contains(index) else { return (nil, nil) }
        let range = ranges[index]
        let next = ranges.indices.contains(index + 1) ? ranges[index + 1] : nil
        let carriedIn =
            index > 0 && ranges[index - 1].carriesImage(into: range, sameImage: sameImage)
        return (
            carriedIn ? nil : range.imageEntryAnimation,
            range.carriesImage(into: next, sameImage: sameImage) ? nil : range.imageExitAnimation
        )
    }

    /// Where `slot` is at `seconds` while the range's image comes in or goes out: the slide and
    /// zoom animations move it, so scrubbing the player shows them (user, 2026-11-23).
    nonisolated static func animated(
        _ slot: CGRect, range: ExportRange, at seconds: Double,
        entry: ClipImageAnimation?, exit: ClipImageAnimation?
    ) -> CGRect {
        let window = range.imageWindow
        // Each edge has its own length and curve (user, 2026-11-29); zero means the picture is
        // simply there, which is what the renderer draws for a one-frame ramp.
        let entrySpan = range.entrySeconds
        let exitSpan = range.exitSeconds
        if exitSpan > 0, seconds >= window.end - exitSpan, let exit, exit != .none {
            return moved(
                slot, animation: exit,
                progress: range.exitEasing.eased(1 - max(0, (window.end - seconds) / exitSpan)),
                leaving: true)
        }
        guard let entry, entry != .none, entrySpan > 0 else { return slot }
        return moved(
            slot, animation: entry,
            progress: range.entryEasing.eased(
                min(1, max(0, (seconds - window.start) / entrySpan))))
    }

    /// The range's own animations, ignoring what the ranges either side of it carry.
    nonisolated static func animated(_ slot: CGRect, range: ExportRange, at seconds: Double)
        -> CGRect
    {
        animated(
            slot, range: range, at: seconds,
            entry: range.imageEntryAnimation, exit: range.imageExitAnimation)
    }

    /// `slot` part way through an animation: `progress` 0 is the animation's start, 1 its end.
    /// Coming in ends in place; going out ends off screen (user, 2026-11-23).
    private nonisolated static func moved(
        _ slot: CGRect, animation: ClipImageAnimation, progress: Double, leaving: Bool = false
    ) -> CGRect {
        switch animation {
        case .none, .fade:
            return slot
        case .slide:
            var moved = slot
            moved.origin.x += (leaving ? progress : progress - 1) * (slot.minX + slot.width)
            return moved
        case .scale:
            let share = leaving ? 1 - 0.3 * progress : 0.7 + 0.3 * progress
            let width = slot.width * share
            let height = slot.height * share
            return CGRect(
                x: slot.midX - width / 2, y: slot.midY - height / 2,
                width: width, height: height)
        }
    }

    /// Persists all clip groups beside `movie`.
    func saveGroups() {
        guard let movie else { return }
        // The group records the picture it is being exported with, so selecting it again restores
        // the choice instead of the app's default (user, 2026-11-30).
        if groups.indices.contains(selectedGroupIndex) {
            groups[selectedGroupIndex].highQuality = highQuality
            groups[selectedGroupIndex].outputs720p = outputs720p
        }
        LoopClipFiles.saveGroups(groups, for: movie)
    }

    /// Moves one edge of a cut section to `seconds`, keeping the section at least a twentieth of
    /// a second long. The handle's drag and the checks both end here (user, 2026-12-02).
    /// Moves one edge of a cut section to `seconds`, keeping the section at least a twentieth of
    /// a second long and, with `limit`, inside the movie it is cut from. The handle's drag and
    /// the checks both end here (user, 2026-12-02). The limit is the movie's length: bounding it
    /// by `duration` (the cuts' total) pinned a section's end onto its own start
    /// (user, 2026-11-29).
    func setRangeEdge(
        _ id: UUID, isStart: Bool, to seconds: Double, limit: Double = .infinity
    ) {
        guard let index = ranges.firstIndex(where: { $0.id == id }) else { return }
        if isStart {
            ranges[index].start = min(max(0, seconds), ranges[index].end - 0.05)
        } else {
            ranges[index].end = max(min(limit, seconds), ranges[index].start + 0.05)
        }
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

    /// The window's undo manager: the clip edits register there, so ⌘Z takes them back with the
    /// rest of the app's undo rather than a stack of their own (user, 2026-12-02).
    @ObservationIgnored var undoManager: UndoManager?

    /// Runs a clip edit a person can take back with ⌘Z: the group list as it was goes to the
    /// window's undo manager, so undo restores it and redo re-applies it.
    private func undoable(_ name: String, _ change: () -> Void) {
        let before = groups
        change()
        guard groups != before,
            let manager = undoManager ?? NSApp?.keyWindow?.undoManager
                ?? NSApp?.windows.first(where: \.isVisible)?.undoManager
        else { return }
        registerUndo(to: before, name: name, manager: manager)
    }

    /// Registers the restore of `state`; run from inside an undo it becomes the redo, so the same
    /// registration serves both directions.
    private func registerUndo(to state: [ExportGroup], name: String, manager: UndoManager) {
        manager.registerUndo(withTarget: self) { model in
            let current = model.groups
            model.groups = state
            model.selectedGroupIndex = max(0, min(model.selectedGroupIndex, state.count - 1))
            model.saveGroups()
            model.registerUndo(to: current, name: name, manager: manager)
        }
        manager.setActionName(name)
    }

    func markStart(at seconds: Double) { pendingStart = max(0, seconds) }

    /// Adds the range from the marked start to `seconds` (either way round).
    func markEnd(at seconds: Double) {
        guard let start = pendingStart, seconds != start else { return }
        undoable("区間を追加") {
            items.append(.range(ExportRange(start: min(start, seconds), end: max(start, seconds))))
            pendingStart = nil
            saveGroups()
        }
    }

    func add(_ clip: ClipPoint) {
        undoable("おすすめを追加") {
            items += clip.ranges.map { .range(ExportRange(start: $0.start, end: $0.end)) }
            saveGroups()
        }
    }

    /// Reorders the group's pieces, links and ranges alike.
    func move(from source: IndexSet, to destination: Int) {
        undoable("並べ替え") {
            items.move(fromOffsets: source, toOffset: destination)
            saveGroups()
        }
    }

    func remove(_ range: ExportRange) {
        undoable("区間を削除") {
            items.removeAll { $0.id == range.id }
            saveGroups()
        }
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
    /// The selected group's pieces. Every group would write all of them, so 書き出し wrote
    /// group 1's footage whatever group was chosen (user, 2026-11-23).
    func pieces() -> [ExportJoin.Piece] { joinPieces }

    /// The intervals the export writes: the selected group's own items, so a setting kept per
    /// interval — a speaker mute, a bed level — reaches the job. The movie's own ranges carry no
    /// such settings, and writing from them dropped the panel's mute (user, 2026-12-03).
    ///
    /// Only `movie`'s own pieces: a linked group's seconds are counted on its own movie, and
    /// handing them to this one made the write refuse the range as outside the movie (the group
    /// 2 export of 2026-12-04 asked for 15166 s of a 5604 s review).
    static func jobRanges(
        _ ranges: [ExportRange], pieces: [ExportJoin.Piece], movie: URL
    ) -> [ExportRange] {
        let chosen = pieces.filter { $0.movie == movie }.flatMap(\.ranges)
        return chosen.isEmpty ? ranges : chosen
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

    /// Exports the ranges to `output` with the captions as `captions` shows them. `replacing` is
    /// the save panel's own Replace answer, which macOS no longer acts on itself (user,
    /// 2026-11-29): the target the user confirmed replacing is cleared here, while every other
    /// write still refuses to overwrite a movie.
    func export(
        to output: URL, captions: CaptionsModel, music: CaptionExportMusic? = nil,
        cues: [TranscriptCue] = [], replacing: Bool = false
    ) {
        guard problem(captions: captions) == nil, let movie else { return }
        let transcriptURL = DeliveryCaptions.sibling(of: output, ".srt")
        let markURL = LoopClipFiles.bgmMark(of: output)
        if replacing, FileManager.default.fileExists(atPath: output.path(percentEncoded: false)) {
            do {
                try FileManager.default.removeItem(at: output)
            } catch {
                finished = nil
                status = "書き出せません: \(Self.reason(error))"
                return
            }
        }
        // A movie that is there is never overwritten, nor are the sidecars beside it. A target
        // whose movie is gone has only this export's earlier sidecars left, so a re-export
        // replaces that stale SRT instead of writing the new ranges beside the old text
        // (user, 2026-11-24).
        if FileManager.default.fileExists(atPath: output.path(percentEncoded: false)) {
            finished = nil
            status = "書き出せません: 同じ名前のファイルが既にあります: \(output.lastPathComponent)"
            return
        }
        for stale in [transcriptURL, markURL]
        where FileManager.default.fileExists(atPath: stale.path(percentEncoded: false)) {
            do {
                try FileManager.default.removeItem(at: stale)
            } catch {
                finished = nil
                status = "書き出せません: \(Self.reason(error))"
                return
            }
        }
        // Prove the destination accepts a write before minutes of encoding: a folder the app may
        // not write (an unpermitted volume, a read-only folder) fails at once and says why.
        if let problem = Self.writeProblem(in: output.deletingLastPathComponent()) {
            finished = nil
            status = "書き出せません: \(problem)"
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
            movie: movie, plan: includesCaptions ? shown : nil,
            ranges: Self.jobRanges(ranges, pieces: pieces(), movie: movie).map {
                CaptionExportRange(start: $0.start, end: $0.end, speakerMuted: $0.speakerMuted)
            },
            fill: captions.fill, shadow: captions.shadow,
            speakerFills: captions.speakerFills, style: captions.presetStyle,
            nameplate: shown == nil ? nil : captions.underlay?.bitmap,
            iconless: shown == nil ? nil : captions.iconless?.bitmap,
            spanIcons: shown == nil ? [] : captions.spanIcons,
            standIn: includesCaptions && captions.isShown ? standIn : nil,
            standIns: registeredStandIns(captions: captions, plan: shown),
            countdown: includesCaptions && captions.isShown ? countdown : nil,
            allowBurned: allowsBurned, output: output, music: music,
            // The high-quality pass asks for a bigger picture, so it wins over the 720p switch: a movie
            // written at 720p was then reported as already at the target and never made high quality
            // (user, 2026-12-02).
            maxShortEdge: capsAt720p ? 720 : nil, crop: crop?.crop)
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
                    job.ranges = try await LoopBoundary.snapped(movie: movie, ranges: job.ranges)
                    ranges = Self.snapped(ranges, to: job.ranges)
                    // An image's window is its range's own times, so it has to move with the cut:
                    // a stand-in left on the old boundary was missing for the frames the snap
                    // added, which is the picture vanishing at 00:36 (user, 2026-11-24).
                    job.standIns = registeredStandIns(captions: captions, plan: shown)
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
                // The bar is the job's, not the pieces': the high-quality pass that follows the write
                // reports the last tenth instead of leaving the bar complete while it runs
                // (user, 2026-12-03).
                defer { continuation.finish() }
                let report: @Sendable (Double) -> Void = { continuation.yield($0 * 0.9) }
                let pieces = self.pieces()
                // The bed's fitted loop and gain go beside the export: the level it was mixed at
                // is what a check has to compare against, not a scale guessed from the audio.
                var written = job
                if let first = pieces.first {
                    written.music = await Self.pieceBed(
                        first, video: job.music, joinSeconds: Self.joinSeconds(pieces))
                }
                let recorded = written
                async let done: Void =
                    ExportJoin.joins(pieces, movie: movie)
                    ? Self.join(
                        pieces, job: written, output: output,
                        jingle: JingleLibrary.firstMovieURL(),
                        progress: { done, total in
                            report(total > 0 ? Double(done) / Double(total) : 0)
                        }, finish: {})
                    : Self.write(written, exporter, report)
                // The stream ends when the write does: draining it first waited on a continuation
                // that only this task's own exit finishes, so the export wrote the movie and then
                // stopped before its sidecars, its status and its reveal (user, 2026-12-03).
                let drain = Task { for await fraction in fractions { progress = fraction } }
                try await done
                continuation.finish()
                await drain.value
                progress = 0.9
                // Placed sound effects go on last, over the written movie, so a piece's own
                // section offsets are measured on the finished timeline (user, 2026-11-29).
                let placements = SEExport.placements(
                    pieces: pieces, starts: ExportJoin.bedStarts(pieces),
                    root: SELibrary.root(near: Bundle.main.bundleURL))
                if !placements.isEmpty {
                    do {
                        try await SEExport.mix(
                            into: output, placements: placements, ffmpeg: Self.ffmpeg)
                    } catch {
                        finished = output
                        status = "動画は書き出しましたが、効果音を混ぜられませんでした: \(Self.reason(error))"
                        workspace.activateFileViewerSelecting([output])
                        return
                    }
                }
                do {
                    try LoopClipFiles.write(
                        recorded,
                        cues: LoopClipFiles.cues(
                            from: captions.captions?.plan, merging: cues))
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
                // The wrap is only a seam to judge when the bed runs through it: a segment marked
                // off, or a fade, at either side of the wrap asks for that silence (user,
                // 2026-11-26), so a hole there is the setting, not a fault.
                let bed = music?.segments ?? []
                let bedRunsThroughWrap =
                    bed.isEmpty
                    || (!bed[0].muted && bed[0].fadeIn == 0
                        && !bed[bed.count - 1].muted && bed[bed.count - 1].fadeOut == 0)
                if music != nil, bedRunsThroughWrap,
                    let check = try? await LoopAudioCheck.measure(output), !check.isClean
                {
                    status! += "（ループの音声に問題: \(check.problems.joined(separator: "; "))）"
                }
                // The high-quality pass is a quality pass, not a resolution change: it runs before the 720p
                // switch's picture is made, so a 720p export keeps the detail the pass added
                // (user, 2026-11-30). It also covers another movie's linked material, which the
                // write cannot reach itself (user, 2026-11-25). It runs whenever the switch is on,
                // even from a source already at 1080: the pass resamples the picture through the
                // super-resolution model, so it adds detail at the same size too — skipping it
                // there made 「高画質化」 a no-op for a 1080 source and left the 720p file a plain
                // downscale of the write (user, 2026-11-30).
                let order = self.pieces()
                let passEdge = ExportHighQuality.renderEdge
                let ownEdge = await ExportHighQuality.movieShortEdge(of: output) ?? passEdge
                // The picture the 720p file is made from, recorded before the pass so a write that
                // never reached the high-quality pass's edge is visible to the check (user, 2026-11-30).
                qualityEdge = ownEdge
                var note: String?
                if highQuality, let checkout = BGMLibraryModel.checkout {
                    status = "高画質化中…（\(qualityTarget.label)）"
                    // The high-quality pass holds the bar's last tenth until its own pass returns
                    // (user, 2026-12-03).
                    progress = 0.95
                    let probe = await Self.frameCount(of: output)
                    let frames =
                        probe.map {
                            ExportHighQuality.rangeFrames(
                                durations: order.map(\.seconds), rate: $0.rate,
                                frames: $0.frames)
                        } ?? []
                    switch await ExportHighQuality.run(
                        movie: output, ranges: frames, target: qualityTarget, checkout: checkout,
                        shortEdge: passEdge)
                    {
                    case .failed(let failure):
                        note = "高画質化なし: \(failure)"
                    case .cancelled:
                        // The cancel the user asked for reaches the panel's own cancelled state.
                        throw CancellationError()
                    case .alreadyAtTarget:
                        self.qualityEdge = await ExportHighQuality.movieShortEdge(of: output)
                    case .applied:
                        self.qualityEdge = await ExportHighQuality.movieShortEdge(of: output)
                        highQualityApplied = true
                    }
                }
                // The 720p switch still decides the delivered picture, and it is made from the
                // high-quality pass's larger one instead of from the source (user, 2026-11-30).
                if outputs720p,
                    let written = await ExportHighQuality.movieShortEdge(of: output), written > 720
                {
                    status = "720pに変換中…"
                    if let why = await Self.scaleDown(output, shortEdge: 720) {
                        note = "720pにできません: \(why)"
                    } else {
                        note = highQualityApplied ? "高画質化→720p" : "720p"
                    }
                } else if highQualityApplied, let edge = self.qualityEdge {
                    note = "\(edge)p"
                }
                if let note {
                    status = "書き出しました: \(output.lastPathComponent)（\(note)）"
                }
                progress = 1
                workspace.activateFileViewerSelecting([output])
            } catch is CancellationError {
                status = "書き出しをキャンセルしました"
            } catch {
                status = "書き出せません: \(Self.describe(error))"
            }
        }
    }

    func cancel() { task?.cancel() }

    /// Scales `movie` down to `shortEdge` in place with ffmpeg. The 720p switch's picture is made
    /// from the high-quality pass's larger one rather than from the source, so the pass's detail survives the
    /// smaller write (user, 2026-11-30). nil when the movie is at that edge already or was
    /// replaced; otherwise the one line that says why it was left alone, so the panel's status and
    /// a check can name the cause instead of only the failure (user, 2026-11-30).
    nonisolated static func scaleDown(_ movie: URL, shortEdge: Int) async -> String? {
        // A relative path cannot be a child's working directory, and the panel and the checks can
        // both hand one in (user, 2026-11-30).
        let movie = movie.standardizedFileURL
        let asset = AVURLAsset(url: movie)
        guard let track = try? await asset.loadTracks(withMediaType: .video).first,
            let natural = try? await track.load(.naturalSize)
        else { return "動画を読めません" }
        let frame = (width: Int(natural.width.rounded()), height: Int(natural.height.rounded()))
        let size = CropExport.scaled(frame, maxShortEdge: shortEdge)
        guard size != frame else { return nil }
        let folder = movie.deletingLastPathComponent()
        let staged = folder.appending(
            path: ".\(movie.deletingPathExtension().lastPathComponent)-\(shortEdge)p.mp4")
        try? FileManager.default.removeItem(at: staged)
        let result = await BGMLibraryModel.run(
            ffmpeg,
            [
                "-y", "-i", movie.path(percentEncoded: false),
                "-vf", "scale=\(size.width):\(size.height):flags=lanczos",
                "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                "-c:a", "copy", "-movflags", "+faststart",
                staged.path(percentEncoded: false),
            ], in: folder,
            environment: ["PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"])
        guard result.status == 0 else {
            try? FileManager.default.removeItem(at: staged)
            return "ffmpeg \(result.status): \(ExportHighQuality.lastLine(of: result.output))"
        }
        do {
            _ = try FileManager.default.replaceItemAt(movie, withItemAt: staged)
            return nil
        } catch {
            try? FileManager.default.removeItem(at: staged)
            return "置換できません: \(error.localizedDescription)"
        }
    }

    /// The written movie's frames at its own rate, for splitting the high-quality pass into the ranges
    /// they were made from.
    nonisolated static func frameCount(of movie: URL) async -> (frames: Int, rate: Double)? {
        let asset = AVURLAsset(url: movie)
        guard let track = try? await asset.loadTracks(withMediaType: .video).first,
            let duration = try? await asset.load(.duration).seconds, duration > 0,
            let rate = try? await track.load(.nominalFrameRate), rate > 0
        else { return nil }
        return (max(1, Int((duration * Double(rate)).rounded())), Double(rate))
    }

    /// The clip ranges' own registered images: each drawn on its range's frames (user, 2026-11-22).
    /// Their geometry is the caption plan's canvas, so they are drawn with the captions.
    func registeredStandIns(captions: CaptionsModel, plan: CaptionPlan?)
        -> [CaptionExportStandIn]
    {
        guard includesCaptions else { return [] }
        let rate = captions.captions?.plan.rate ?? plan?.rate ?? 30
        let anchor =
            groups.indices.contains(selectedGroupIndex)
            ? groups[selectedGroupIndex].imageAnchor
            : .center
        return Self.registeredStandIns(
            ranges: ranges, movie: movie ?? URL(fileURLWithPath: "/"),
            plan: captions.captions?.plan ?? plan, anchor: anchor, rate: rate)
    }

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
        _ job: ExportJob, _ exporter: Exporter, _ report: @escaping @Sendable (Double) -> Void
    ) async throws {
        try await exporter(job) { done, total in
            report(total > 0 ? Double(done) / Double(total) : 0)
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
        let videoBed = (try? await job.music?.fitted(seconds: joinSeconds)) ?? job.music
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
            let pieceStyle =
                same ? job.style : (try? SubtitlePresetStore.load(beside: piece.movie))??.style
            // A range whose registered image cannot be read would be written without it, and the
            // movie would look delivered: name the file instead (user, 2026-11-23).
            let missing = Self.missingImages(ranges: piece.ranges, movie: piece.movie)
            guard missing.isEmpty else { throw ExportJoinError.missingImages(missing) }
            let pieceRanges = piece.ranges.map {
                CaptionExportRange(start: $0.start, end: $0.end, speakerMuted: $0.speakerMuted)
            }
            let pieceCrop = same ? job.crop : nil
            // The bed this piece plays: its own group's, which for a link is the linked group's
            // (user, 2026-11-29).
            // A piece whose neighbour carries the bed on gets no fade at that join: the bed is
            // one stream across the whole join (user, 2026-12-02).
            let bed = await Self.pieceBed(
                piece, video: videoBed, joinSeconds: joinSeconds,
                playsBefore: index > 0 && !pieces[index - 1].bgm.off,
                playsAfter: index + 1 < pieces.count && !pieces[index + 1].bgm.off)
            if await CropExport.isFractional(piece.movie) {
                // The caption renderer's grid is whole-number: a piece from a 23.976 fps movie is
                // written by ffmpeg, which cannot draw its captions (user, 2026-11-21).
                guard piecePlan == nil else {
                    throw CropExportError.captionsNeedWholeRate(piece.movie.lastPathComponent)
                }
                // The bed is mixed by the caption renderer, so a piece it cannot write would
                // leave a hole in it: say so instead of writing one.
                guard bed == nil else { throw CropExportError.musicNeedsWholeRate }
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
                ranges: piece.ranges.map {
                    CaptionExportRange(start: $0.start, end: $0.end, speakerMuted: $0.speakerMuted)
                },
                layout: same ? nil : own?.layout, faces: same ? nil : own?.faces,
                style: pieceStyle,
                fill: drawnLook.fill, shadow: drawnLook.shadow,
                speakerFills: drawnLook.fills,
                nameplate: drawn.nameplate, iconless: drawn.iconless,
                spanIcons: drawn.spanIcons,
                standIn: same ? job.standIn : nil,
                standIns: Self.registeredStandIns(
                    ranges: piece.ranges, movie: piece.movie, plan: piecePlan,
                    anchor: piece.imageAnchor,
                    rate: Self.standInRate(canvas: rate, plan: piecePlan)),
                countdown: same ? job.countdown : nil,
                output: file, allowBurned: same && job.allowBurned,
                // The written movie keeps the open movie's BGM for every piece, other movies'
                // footage included (user, 2026-11-21): one track, one gain, throughout.
                music: bed?.starting(at: begins[index]),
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

    /// The rate a piece's ranges are counted at. The canvas rate is only known once the first
    /// piece is written, so the first piece takes its plan's own rate: at 0 every registered image
    /// it carries was dropped and the export showed none (user, 2026-11-23).
    nonisolated static func standInRate(canvas: Int, plan: CaptionPlan?) -> Int {
        canvas > 0 ? canvas : (plan?.rate ?? 0)
    }

    /// The registered image files `ranges` name that are not beside `movie`, so a movie is never
    /// written without the images it asks for.
    nonisolated static func missingImages(ranges: [ExportRange], movie: URL) -> [String] {
        ranges.compactMap(\.imagePath).filter { name in
            ClipImages.image(named: name, beside: movie) == nil
        }
    }

    /// `ranges` moved to the snapped boundaries, every other setting kept: the snap moves a cut
    /// to a pause, and each image's window has to move with it (user, 2026-11-24).
    nonisolated static func snapped(
        _ ranges: [ExportRange], to boundaries: [CaptionExportRange]
    ) -> [ExportRange] {
        ranges.enumerated().map { index, range in
            guard boundaries.indices.contains(index) else { return range }
            var moved = range
            moved.start = boundaries[index].start
            moved.end = boundaries[index].end
            return moved
        }
    }

    /// Each clip range's registered image and where it sits, for one piece: the range's delivery
    /// frames, its group's anchor, and its own scale and nudge (user, 2026-11-22).
    nonisolated static func registeredStandIns(
        ranges: [ExportRange], movie: URL, plan: CaptionPlan?, anchor: ImageAnchor, rate: Int
    ) -> [CaptionExportStandIn] {
        guard let plan, rate > 0 else { return [] }
        // The viewer names each registration after its own range, so the same picture registered
        // twice is two names for one image: comparing names alone faded it out and in again at
        // the cut between them (user, 2026-11-24).
        var digests: [String: String] = [:]
        for range in ranges {
            guard let name = range.imagePath, digests[name] == nil else { continue }
            digests[name] = ClipImages.digest(named: name, beside: movie)
        }
        let sameImage: (String, String) -> Bool = { left, right in
            left == right || digests[left] != nil && digests[left] == digests[right]
        }
        var result: [CaptionExportStandIn] = []
        for (index, range) in ranges.enumerated() {
            if let name = range.imagePath,
                let image = ClipImages.image(named: name, beside: movie)
            {
                // The image's own window (user, 2026-11-23), in delivery frames: the renderer
                // matches a window against the delivery frame it is writing, not the piece's own
                // frame count, so a range at 203s opens at frame 6117 and a piece-relative window
                // drew no image at all (user, 2026-11-23).
                let window = range.imageWindow
                let from = Int((window.start * Double(rate)).rounded())
                let to = Int((window.end * Double(rate)).rounded())
                if to > from {
                    // An image the next range carries on with keeps its place, so it is drawn
                    // straight through the cut instead of fading or sliding (user, 2026-11-23).
                    let animations = animations(ranges, at: index, sameImage: sameImage)
                    let entry = animations.entry ?? .none
                    let exit = animations.exit ?? .none
                    result.append(
                        CaptionExportStandIn(
                            image: image,
                            slot: CaptionStandIn.imageSlot(
                                width: plan.width, height: plan.height,
                                imageWidth: image.width, imageHeight: image.height,
                                anchor: anchor, scale: range.imageScale ?? 1,
                                offsetX: range.imageOffsetX ?? 0,
                                offsetY: range.imageOffsetY ?? 0),
                            windows: [(start: from, end: to)],
                            hiddenCaptionWindows: [],
                            fadeSeconds: entry == .none ? 0 : range.entrySeconds,
                            animation: CaptionStandInAnimation(rawValue: entry.rawValue)
                                ?? .none,
                            animationSeconds: range.entrySeconds,
                            exitAnimation: CaptionStandInAnimation(rawValue: exit.rawValue)
                                ?? .none,
                            exitSeconds: range.exitSeconds,
                            exitFadeSeconds: 0,
                            easing: range.entryEasing, exitEasing: range.exitEasing))
                }
            }
        }
        return result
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
            movie: job.movie, plan: job.plan, ranges: job.ranges, style: job.style,
            fill: job.fill,
            shadow: job.shadow, speakerFills: job.speakerFills,
            nameplate: job.nameplate, iconless: job.iconless, spanIcons: job.spanIcons,
            standIn: job.standIn, standIns: job.standIns, countdown: job.countdown,
            output: job.output, allowBurned: job.allowBurned,
            music: job.music, maxShortEdge: job.maxShortEdge, crop: job.crop,
            progress: progress)
    }
}

enum ExportJoinError: Error, LocalizedError, Equatable {
    case noVideo(String)
    case ffmpeg(String)
    case missingImages([String])

    var errorDescription: String? {
        switch self {
        case .noVideo(let name): "\(name) に映像トラックがありません"
        case .ffmpeg(let output): "つなぎ合わせに失敗しました: \(output.suffix(400))"
        case .missingImages(let names):
            "切り抜きの画像を読めません: \(names.joined(separator: ", "))"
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
