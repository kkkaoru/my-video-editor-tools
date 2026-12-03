import AppKit
import CaptionRender
import Foundation
import Observation
import TranscriptCore

/// The nameplate and the shown speakers' icons as one canvas under the captions.
final class CaptionUnderlayImage: Sendable {
    let bitmap: MotionCaptionBitmap
    let image: CGImage

    init(_ bitmap: MotionCaptionBitmap) throws {
        self.bitmap = bitmap
        image = try bitmap.image()
    }
}

/// The open video's caption plan and how the viewer draws it: shown per video (off by default
/// when the delivery already has them burned), its position and shown speakers, and an
/// A movie's saved look (the pickers' overrides of its plan) and the fill, shadow and single
/// colours it draws. The viewer builds one from its own state; an export builds one for every
/// piece that is not the open movie, which must draw that movie's own look rather than the open
/// movie's or the plan's default.
struct SavedCaptionLook: Equatable {
    var usesGradient = true
    var top: String?
    var bottom: String?
    var border: String?
    var topLocation: Double?
    var bottomLocation: Double?
    var smoothness: Double?
    var showsShadow = true
    var shadowColour: String?
    var shadowOffsetY: Double?
    var shadowSigma: Double?
    var shadowOpacity: Double?

    init(
        usesGradient: Bool = true, top: String? = nil, bottom: String? = nil, border: String? = nil,
        topLocation: Double? = nil, bottomLocation: Double? = nil, smoothness: Double? = nil,
        showsShadow: Bool = true, shadowColour: String? = nil, shadowOffsetY: Double? = nil,
        shadowSigma: Double? = nil, shadowOpacity: Double? = nil
    ) {
        self.usesGradient = usesGradient
        self.top = top
        self.bottom = bottom
        self.border = border
        self.topLocation = topLocation
        self.bottomLocation = bottomLocation
        self.smoothness = smoothness
        self.showsShadow = showsShadow
        self.shadowColour = shadowColour
        self.shadowOffsetY = shadowOffsetY
        self.shadowSigma = shadowSigma
        self.shadowOpacity = shadowOpacity
    }

    /// The look saved for `movie`, nil when it has none (it draws its plan's own style).
    static func saved(
        for movie: URL, defaults: UserDefaults? = .standard
    ) -> SavedCaptionLook? {
        guard
            let looks = defaults?.dictionary(forKey: CaptionsModel.looksKey)
                as? [String: [String: Any]],
            let saved = looks[PlaybackResume.key(for: movie)], !saved.isEmpty
        else { return nil }
        let top = saved["topLocation"] as? Double
        let bottom = saved["bottomLocation"] as? Double
        var ordered = false
        if let top, let bottom { ordered = (0...1).contains(top) && (top...1).contains(bottom) }
        return SavedCaptionLook(
            usesGradient: saved["gradient"] as? Bool ?? true,
            top: (saved["top"] as? String).flatMap(hex),
            bottom: (saved["bottom"] as? String).flatMap(hex),
            border: (saved["border"] as? String).flatMap(hex),
            topLocation: ordered ? top : nil, bottomLocation: ordered ? bottom : nil,
            smoothness: (saved["smoothness"] as? Double).flatMap {
                (0...1).contains($0) ? $0 : nil
            },
            showsShadow: saved["shadow"] as? Bool ?? true,
            shadowColour: (saved["shadowColour"] as? String).flatMap(hex),
            shadowOffsetY: (saved["shadowOffsetY"] as? Double).flatMap {
                CaptionsModel.shadowOffsetYRange.contains($0) ? $0 : nil
            },
            shadowSigma: (saved["shadowSigma"] as? Double).flatMap {
                CaptionsModel.shadowSigmaRange.contains($0) ? $0 : nil
            },
            shadowOpacity: (saved["shadowOpacity"] as? Double).flatMap {
                (0...1).contains($0) ? $0 : nil
            })
    }

    private static func hex(_ value: String) -> String? { CaptionsModel.validHex(value) }

    /// The fill the look draws; nil keeps every title's own style's look.
    func fill(plan: CaptionPlan?) -> CaptionFill? {
        let stops = topLocation != nil
        guard
            top != nil || bottom != nil || !usesGradient || stops || smoothness != nil
                || border != nil
        else { return nil }
        return CaptionFill(
            top: top ?? plan?.style.gradientTop ?? "#FFFFFF",
            bottom: bottom ?? plan?.style.gradientBottom ?? "#FFFFFF",
            gradient: usesGradient,
            topLocation: stops ? topLocation : nil,
            bottomLocation: stops ? bottomLocation : nil,
            smoothness: smoothness, border: border)
    }

    /// The shadow the look draws; nil keeps the plan's.
    var shadow: CaptionShadow? {
        guard showsShadow else { return CaptionShadow(opacity: 0) }
        guard
            shadowColour != nil || shadowOffsetY != nil || shadowSigma != nil
                || shadowOpacity != nil
        else { return nil }
        return CaptionShadow(
            colour: shadowColour ?? CaptionsModel.defaultShadowColour, offsetY: shadowOffsetY,
            sigma: shadowSigma, opacity: shadowOpacity)
    }

    /// Single colours for every speaker while グラデーション is off (version 2).
    func speakerFills(plan: CaptionPlan?) -> [String: CaptionFill] {
        usesGradient ? [:] : plan?.speakerFills(gradient: false) ?? [:]
    }
}

/// アイコン表示 shared by every video and a look (colours, gradient stops, smoothness, shadow)
/// saved per video, the plan's own until changed.
@MainActor @Observable
final class CaptionsModel {
    typealias Loader = @Sendable (URL) async throws -> DeliveryCaptions?
    static let shownKey = "TranscriptViewer.captionsShown"
    static let nameplateKey = "TranscriptViewer.captionsNameplate"
    /// Each video's セーフゾーン表示 by `PlaybackResume.key`; shown unless turned off.
    static let safeZoneKey = "TranscriptViewer.captionsSafeZoneByMovie"
    static let safeLinkedKey = "TranscriptViewer.captionsSafeSidesLinked"
    /// The safe zone a movie without its own takes, in percent of the width (sides) and height
    /// (top, bottom): the user's adjustment of youtube-rFIx2h_yonE-probe-d (2026-11-13), whose top
    /// band reaches the middle of the top caption.
    static let defaultSafeZone = SafePercents(left: 7.5, right: 7.5, top: 10, bottom: 10)
    /// Each video's look by `PlaybackResume.key`: only what differs from the plan is stored.
    nonisolated static let looksKey = "TranscriptViewer.captionLooks"
    /// The shadow when neither the plan nor the video's look says otherwise: style 20's black.
    nonisolated static let defaultShadowColour = "#000000"
    nonisolated static let defaultShadowOffsetY = 16.0
    nonisolated static let defaultShadowSigma = 8.0
    nonisolated static let defaultShadowOpacity = 0.8
    /// What the shadow sliders offer; a stored value outside them is the plan's.
    nonisolated static let shadowOffsetYRange = 0.0...64.0
    nonisolated static let shadowSigmaRange = 0.0...40.0
    /// One look once applied to every video; a colour chosen for one clip recoloured them all, so
    /// it is dropped (user, 2026-11-08: each video keeps its own colours).
    static let sharedLookKeys = [
        "TranscriptViewer.captionsGradient", "TranscriptViewer.captionsTop",
        "TranscriptViewer.captionsBottom", "TranscriptViewer.captionsTopLocation",
        "TranscriptViewer.captionsBottomLocation", "TranscriptViewer.captionsSmoothness",
    ]

