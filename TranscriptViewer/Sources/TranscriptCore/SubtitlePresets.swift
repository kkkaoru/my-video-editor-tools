import CaptionRender
import Foundation

/// A registered subtitle preset: the caption style (font, weight, outline widths, gradient stops,
/// motion) and the colours it draws with (the face gradient or one flat colour, and the shadow).
/// `kind` tells a style that carries its own colours from a colour set and from a combination of
/// the two (user, 2026-11-23).
public struct SubtitlePreset: Identifiable, Equatable, Sendable, Codable {
    public enum Kind: String, CaseIterable, Sendable, Codable {
        case style, colours, combination

        public var label: String {
            switch self {
            case .style: "スタイル"
            case .colours: "配色"
            case .combination: "組み合わせ"
            }
        }
    }

    public let id: String
    public let name: String
    public let kind: Kind
    /// Geometry and motion: the values a plan's `style` carries, less its colours.
    public let style: MotionCaptionStyle
    public let colours: SubtitleColours

    /// The plan style this preset draws: `style` with the preset's face and shadow values, so a
    /// written plan and the viewer cannot disagree about colour.
    public var appliedStyle: MotionCaptionStyle {
        MotionCaptionStyle(
            fontName: style.fontName, fontSize: style.fontSize, faceGrow: style.faceGrow,
            keyline: style.keyline, whiteBorder: style.whiteBorder, rim: style.rim,
            shadowOpacity: colours.shadowOpacity, shadowOffsetY: colours.shadowOffsetY,
            shadowSigma: colours.shadowSigma, gradientTop: colours.top,
            gradientBottom: colours.bottom, topLocation: style.topLocation,
            bottomLocation: style.bottomLocation, outputGamma: style.outputGamma)
    }

    /// The fill every one of `ids` (a plan's speakers) draws while this preset is in effect, so a
    /// title and its speaker's icon cannot disagree about colour.
    public func speakerFills(_ ids: [String]) -> [String: CaptionFill] {
        let fill = CaptionFill(
            top: colours.top, bottom: colours.bottom, gradient: colours.gradient)
        return Dictionary(uniqueKeysWithValues: ids.map { ($0, fill) })
    }

    /// The shadow this preset draws.
    public var appliedShadow: CaptionShadow {
        CaptionShadow(
            colour: colours.shadow, offsetY: colours.shadowOffsetY,
            sigma: colours.shadowSigma, opacity: colours.shadowOpacity)
    }
}

/// The colours a preset draws with: the face gradient's two colours (the same colour twice while
/// `gradient` is off) and the shadow. sRGB intent in the units
/// `replay.caption_style_defaults` documents; the white band and black rim stay style 20's,
/// because a caption plan has no key for them.
public struct SubtitleColours: Codable, Equatable, Sendable {
    public var gradient = true
    public var top: String
    public var bottom: String
    public var shadow: String = "#000000"
    public var shadowOpacity: Double
    public var shadowOffsetY: Double
    public var shadowSigma: Double
}

/// The presets registered with the viewer: style entries that carry their own colours, colour
/// sets, and combinations of a style with another colour set. Values are style 20's geometry at
/// its 1920-pixel reference font size, scaled as the preset says.
public enum SubtitlePresets {
    public static let defaultID = "style20"
    /// The presets the viewer ships with.
    public static let builtin: [SubtitlePreset] = styles + colourSets + combinations
    /// Everything a person can choose: the shipped presets and the ones they added.
    public static var all: [SubtitlePreset] { builtin + UserSubtitlePresets.presets() }

    public static func preset(_ id: String) -> SubtitlePreset? { all.first { $0.id == id } }

    public static func entries(of kind: SubtitlePreset.Kind) -> [SubtitlePreset] {
        all.filter { $0.kind == kind }
    }

    /// The preset in effect when a video names none: style 20's own.
    public static var standard: SubtitlePreset { preset(defaultID) ?? builtin[0] }

    // MARK: - Geometry