    private(set) var captions: DeliveryCaptions?
    private(set) var issue: String?
    private(set) var movie: URL?
    /// The open movie's caption position, as saved beside it (`<stem>.caption-layout.json`).
    private(set) var layout = CaptionLayout.plan
    /// The open movie's registered subtitle preset, as stored beside it
    /// (`<stem>.subtitle-preset.json`); nil draws its plan's own style (style 20).
    private(set) var preset: SubtitlePresetSelection?
    /// Speakers hidden in the open movie (`CaptionPlan.unassigned`: titles without one).
    var hiddenSpeakers: Set<String> = [] { didSet { refresh() } }
    /// The plan placed by `layout` without the hidden speakers: what is drawn and exported.
    private(set) var placed: CaptionPlan?
    /// アイコン表示: the nameplate and the shown speakers' icons.
    private(set) var underlay: CaptionUnderlayImage?
    /// `underlay` without the speakers' icons: drawn on the plan's `iconsHidden` frames.
    private(set) var iconless: CaptionUnderlayImage?
    /// The shown speakers' icons drawn only on their own frames (the plan's `iconSpans`).
    private(set) var spanIcons: [CaptionSpanIcon] = []
    /// The safe zone's bands, drawn over the captions while shown; never exported.
    private(set) var safeZone: CaptionUnderlayImage?
    /// Bumped whenever `placed` or `underlay` is rebuilt.
    private(set) var revision = 0
    /// The text logo's style as last changed here, drawn until the saved edits are read back.
    private(set) var pendingBannerStyle: MotionCaptionStyle?
    /// Why the plan could not be placed or its icons drawn (nothing is drawn then).
    private(set) var placementIssue: String?
    /// Per-movie overrides of the burned-based default (`PlaybackResume.key`).
    private var shownOverrides: [String: Bool]
    private var safeZoneOverrides: [String: Bool]
    var showsNameplate: Bool {
        didSet {
            defaults?.set(showsNameplate, forKey: Self.nameplateKey)
            refresh()
        }
    }
    /// The open video's look, saved for it alone.
    var usesGradient = true { didSet { saveLook() } }
    /// `#RRGGBB` overrides of the plan's face colours; nil keeps the plan's.
    var topColour: String? { didSet { saveLook() } }
    var bottomColour: String? { didSet { saveLook() } }
    /// `#RRGGBB` of the border band around the glyphs; nil keeps the plan's (white).
    var borderColour: String? { didSet { saveLook() } }
    /// Overrides of the plan's gradient stops (fractions of a line's box from its top) and of
    /// its smoothness (1 is Motion's smootherstep, 0 a straight blend); nil keeps the plan's.
    private(set) var topLocationOverride: Double? { didSet { saveLook() } }
    private(set) var bottomLocationOverride: Double? { didSet { saveLook() } }
    private(set) var smoothnessOverride: Double? { didSet { saveLook() } }
    /// 影: on by default; the plan's black shadow until the video's colour, offset, blur or
    /// opacity is changed.
    var showsShadow = true { didSet { saveLook() } }
    /// `#RRGGBB` shadow colour; nil keeps the plan's (black).
    var shadowColour: String? { didSet { saveLook() } }
    private(set) var shadowOffsetYOverride: Double? { didSet { saveLook() } }
    private(set) var shadowSigmaOverride: Double? { didSet { saveLook() } }
    private(set) var shadowOpacityOverride: Double? { didSet { saveLook() } }
    @ObservationIgnored private var looks: [String: [String: Any]]
    @ObservationIgnored private var applyingLook = false
    @ObservationIgnored private let defaults: UserDefaults?
    @ObservationIgnored private let load: Loader
    @ObservationIgnored private(set) var loading: Task<Void, Never>?
    @ObservationIgnored private let stamp: @Sendable (URL) -> DeliveryCaptions.Stamp?
    @ObservationIgnored private let checkEvery: Duration
    @ObservationIgnored private var watching: Task<Void, Never>?
    /// True while the checkout's `replay.caption_rows` rewrites the open movie's plan.
    private(set) var aligningPlan = false
    /// 話者: the three lanes' names typed for this video, in lane order; the plan holds them once
    /// applied (`replay.caption_speakers`), so an empty lane is not a speaker.
    var speakerNames = ["", "", ""]
    /// Which of them the video's captions start on.
    var defaultSpeakerName = ""
    /// True while `replay.caption_speakers` rewrites the open movie's plan.
    private(set) var applyingSpeakers = false
    /// Runs that writer; injectable so tests never start a process.
    @ObservationIgnored var writeSpeakers: @Sendable (URL, [String], String) async -> (
        status: Int32, output: String
    ) = { movie, names, speaker in
        guard let checkout = BGMLibraryModel.checkout else { return (-1, "checkout not found") }
        var arguments = ["-B", "-m", "replay.caption_speakers", movie.path]
        for name in names { arguments += ["--speaker", name] }
        arguments += ["--default", speaker]
        return await BGMLibraryModel.run(
            checkout.appending(path: ".venv/bin/python"), arguments, in: checkout,
            environment: ["PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"])
    }
    /// Runs that fixer; injectable so tests never start a process.
    @ObservationIgnored var alignRows: @Sendable (URL) async -> (status: Int32, output: String) = {
        movie in
        guard let checkout = BGMLibraryModel.checkout else { return (-1, "checkout not found") }
        return await BGMLibraryModel.run(
            checkout.appending(path: ".venv/bin/python"),
            ["-B", "-m", "replay.caption_rows", DeliveryCaptions.planURL(for: movie).path],
            in: checkout,
            environment: ["PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"])
    }

    init(
        defaults: UserDefaults? = nil,
        load: @escaping Loader = { try DeliveryCaptions.load(movie: $0) },
        stamp: @escaping @Sendable (URL) -> DeliveryCaptions.Stamp? = {
            DeliveryCaptions.stamp(movie: $0)
        },
        checkEvery: Duration = .seconds(2)
    ) {
        self.defaults = defaults
        self.load = load
        self.stamp = stamp
        self.checkEvery = checkEvery
        shownOverrides = defaults?.dictionary(forKey: Self.shownKey) as? [String: Bool] ?? [:]
        showsNameplate = defaults?.object(forKey: Self.nameplateKey) as? Bool ?? true
        safeZoneOverrides = defaults?.dictionary(forKey: Self.safeZoneKey) as? [String: Bool] ?? [:]
        linksSafeSides = defaults?.object(forKey: Self.safeLinkedKey) as? Bool ?? true
        looks = defaults?.dictionary(forKey: Self.looksKey) as? [String: [String: Any]] ?? [:]
        for key in Self.sharedLookKeys { defaults?.removeObject(forKey: key) }
    }

    /// Shows `movie`'s own look; a stored value out of range is the plan's.
    private func applyLook(_ movie: URL?) {
        let saved = movie.flatMap { looks[PlaybackResume.key(for: $0)] } ?? [:]
        applyingLook = true
        defer { applyingLook = false }
        usesGradient = saved["gradient"] as? Bool ?? true
        topColour = (saved["top"] as? String).flatMap(Self.validHex)
        bottomColour = (saved["bottom"] as? String).flatMap(Self.validHex)
        borderColour = (saved["border"] as? String).flatMap(Self.validHex)
        let top = saved["topLocation"] as? Double
        let bottom = saved["bottomLocation"] as? Double
        var ordered = false
        if let top, let bottom { ordered = (0...1).contains(top) && (top...1).contains(bottom) }
        topLocationOverride = ordered ? top : nil
        bottomLocationOverride = ordered ? bottom : nil
        smoothnessOverride = (saved["smoothness"] as? Double).flatMap {
            (0...1).contains($0) ? $0 : nil
        }
        showsShadow = saved["shadow"] as? Bool ?? true
        shadowColour = (saved["shadowColour"] as? String).flatMap(Self.validHex)
        shadowOffsetYOverride = (saved["shadowOffsetY"] as? Double).flatMap {
            Self.shadowOffsetYRange.contains($0) ? $0 : nil
        }
        shadowSigmaOverride = (saved["shadowSigma"] as? Double).flatMap {
            Self.shadowSigmaRange.contains($0) ? $0 : nil
        }
        shadowOpacityOverride = (saved["shadowOpacity"] as? Double).flatMap {
            (0...1).contains($0) ? $0 : nil
        }
    }

    /// How many videos have a look of their own.
    var looksCount: Int { looks.count }

    /// Stores the open video's look, dropping it when it is the plan's.
    private func saveLook() {
        guard !applyingLook, let movie else { return }
        var look: [String: Any] = [:]
        if !usesGradient { look["gradient"] = false }
        if let topColour { look["top"] = topColour }
        if let bottomColour { look["bottom"] = bottomColour }
        if let borderColour { look["border"] = borderColour }
        if let topLocationOverride { look["topLocation"] = topLocationOverride }
        if let bottomLocationOverride { look["bottomLocation"] = bottomLocationOverride }
        if let smoothnessOverride { look["smoothness"] = smoothnessOverride }
        if !showsShadow { look["shadow"] = false }
        if let shadowColour { look["shadowColour"] = shadowColour }
        if let shadowOffsetYOverride { look["shadowOffsetY"] = shadowOffsetYOverride }
        if let shadowSigmaOverride { look["shadowSigma"] = shadowSigmaOverride }
        if let shadowOpacityOverride { look["shadowOpacity"] = shadowOpacityOverride }
        looks[PlaybackResume.key(for: movie)] = look.isEmpty ? nil : look
        defaults?.set(looks, forKey: Self.looksKey)
    }

    /// The preset's style, drawn and exported instead of the plan's own; nil is the plan's.
    var presetStyle: MotionCaptionStyle? { preset?.style }

    /// Reads `movie`'s stored preset; a file the catalog no longer has is reported, not drawn.
    private func loadPreset(_ movie: URL?) {
        preset = nil
        guard let movie else { return }
        do {
            guard let stored = try SubtitlePresetStore.load(beside: movie) else { return }
            guard stored.resolved != nil else {
                issue = "登録されていない字幕プリセットです: \(stored.preset)"
                return
            }
            preset = stored
        } catch {
            issue = "字幕プリセットを読めません: \(error.localizedDescription)"
        }
    }

    /// Stores `preset` beside the open movie and draws it from now on. The video's own colour
    /// choices are dropped: the preset is what colours its captions.
    func apply(preset chosen: SubtitlePreset) {
        guard let movie else { return }
        do {
            let stored = SubtitlePresetSelection(chosen)
            try SubtitlePresetStore.save(stored, beside: movie)
            preset = stored
            clearLook()
            refresh()
        } catch {
            issue = "字幕プリセットを保存できません: \(error.localizedDescription)"
        }
    }

    /// Adds a preset the person made and applies it to the open movie.
    func addPreset(_ preset: SubtitlePreset) {
        UserSubtitlePresets.add(preset)
        apply(preset: preset)
    }

    /// Removes a preset the person added; the open movie falls back to the standard one. The
    /// defaults are a parameter so the app's own check deletes from a scratch suite, not the
    /// person's list (user, 2026-11-24).
    func removePreset(id: String, from defaults: UserDefaults = .standard) {
        UserSubtitlePresets.remove(id: id, from: defaults)
        if preset?.preset == id { clearPreset() }
    }

    /// The open movie draws the standard preset (style 20) again, as a video with no choice does.
    func clearPreset() {
        guard let movie else { return }
        try? FileManager.default.removeItem(at: SubtitlePresetStore.url(beside: movie))
        preset = nil
        refresh()
    }

    /// Forgets the open movie's own colour choices, so the preset's colours show.
    private func clearLook() {
        applyingLook = true
        defer { applyingLook = false }
        usesGradient = true
        topColour = nil
        bottomColour = nil
        borderColour = nil
        topLocationOverride = nil
        bottomLocationOverride = nil
        smoothnessOverride = nil
        showsShadow = true
        shadowColour = nil
        shadowOffsetYOverride = nil
        shadowSigmaOverride = nil
        shadowOpacityOverride = nil
        if let movie { looks[PlaybackResume.key(for: movie)] = nil }
        defaults?.set(looks, forKey: Self.looksKey)
    }

    /// Reads `movie`'s plan off the main actor; nil clears it (no movie, or its volume is gone).
    func open(_ movie: URL?) {
        watching?.cancel()
        self.movie = movie
        captions = nil
        issue = nil
        layout = .plan
        pendingBannerStyle = nil
        hiddenSpeakers = []
        applyLook(movie)
        loadPreset(movie)
        loadStandIn()
        loadLiveEdits()
        speakerNames = ["", "", ""]
        defaultSpeakerName = ""
        reload()
        if let movie { watch(movie) }
    }