    /// Style 20's geometry at `fontSize`, with its outlines scaled to the same reference.
    static func geometry(
        fontSize: Double = 88, keyline: Double = 1.443, whiteBorder: Double = 10.08,
        rim: Double = 13.08, topLocation: Double = 0.2688, bottomLocation: Double = 0.3944
    ) -> MotionCaptionStyle {
        MotionCaptionStyle(
            fontName: "NotoSansJP-Thin_Bold", fontSize: fontSize, faceGrow: 0.3,
            keyline: keyline, whiteBorder: whiteBorder, rim: rim, shadowOpacity: 0.7,
            shadowOffsetY: 16, shadowSigma: 5.66, gradientTop: "#97D8F7",
            gradientBottom: "#2FB0EE", topLocation: topLocation,
            bottomLocation: bottomLocation, outputGamma: 1.961)
    }

    // MARK: - Colours

    static let sky = SubtitleColours(
        top: "#97D8F7", bottom: "#2FB0EE", shadowOpacity: 0.7, shadowOffsetY: 16, shadowSigma: 5.66)
    static let sunset = SubtitleColours(
        top: "#FFD9A0", bottom: "#FF6B3D", shadowOpacity: 0.7, shadowOffsetY: 16, shadowSigma: 5.66)
    static let mint = SubtitleColours(
        top: "#C8FFE9", bottom: "#1FC08A", shadowOpacity: 0.7, shadowOffsetY: 16, shadowSigma: 5.66)
    static let rose = SubtitleColours(
        top: "#FFD1E3", bottom: "#E8368F", shadowOpacity: 0.7, shadowOffsetY: 16, shadowSigma: 5.66)
    static let gold = SubtitleColours(
        top: "#FFF3B0", bottom: "#E0A400", shadowOpacity: 0.75, shadowOffsetY: 16, shadowSigma: 5.66
    )
    static let mono = SubtitleColours(
        gradient: false, top: "#FFFFFF", bottom: "#FFFFFF", shadowOpacity: 0.85,
        shadowOffsetY: 18, shadowSigma: 6)

    // MARK: - Entries

    /// A style with its own colours: the geometry differs from style 20's.
    static let styles: [SubtitlePreset] = [
        SubtitlePreset(
            id: "style20", name: "標準（スタイル20）", kind: .style,
            style: geometry(), colours: sky),
        SubtitlePreset(
            id: "large", name: "大きめ", kind: .style,
            style: geometry(fontSize: 100, keyline: 1.64, whiteBorder: 11.4, rim: 14.8),
            colours: sky),
        SubtitlePreset(
            id: "compact", name: "小さめ", kind: .style,
            style: geometry(
                fontSize: 76, keyline: 1.25, whiteBorder: 8.7, rim: 11.3),
            colours: sky),
        SubtitlePreset(
            id: "wide", name: "太フチ", kind: .style,
            style: geometry(whiteBorder: 13.5, rim: 18), colours: sky),
        SubtitlePreset(
            id: "slim", name: "細フチ", kind: .style,
            style: geometry(keyline: 1, whiteBorder: 7, rim: 9), colours: sky),
        SubtitlePreset(
            id: "punch", name: "濃いグラデーション", kind: .style,
            style: geometry(topLocation: 0.22, bottomLocation: 0.34), colours: sky),
    ]

    /// Style 20's geometry in another palette.
    static let colourSets: [SubtitlePreset] = [
        SubtitlePreset(id: "sky", name: "空色", kind: .colours, style: geometry(), colours: sky),
        SubtitlePreset(
            id: "sunset", name: "夕焼け", kind: .colours, style: geometry(),
            colours: sunset),
        SubtitlePreset(
            id: "mint", name: "ミント", kind: .colours, style: geometry(),
            colours: mint),
        SubtitlePreset(
            id: "rose", name: "ローズ", kind: .colours, style: geometry(),
            colours: rose),
        SubtitlePreset(
            id: "gold", name: "ゴールド", kind: .colours, style: geometry(),
            colours: gold),
        SubtitlePreset(
            id: "mono", name: "モノクロ", kind: .colours, style: geometry(),
            colours: mono),
    ]