    /// Reads the open movie's plan again, keeping what is shown until the new one is read: the
    /// file may change while the movie plays, and a bad new file must not take the captions away.
    func reload() {
        loading?.cancel()
        guard let movie else { return }
        let load = load
        loading = Task { [weak self] in
            let result: Result<DeliveryCaptions?, Error>
            do {
                result = .success(try await load(movie))
            } catch {
                result = .failure(error)
            }
            guard !Task.isCancelled, let self, self.movie == movie else { return }
            switch result {
            case .success(let captions):
                self.captions = captions
                savedTypeOn =
                    (try? CaptionEdits.decode(
                        Data(contentsOf: DeliveryCaptions.sibling(of: movie, CaptionEdits.suffix))))?
                    .typeOn
                pendingBannerStyle = nil
                issue = nil
                layout = captions?.layout ?? .plan
                seedSpeakers()
                refresh()
            case .failure(let error): issue = error.localizedDescription
            }
        }
    }

    /// Starts every caption of a row on the same left edge, clear of its speaker's icon
    /// (`replay.caption_rows`), then shows the rewritten plan. Any movie, at any time.
    func alignCaptions() {
        guard let movie, !aligningPlan else { return }
        aligningPlan = true
        let alignRows = alignRows
        Task { [weak self] in
            let result = await alignRows(movie)
            guard let self else { return }
            aligningPlan = false
            guard result.status == 0 else {
                issue =
                    result.output.isEmpty
                    ? "字幕の位置を整えられませんでした"
                    : result.output.trimmingCharacters(in: .whitespacesAndNewlines)
                return
            }
            guard self.movie == movie else { return }
            reload()
        }
    }

    /// The names the plan holds, until this video's own are typed over them.
    private func seedSpeakers() {
        guard speakerNames.allSatisfy({ $0.trimmingCharacters(in: .whitespaces).isEmpty })
        else { return }
        let names = speakers.map(\.name)
        speakerNames = (0..<3).map { $0 < names.count ? names[$0] : "" }
        if !names.contains(defaultSpeakerName) { defaultSpeakerName = names.last ?? "" }
    }

    /// The names that would be written: the non-empty lanes, in lane order.
    var typedSpeakerNames: [String] {
        speakerNames.map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }

    var canApplySpeakers: Bool {
        let names = typedSpeakerNames
        return !applyingSpeakers && names.count >= 2 && Set(names).count == names.count
            && names.contains(defaultSpeakerName)
    }

    /// Makes this video multi-speaker: the typed names become the plan's speaker table and every
    /// caption not yet separated goes to the default speaker, the rest of the look from the plan
    /// (`replay.caption_speakers`). A human separates the lines afterwards, one caption at a time.
    func applySpeakers() {
        guard let movie, canApplySpeakers else { return }
        let names = typedSpeakerNames
        let speaker = defaultSpeakerName
        applyingSpeakers = true
        let writeSpeakers = writeSpeakers
        Task { [weak self] in
            let result = await writeSpeakers(movie, names, speaker)
            guard let self else { return }
            applyingSpeakers = false
            guard result.status == 0 else {
                issue =
                    result.output.isEmpty
                    ? "話者を設定できませんでした"
                    : result.output.trimmingCharacters(in: .whitespacesAndNewlines)
                return
            }
            guard self.movie == movie else { return }
            speakerNames = ["", "", ""]
            reload()
        }
    }

    /// Reloads whenever the plan file changes; a file that went away (its volume unplugged, or
    /// mid-replace) leaves the captions as they are.
    private func watch(_ movie: URL) {
        let stamp = stamp
        let checkEvery = checkEvery
        watching = Task { [weak self] in
            var known = await Task.detached { stamp(movie) }.value
            while !Task.isCancelled {
                try? await Task.sleep(for: checkEvery)
                let now = await Task.detached { stamp(movie) }.value
                guard let self else { return }
                guard !Task.isCancelled, let now, now != known else { continue }
                known = now
                reload()
            }
        }
    }

    var isShown: Bool {
        get {
            guard let movie, let captions else { return false }
            return shownOverrides[PlaybackResume.key(for: movie)] ?? !captions.plan.burned
        }
        set {
            guard let movie else { return }
            shownOverrides[PlaybackResume.key(for: movie)] = newValue
            defaults?.set(shownOverrides, forKey: Self.shownKey)
        }
    }

    // Without a plan nothing is drawn; white only gives the hidden pickers a value.
    var top: String { topColour ?? captions?.plan.style.gradientTop ?? "#FFFFFF" }
    var bottom: String { bottomColour ?? captions?.plan.style.gradientBottom ?? "#FFFFFF" }
    var border: String { borderColour ?? captions?.plan.style.whiteBorderColor ?? "#FFFFFF" }

    // The plan's own stops and Motion's easing until changed.
    /// The top stop; set past the bottom one, it moves that along.
    var topLocation: Double {
        get { topLocationOverride ?? captions?.plan.style.topLocation ?? 0 }
        set {
            let stop = min(max(newValue, 0), 1)
            bottomLocationOverride = max(bottomLocation, stop)
            topLocationOverride = stop
        }
    }

    /// The bottom stop; set past the top one, it moves that along.
    var bottomLocation: Double {
        get { bottomLocationOverride ?? captions?.plan.style.bottomLocation ?? 1 }
        set {
            let stop = min(max(newValue, 0), 1)
            topLocationOverride = min(topLocation, stop)
            bottomLocationOverride = stop
        }
    }

    var smoothness: Double {
        get { smoothnessOverride ?? 1 }
        set { smoothnessOverride = min(max(newValue, 0), 1) }
    }

    /// The shadow's colour as shown; black until the video's own is chosen.
    var shadowColourValue: String { shadowColour ?? Self.defaultShadowColour }

    /// The shadow's distance below the glyphs in output pixels.
    var shadowOffsetY: Double {
        get {
            shadowOffsetYOverride ?? captions?.plan.style.shadowOffsetY ?? Self.defaultShadowOffsetY
        }
        set { shadowOffsetYOverride = Self.clamp(newValue, to: Self.shadowOffsetYRange) }
    }

    /// The shadow's Gaussian blur (standard deviation) in output pixels.
    var shadowSigma: Double {
        get { shadowSigmaOverride ?? captions?.plan.style.shadowSigma ?? Self.defaultShadowSigma }
        set { shadowSigmaOverride = Self.clamp(newValue, to: Self.shadowSigmaRange) }
    }

    /// The shadow's opacity, 0 (none) to 1.
    var shadowOpacity: Double {
        get {
            shadowOpacityOverride ?? captions?.plan.style.shadowOpacity ?? Self.defaultShadowOpacity
        }
        set { shadowOpacityOverride = Self.clamp(newValue, to: 0...1) }
    }

    /// The open video's look as the fill, shadow and speaker colours it draws.
    var look: SavedCaptionLook {
        SavedCaptionLook(
            usesGradient: usesGradient, top: topColour, bottom: bottomColour,
            border: borderColour, topLocation: topLocationOverride,
            bottomLocation: bottomLocationOverride, smoothness: smoothnessOverride,
            showsShadow: showsShadow, shadowColour: shadowColour,
            shadowOffsetY: shadowOffsetYOverride, shadowSigma: shadowSigmaOverride,
            shadowOpacity: shadowOpacityOverride)
    }

    /// The shadow the viewer draws and exports: nil keeps the plan's; opacity 0 hides it.
    var shadow: CaptionShadow? { look.shadow }

    nonisolated static func clamp(_ value: Double, to range: ClosedRange<Double>) -> Double {
        guard value.isFinite else { return range.lowerBound }
        return min(max(value, range.lowerBound), range.upperBound)
    }

    /// The viewer's fill; nil while untouched, so every title keeps its own style's look.
    var fill: CaptionFill? { look.fill(plan: captions?.plan) }

    /// Single colours for every speaker while グラデーション is off (version 2).
    /// Single colours for every speaker while グラデーション is off (version 2); a preset colours
    /// every speaker in its own colours, so a title and its speaker cannot disagree.
    var speakerFills: [String: CaptionFill] {
        if let ids = captions?.plan.speakers?.map(\.id), let chosen = preset?.resolved {
            return chosen.speakerFills(ids)
        }
        return look.speakerFills(plan: captions?.plan)
    }

    var overlaySettings: CaptionOverlaySettings {
        CaptionOverlaySettings(
            captions: captions, plan: placed, revision: revision, fill: fill,
            shadow: shadow, speakerFills: speakerFills, style: presetStyle,
            showsCaptions: isShown, underlay: underlay,
            safeZone: safeZone, iconless: iconless, spanIcons: spanIcons,
            standIn: previewImage ?? effectiveStandIn,
            standInSlot: previewImage != nil ? previewSlot : standInSlot,
            standInWindows: previewImage != nil ? [] : effectiveStandInWindows,
            standInHiddenCaptionWindows: previewImage != nil
                ? [] : effectiveStandInHiddenCaptionWindows,
            standInFadeSeconds: effectiveStandInFadeSeconds,
            countdown: countdown, countdownFrames: countdownFrames, countdownBox: countdownBox)
    }

    /// The image shown in the caption column while no caption is on screen.
    private(set) var standIn: CGImage?
    /// The clip range's registered image the player draws while the playhead is inside it: a
    /// preview of what the export writes, set by the export panel (user, 2026-11-22).
    private(set) var previewImage: CGImage?
    private(set) var previewSlot: CGRect?

    /// Shows a clip range's image where the export draws it, or clears it with nil. Only these two
    /// properties change: `overlaySettings` carries them to the player, so an image that animates
    /// on every playhead tick no longer re-places the captions, rebuilds their bitmaps and
    /// re-registers the overlay's time observer 10 times a second (user, 2026-12-02).
    func previewClipImage(_ image: CGImage?, slot: CGRect?) {
        guard previewImage !== image || previewSlot != slot else { return }
        previewImage = image
        previewSlot = slot
    }
    /// Where it may appear (the edits' windows), and the live countdown's images and frames.
    private(set) var standInWindows: [(start: Int, end: Int)] = []
    /// Per-video marshmallow card sidecar and image, when present beside the movie.
    private(set) var marshmallowSidecar: CaptionStandIn.MarshmallowSidecar?
    private(set) var marshmallowImage: CGImage?
    var marshmallowEnabled = false {
        didSet {
            guard marshmallowEnabled != oldValue else { return }
            persistMarshmallowSidecar()
            refresh()
        }
    }
    var marshmallowText = ""
    var marshmallowTextShare = 0.038
    var marshmallowSpacing = 1.9
    var marshmallowTextInset = 0.06
    private(set) var generatingMarshmallow = false
    var effectiveStandIn: CGImage? {
        if marshmallowEnabled, let marshmallowImage { return marshmallowImage }
        return marshmallowSidecar == nil ? standIn : nil
    }
    var effectiveStandInWindows: [(start: Int, end: Int)] {
        if marshmallowEnabled, let sidecar = marshmallowSidecar {
            return sidecar.intervals.map { ($0.startFrame, $0.endFrame) }
        }
        return standInWindows
    }
    var effectiveStandInHiddenCaptionWindows: [(start: Int, end: Int)] {
        guard marshmallowEnabled, let sidecar = marshmallowSidecar else { return [] }
        return sidecar.intervals.filter { $0.hidesCaptions ?? true }
            .map { ($0.startFrame, $0.endFrame) }
    }
    var effectiveStandInFadeSeconds: Double {
        marshmallowEnabled ? 0 : CaptionStandIn.fadeSeconds
    }
    private(set) var countdown: [CGImage] = []
    private(set) var countdownFrames: (start: Int, end: Int)?
    /// Where the edits' counted images go, in canvas pixels from the top left; nil centres them.
    private(set) var countdownBox: [Int]?

    /// Reads the live-only keys of the movie's caption edits (never burned into the movie).
    func loadLiveEdits() {
        guard let movie else {
            standInWindows = []
            countdown = []
            countdownFrames = nil
            countdownBox = nil
            return
        }
        let url = DeliveryCaptions.sibling(of: movie, CaptionEdits.suffix)
        guard let data = try? Data(contentsOf: url),
            let edits = try? CaptionEdits.decode(data)
        else {
            standInWindows = []
            countdown = []
            countdownFrames = nil
            countdownBox = nil
            return
        }
        standInWindows = (edits.standIn ?? []).map { ($0.startFrame, $0.endFrame) }
        let folder = movie.deletingLastPathComponent()
        countdown = (edits.countdown?.images ?? []).compactMap { name in
            CGImageSourceCreateWithURL(folder.appending(path: name) as CFURL, nil)
                .flatMap { CGImageSourceCreateImageAtIndex($0, 0, nil) }
        }
        countdownFrames = edits.countdown.map { ($0.startFrame, $0.endFrame) }
        countdownBox = edits.countdown?.box
    }