    /// A style paired with a colour set other than its own.
    static let combinations: [SubtitlePreset] = [
        SubtitlePreset(
            id: "large-sunset", name: "大きめ×夕焼け", kind: .combination,
            style: geometry(fontSize: 100, keyline: 1.64, whiteBorder: 11.4, rim: 14.8),
            colours: sunset),
        SubtitlePreset(
            id: "large-mint", name: "大きめ×ミント", kind: .combination,
            style: geometry(fontSize: 100, keyline: 1.64, whiteBorder: 11.4, rim: 14.8),
            colours: mint),
        SubtitlePreset(
            id: "wide-gold", name: "太フチ×ゴールド", kind: .combination,
            style: geometry(whiteBorder: 13.5, rim: 18), colours: gold),
        SubtitlePreset(
            id: "slim-mint", name: "細フチ×ミント", kind: .combination,
            style: geometry(keyline: 1, whiteBorder: 7, rim: 9), colours: mint),
        SubtitlePreset(
            id: "compact-rose", name: "小さめ×ローズ", kind: .combination,
            style: geometry(fontSize: 76, keyline: 1.25, whiteBorder: 8.7, rim: 11.3),
            colours: rose),
        SubtitlePreset(
            id: "punch-mono", name: "濃い×モノクロ", kind: .combination,
            style: geometry(topLocation: 0.22, bottomLocation: 0.34), colours: mono),
    ]
}

/// The presets a person added in the viewer, kept in the app's defaults: a few kilobytes of
/// numbers, with no file of their own to lose (user, 2026-11-24).
public enum UserSubtitlePresets {
    public static let defaultsKey = "subtitle-presets.custom"

    /// The presets stored in `defaults`, oldest first.
    public static func presets(from defaults: UserDefaults = .standard) -> [SubtitlePreset] {
        guard let data = defaults.data(forKey: defaultsKey) else { return [] }
        return (try? JSONDecoder().decode([SubtitlePreset].self, from: data)) ?? []
    }

    /// Adds `preset` unless its id is already registered, and stores the list.
    public static func add(_ preset: SubtitlePreset, to defaults: UserDefaults = .standard) {
        var list = presets(from: defaults)
        guard !list.contains(where: { $0.id == preset.id }),
            !SubtitlePresets.builtin.contains(where: { $0.id == preset.id })
        else { return }
        list.append(preset)
        store(list, in: defaults)
    }

    /// Whether a person can delete `id`: a shipped preset stays, an added one goes. The 字幕
    /// window's menu and swipe both ask this, so they cannot disagree (user, 2026-11-24).
    public static func isRemovable(_ id: String, from defaults: UserDefaults = .standard) -> Bool {
        !SubtitlePresets.builtin.contains { $0.id == id }
            && presets(from: defaults).contains { $0.id == id }
    }

    /// Removes the preset `id`; a shipped preset is left alone.
    public static func remove(id: String, from defaults: UserDefaults = .standard) {
        let list = presets(from: defaults).filter { $0.id != id }
        store(list, in: defaults)
    }

    static func store(_ presets: [SubtitlePreset], in defaults: UserDefaults) {
        guard let data = try? JSONEncoder().encode(presets) else { return }
        defaults.set(data, forKey: defaultsKey)
    }

    /// The id a new preset gets: its name's stable slug plus a counter, so two presets of the
    /// same name stay apart.
    public static func identifier(for name: String, in list: [SubtitlePreset]) -> String {
        let slug =
            name.lowercased()
            .map { $0.isLetter || $0.isNumber ? String($0) : "-" }
            .joined()
            .split(separator: "-").joined(separator: "-")
        let base = slug.isEmpty ? "custom" : "custom-\(slug)"
        var id = base
        var counter = 2
        while list.contains(where: { $0.id == id }) {
            id = "\(base)-\(counter)"
            counter += 1
        }
        return id
    }
}

/// The values a person adjusts while adding a preset, and the preset they draw: the sample
/// redraws from `preset(id:name:)` as a slider moves, so the look is verified while it is made
/// (user, 2026-11-24).
public struct SubtitlePresetDraft: Equatable, Sendable {
    public var name = "新しいプリセット"
    public var fontSize = 88.0
    public var keyline = 1.443
    public var whiteBorder = 10.08
    public var rim = 13.08
    public var gradient = true
    public var top = "#97D8F7"
    public var bottom = "#2FB0EE"
    public var shadowOpacity = 0.7
    public var shadowOffsetY = 16.0
    public var shadowSigma = 5.66

    public init() {}

    /// A draft starting from an existing preset, so a shipped look can be copied and nudged.
    public init(_ preset: SubtitlePreset) {
        name = "\(preset.name)のコピー"
        fontSize = preset.style.fontSize
        keyline = preset.style.keyline
        whiteBorder = preset.style.whiteBorder
        rim = preset.style.rim
        gradient = preset.colours.gradient
        top = preset.colours.top
        bottom = preset.colours.bottom
        shadowOpacity = preset.colours.shadowOpacity
        shadowOffsetY = preset.colours.shadowOffsetY
        shadowSigma = preset.colours.shadowSigma
    }

    /// The preset these values draw right now.
    public func preset(id: String) -> SubtitlePreset {
        SubtitlePreset(
            id: id, name: name, kind: .style,
            style: SubtitlePresets.geometry(
                fontSize: fontSize, keyline: keyline, whiteBorder: whiteBorder, rim: rim),
            colours: SubtitleColours(
                gradient: gradient, top: top, bottom: bottom, shadowOpacity: shadowOpacity,
                shadowOffsetY: shadowOffsetY, shadowSigma: shadowSigma))
    }
}

/// A video's chosen preset, stored beside its movie as `<stem>.subtitle-preset.json`: the preset's
/// id, name, resolved plan style and colours. The style document is exactly what a caption plan's
/// `style` carries, so `replay.caption_plan` reads the same values the viewer draws without a
/// second copy of the catalog.
public struct SubtitlePresetSelection: Codable, Equatable, Sendable {
    public static let version = 1
    public static let suffix = ".subtitle-preset.json"

    public let version: Int
    public let preset: String
    public let name: String
    public let style: MotionCaptionStyle
    public let colours: SubtitleColours

    public init(_ preset: SubtitlePreset) {
        version = Self.version
        self.preset = preset.id
        name = preset.name
        style = preset.appliedStyle
        colours = preset.colours
    }

    /// The registered preset this selection names, nil when the catalog no longer has it.
    public var resolved: SubtitlePreset? { SubtitlePresets.preset(preset) }
}

/// Reads and writes a movie's `<stem>.subtitle-preset.json`.
public enum SubtitlePresetStore {
    public static func url(beside movie: URL) -> URL {
        movie.deletingPathExtension()
            .appendingPathExtension(String(SubtitlePresetSelection.suffix.dropFirst()))
    }

    /// The selection stored beside `movie`; nil when it has none.
    public static func load(beside movie: URL) throws -> SubtitlePresetSelection? {
        let url = url(beside: movie)
        guard FileManager.default.fileExists(atPath: url.path(percentEncoded: false)) else {
            return nil
        }
        let data = try Data(contentsOf: url)
        let selection = try JSONDecoder().decode(SubtitlePresetSelection.self, from: data)
        guard selection.version == SubtitlePresetSelection.version else {
            throw CocoaError(.fileReadCorruptFile)
        }
        return selection
    }

    /// Stores `selection` beside `movie`, atomically, so a half-written file is never read.
    public static func save(_ selection: SubtitlePresetSelection, beside movie: URL) throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        try encoder.encode(selection).write(to: url(beside: movie), options: .atomic)
    }
}