    var standInSlot: CGRect? {
        guard let plan = captions?.plan else { return nil }
        if marshmallowEnabled, let image = marshmallowImage {
            let defaultTop = Int((Self.defaultSafeZone.top * Double(plan.height) / 100).rounded())
            let safeLeft = plan.safeLeft ?? marshmallowSidecar?.safeLeft ?? 0
            let safeRight = plan.safeRight ?? marshmallowSidecar?.safeRight ?? 0
            let safeTop =
                plan.safeTop
                ?? (marshmallowSidecar?.safeTop).flatMap { $0 > 0 ? $0 : nil }
                ?? defaultTop
            return CaptionStandIn.topSafeZoneSlot(
                width: plan.width, height: plan.height,
                safeLeft: safeLeft, safeRight: safeRight, safeTop: safeTop,
                imageWidth: image.width, imageHeight: image.height)
        }
        return CaptionStandIn.slot(
            width: plan.width, height: plan.height, logoBox: plan.logo?.box)
    }

    func loadStandIn() {
        guard let movie else {
            standIn = nil
            marshmallowSidecar = nil
            marshmallowImage = nil
            marshmallowEnabled = false
            return
        }
        let url = CaptionStandIn.url(beside: movie)
        if FileManager.default.fileExists(atPath: url.path) {
            standIn = CGImageSourceCreateWithURL(url as CFURL, nil)
                .flatMap { CGImageSourceCreateImageAtIndex($0, 0, nil) }
        } else {
            standIn = nil
        }
        let sidecarURL = CaptionStandIn.marshmallowSidecarURL(beside: movie)
        if let data = try? Data(contentsOf: sidecarURL),
            let decoded = try? JSONDecoder().decode(
                CaptionStandIn.MarshmallowSidecar.self, from: data)
        {
            marshmallowSidecar = decoded
            marshmallowText = decoded.text ?? ""
            marshmallowTextShare = decoded.textShare ?? 0.038
            marshmallowSpacing = decoded.spacing ?? 1.9
            marshmallowTextInset = decoded.textInset ?? 0.06
            let cardURL = CaptionStandIn.marshmallowURL(beside: movie)
            marshmallowImage =
                CGImageSourceCreateWithURL(cardURL as CFURL, nil)
                .flatMap { CGImageSourceCreateImageAtIndex($0, 0, nil) } ?? standIn
            marshmallowEnabled = decoded.enabled ?? (marshmallowImage != nil)
        } else {
            marshmallowSidecar = nil
            marshmallowImage = nil
            marshmallowEnabled = false
        }
    }

    func updateMarshmallowIntervals(_ intervals: [CaptionStandIn.MarshmallowSidecar.Interval]) {
        guard var sidecar = marshmallowSidecar else { return }
        guard sidecar.intervals != intervals else { return }
        sidecar.intervals = intervals
        marshmallowSidecar = sidecar
        persistMarshmallowSidecar()
        refresh()
    }

    func persistMarshmallowSidecar() {
        guard let movie, var sidecar = marshmallowSidecar else { return }
        sidecar.enabled = marshmallowEnabled
        sidecar.text = marshmallowText
        sidecar.textShare = marshmallowTextShare
        sidecar.spacing = marshmallowSpacing
        sidecar.textInset = marshmallowTextInset
        marshmallowSidecar = sidecar
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        if let data = try? encoder.encode(sidecar) {
            try? data.write(
                to: CaptionStandIn.marshmallowSidecarURL(beside: movie), options: .atomic)
        }
    }

    /// Generates or regenerates the marshmallow card from a screenshot (OCR) or the edited text
    /// and layout settings, then reloads it live.
    func generateMarshmallow(
        screenshot: URL? = nil,
        intervals: [CaptionStandIn.MarshmallowSidecar.Interval]
    ) {
        guard let movie, !generatingMarshmallow, let checkout = BGMLibraryModel.checkout else {
            return
        }
        generatingMarshmallow = true
        let plan = captions?.plan
        let safeWidth = max(
            320,
            (plan?.width ?? 1080) - (plan?.safeLeft ?? 81) - (plan?.safeRight ?? 81))
        let text = marshmallowText
        let textShare = marshmallowTextShare
        let spacing = marshmallowSpacing
        let textInset = marshmallowTextInset
        let startSec = Double(intervals.first?.startFrame ?? 0) / Double(plan?.rate ?? 30)
        let endSec = Double(intervals.first?.endFrame ?? 600) / Double(plan?.rate ?? 30)
        Task { [weak self] in
            let workDir = checkout.appending(
                path: "edits/work/marshmallow", directoryHint: .isDirectory)
            try? FileManager.default.createDirectory(at: workDir, withIntermediateDirectories: true)
            var args = [
                "-B", "-m", "replay.marshmallow", "build", movie.path,
                "--start", String(startSec), "--end", String(max(startSec + 0.1, endSec)),
                "--width", String(safeWidth),
                "--text-share", String(textShare),
                "--spacing", String(spacing),
                "--text-inset", String(textInset),
            ]
            if let screenshot {
                args += ["--ocr", screenshot.path]
            } else {
                let textFile = workDir.appending(path: "viewer-edit.txt")
                try? Data(text.utf8).write(to: textFile, options: .atomic)
                args += ["--text", textFile.path]
            }
            let result = await BGMLibraryModel.run(
                checkout.appending(path: ".venv/bin/python"), args, in: checkout,
                environment: ["PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"])
            guard let self else { return }
            generatingMarshmallow = false
            guard result.status == 0 else {
                issue = result.output.trimmingCharacters(in: .whitespacesAndNewlines)
                return
            }
            loadStandIn()
            if !intervals.isEmpty {
                updateMarshmallowIntervals(intervals)
            }
            marshmallowEnabled = true
            refresh()
        }
    }

    /// Copies `image` beside the movie and shows it in caption gaps.
    func useStandIn(_ image: URL) {
        guard let movie else { return }
        do {
            let data = try Data(contentsOf: image)
            guard NSImage(data: data) != nil else {
                issue = "画像として読めません"
                return
            }
            try data.write(to: CaptionStandIn.url(beside: movie), options: .atomic)
            loadStandIn()
            refresh()
        } catch {
            issue = "字幕の代わりの画像を保存できません: \(error)"
        }
    }

    func clearStandIn() {
        guard let movie else { return }
        let url = CaptionStandIn.url(beside: movie)
        if FileManager.default.fileExists(atPath: url.path) {
            do {
                try FileManager.default.removeItem(at: url)
            } catch {
                issue = "字幕の代わりの画像を外せません: \(error)"
                return
            }
        }
        standIn = nil
        refresh()
    }

    /// The plan's speakers, and unassigned speech when it has any (version 2).
    var speakers: [CaptionSpeaker] { captions?.plan.speakers ?? [] }
    var hasUnassigned: Bool {
        !speakers.isEmpty && captions?.plan.titles.contains { $0.speaker == nil } == true
    }

    /// アイコン表示 has something to show: a nameplate or a speaker icon.
    var hasIcons: Bool {
        captions.map { $0.nameplate != nil || !$0.speakerIcons.isEmpty || $0.plan.banner != nil }
            ?? false
    }

    func isShowing(_ speaker: String) -> Bool { !hiddenSpeakers.contains(speaker) }

    func show(_ speaker: String, _ shown: Bool) {
        if shown { hiddenSpeakers.remove(speaker) } else { hiddenSpeakers.insert(speaker) }
    }

    /// Re-places the plan and redraws the icons after the plan, position, speakers or
    /// アイコン表示 changed; a failure is reported and draws nothing.
    func refresh() {
        revision += 1
        placed = nil
        underlay = nil
        iconless = nil
        spanIcons = []
        safeZone = nil
        placementIssue = nil
        guard let captions else { return }
        var plan = captions.plan
        if let pendingBannerStyle { plan.banner?.style = pendingBannerStyle }
        do {
            placed = try CaptionPlacement.resolve(
                plan: captions.plan, layout: layout, faces: captions.faces
            ).showing(hiding: hiddenSpeakers)
            let icons =
                showsNameplate
                ? try CaptionSpeakerIcons.bitmap(
                    plan, icons: captions.speakerIcons,
                    showing: Set(captions.speakerIcons.keys).subtracting(hiddenSpeakers)) : nil
            if showsNameplate {
                // The placed spans: icons move with their captions.
                spanIcons = try CaptionSpeakerIcons.spanIcons(
                    placed ?? plan, icons: captions.speakerIcons,
                    showing: Set(captions.speakerIcons.keys).subtracting(hiddenSpeakers))
            }
            underlay = try CaptionUnderlay.bitmap(
                nameplate: showsNameplate ? captions.nameplate : nil, icons: icons,
                width: captions.plan.width, height: captions.plan.height
            ).map(CaptionUnderlayImage.init)
            if showsNameplate, plan.iconsHidden != nil {
                iconless = try CaptionUnderlay.bitmap(
                    nameplate: captions.nameplate,
                    icons: try CaptionSpeakerIcons.bitmap(
                        plan, icons: captions.speakerIcons, showing: []),
                    width: captions.plan.width, height: captions.plan.height
                ).map(CaptionUnderlayImage.init)
            }
            // The placed plan's margins, so a changed setting moves the bands at once.
            // The default guides too, where the movie's edits have none.
            safeZone =
                try showsSafeZone
                ? placed.flatMap { plan in
                    var plan = plan
                    if plan.safeLeft != nil, let safe = safePercents {
                        plan.safeTop = Int((safe.top * Double(plan.height) / 100).rounded())
                        plan.safeBottom = Int((safe.bottom * Double(plan.height) / 100).rounded())
                    }
                    return CaptionUnderlay.bitmap(
                        nameplate: nil, icons: nil, width: plan.width, height: plan.height,
                        extra: CaptionUnderlay.safeBands(plan))
                }.map(CaptionUnderlayImage.init) : nil
        } catch {
            placementIssue = "字幕を配置できません: \(error)"
        }
    }

    /// The open video's text logo style as drawn now; nil without a text logo.
    var bannerStyle: MotionCaptionStyle? { pendingBannerStyle ?? captions?.plan.banner?.style }

    /// Changes one key of the text logo's style (a plan style key): drawn at once and saved in
    /// the movie's caption edits. A change that leaves no valid style is ignored.
    func setBannerStyle(_ key: String, _ value: Any) { setBannerStyle([key: value]) }

    /// Several keys of the text logo's style at once (outlines that must stay nested).
    func setBannerStyle(_ changes: [String: Any]) { changeBanner { $0.replacing(changes) } }

    /// The text logo's face grown to `weight` pixels, its outlines moved with it (太さ).
    func setBannerWeight(_ weight: Double) { changeBanner { $0.weighted(weight) } }

    private func changeBanner(_ change: (MotionCaptionStyle) -> MotionCaptionStyle?) {
        guard let movie, let current = bannerStyle, let style = change(current) else { return }
        pendingBannerStyle = style
        refresh()
        do {
            var edits = try CaptionEdits.load(beside: movie)
            guard edits.banner != nil else {
                throw CaptionRenderError.invalid("No text logo to save")
            }
            edits.banner?.style = style
            try edits.store(beside: movie)
        } catch {
            issue = "文字ロゴを保存できません: \(error)"
        }
    }

    /// Shows the text's side margins as bands over the movie and its captions (never exported);
    /// hidden, the captions still keep out of them. On by default for a movie with captions
    /// (user, 2026-11-13, as in Transcribe Captions) and saved per movie.
    var showsSafeZone: Bool {
        get {
            guard let movie, captions != nil else { return false }
            return safeZoneOverrides[PlaybackResume.key(for: movie)] ?? true
        }
        set {
            guard let movie else { return }
            safeZoneOverrides[PlaybackResume.key(for: movie)] = newValue
            defaults?.set(safeZoneOverrides, forKey: Self.safeZoneKey)
            refresh()
        }
    }

    struct SafePercents: Equatable {
        var left: Double
        var right: Double
        var top: Double
        var bottom: Double
    }

    /// Whether moving one side's margin moves the other with it; saved for every movie.
    var linksSafeSides: Bool {
        didSet { defaults?.set(linksSafeSides, forKey: Self.safeLinkedKey) }
    }

    /// The open plan's side margins in percent of its width and its top and bottom guides in
    /// percent of its height (after the caption edits; the default guides where it has none).
    var safePercents: SafePercents? {
        guard let plan = captions?.plan, let left = plan.safeLeft, let right = plan.safeRight
        else { return nil }
        let (width, height) = (Double(plan.width), Double(plan.height))
        return SafePercents(
            left: Double(left) * 100 / width, right: Double(right) * 100 / width,
            top: plan.safeTop.map { Double($0) * 100 / height } ?? Self.defaultSafeZone.top,
            bottom: plan.safeBottom.map { Double($0) * 100 / height }
                ?? Self.defaultSafeZone.bottom)
    }

    /// Saves the margins in the movie's caption edits (`CaptionEdits`), checked against its
    /// plan, and reads the captions again.
    func setSafeZone(_ safe: SafePercents) {
        guard let movie else { return }
        do {
            var edits = try CaptionEdits.load(beside: movie)
            let limit = 0...CaptionEdits.safeZoneLimit
            edits.safeLeftPercent = CaptionsModel.clamp(safe.left, to: limit)
            edits.safeRightPercent = CaptionsModel.clamp(safe.right, to: limit)
            edits.safeTopPercent = CaptionsModel.clamp(safe.top, to: limit)
            edits.safeBottomPercent = CaptionsModel.clamp(safe.bottom, to: limit)
            let plan = try CaptionPlan.decode(
                Data(contentsOf: DeliveryCaptions.planURL(for: movie)))
            _ = try CaptionEdits.decode(edits.encoded()).applied(to: plan)
            try edits.store(beside: movie)
            reload()
        } catch {
            issue = "セーフゾーンを保存できません: \(error)"
        }
    }

    /// The movie's 字幕アニメーション as saved in its caption edits, read with the captions.
    var savedTypeOn: Bool?

    /// Whether the captions type on: as saved, else whether the plan's own onsets do.
    var typesOn: Bool {
        savedTypeOn
            ?? captions?.plan.titles.contains { Set($0.graphemeFrames).count > 1 } ?? false
    }

    /// Saves 字幕アニメーション in the movie's caption edits and reads the captions again.
    func setTypeOn(_ on: Bool) {
        guard let movie else { return }
        do {
            var edits = try CaptionEdits.load(beside: movie)
            edits.typeOn = on
            try edits.store(beside: movie)
            savedTypeOn = on
            reload()
        } catch {
            issue = "字幕アニメーションを保存できません: \(error)"
        }
    }

    /// 顔の上 needs the movie's face track.
    var hasFaces: Bool { captions?.faces != nil }

    /// Moves the captions to `mode` and saves it beside the movie.
    func place(_ mode: CaptionLayout.Mode) { save(layout.overriding(mode: mode)) }

    /// Shifts the captions by canvas pixels (+y down) and saves it.
    func nudge(x: Double = 0, y: Double = 0) {
        save(
            layout.overriding(
                offsetX: (layout.offsetX ?? 0) + x, offsetY: (layout.offsetY ?? 0) + y))
    }

    func setOffset(x: Double? = nil, y: Double? = nil) {
        save(layout.overriding(offsetX: x, offsetY: y))
    }

    /// The plan's own positions again, without offsets (each speaker's own stay).
    func resetPosition() {
        save(
            CaptionLayout(
                mode: .plan, margin: layout.margin, faceGap: layout.faceGap,
                minScore: layout.minScore, maxDrift: layout.maxDrift, speakers: layout.speakers))
    }

    /// A speaker's own position, nil when it follows the whole layout.
    func speakerOptions(_ speaker: String) -> CaptionLayout.SpeakerOptions? {
        layout.speakers?[speaker]
    }

    /// Gives a speaker its own kind of position; nil follows the whole layout again.
    func place(_ speaker: String, _ mode: CaptionLayout.Mode?) {
        update(speaker) {
            CaptionLayout.SpeakerOptions(
                mode: mode, offsetX: $0?.offsetX, offsetY: $0?.offsetY, margin: $0?.margin,
                faceGap: $0?.faceGap, minScore: $0?.minScore, maxDrift: $0?.maxDrift)
        }
    }

    func setOffset(_ speaker: String, x: Double? = nil, y: Double? = nil) {
        update(speaker) {
            CaptionLayout.SpeakerOptions(
                mode: $0?.mode, offsetX: x ?? $0?.offsetX, offsetY: y ?? $0?.offsetY,
                margin: $0?.margin, faceGap: $0?.faceGap, minScore: $0?.minScore,
                maxDrift: $0?.maxDrift)
        }
    }

    /// The speaker follows the whole layout's kind and offsets again.
    func resetPosition(_ speaker: String) {
        update(speaker) {
            CaptionLayout.SpeakerOptions(
                margin: $0?.margin, faceGap: $0?.faceGap, minScore: $0?.minScore,
                maxDrift: $0?.maxDrift)
        }
    }

    /// The layout with one speaker's options changed; a speaker left with none is removed,
    /// and a layout left without speakers is version 1 again.
    private func update(
        _ speaker: String,
        _ change: (CaptionLayout.SpeakerOptions?) -> CaptionLayout.SpeakerOptions
    ) {
        var speakers = layout.speakers ?? [:]
        let options = change(speakers[speaker])
        speakers[speaker] = options == CaptionLayout.SpeakerOptions() ? nil : options
        save(
            CaptionLayout(
                mode: layout.mode, offsetX: layout.offsetX, offsetY: layout.offsetY,
                margin: layout.margin, faceGap: layout.faceGap, minScore: layout.minScore,
                maxDrift: layout.maxDrift, speakers: speakers.isEmpty ? nil : speakers))
    }

    private func save(_ wanted: CaptionLayout) {
        guard let movie, captions != nil else { return }
        do {
            try CaptionLayoutFile.write(wanted, movie: movie)
            layout = wanted
            refresh()
        } catch {
            issue = "字幕位置を保存できません: \(error.localizedDescription)"
        }
    }

    /// A drawing failure of the open plan, shown beside the caption controls.
    func report(_ issue: String) { self.issue = issue }

    /// The plan's look again for the open video (whether captions show stays as chosen).
    func reset() {
        showsNameplate = true
        usesGradient = true
        topColour = nil
        bottomColour = nil
        borderColour = nil
        topLocationOverride = nil
        bottomLocationOverride = nil
        smoothnessOverride = nil
        showsShadow = true
        shadowColour = nil
        shadowOffsetYOverride = nil
        shadowSigmaOverride = nil
        shadowOpacityOverride = nil
    }

    /// `#RRGGBB` of `colour` in sRGB, which the colour picker shows.
    static func hex(_ colour: NSColor) -> String? {
        guard let rgb = colour.usingColorSpace(.sRGB) else { return nil }
        let channels = [rgb.redComponent, rgb.greenComponent, rgb.blueComponent].map {
            Int((min(max($0, 0), 1) * 255).rounded())
        }
        return "#" + channels.map { String(format: "%02X", $0) }.joined()
    }

    /// The sRGB colour of a `#RRGGBB` string; nil for anything else.
    nonisolated static func colour(_ hex: String) -> NSColor? {
        guard hex.utf8.count == 7, hex.hasPrefix("#"),
            let value = UInt32(hex.dropFirst(), radix: 16)
        else { return nil }
        let channel = { (shift: UInt32) in CGFloat((value >> shift) & 0xFF) / 255 }
        return NSColor(srgbRed: channel(16), green: channel(8), blue: channel(0), alpha: 1)
    }

    nonisolated static func validHex(_ text: String) -> String? { colour(text) == nil ? nil : text }

    /// A typed colour code as `#RRGGBB`: any case, with or without `#`, spaces around ignored.
    nonisolated static func typedHex(_ text: String) -> String? {
        let digits = text.trimmingCharacters(in: .whitespaces).uppercased()
        return validHex(digits.hasPrefix("#") ? digits : "#" + digits)
    }
}
