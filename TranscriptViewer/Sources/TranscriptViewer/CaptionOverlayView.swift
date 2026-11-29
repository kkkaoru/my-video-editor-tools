import AVKit
import AppKit
import CaptionRender
import QuartzCore
import TranscriptCore

/// What the player draws over the movie: the placed plan's captions over the nameplate and
/// speaker icons, when shown, and the safe zone's bands over them all.
struct CaptionOverlaySettings {
    var captions: DeliveryCaptions?
    /// `captions`' plan placed by its layout, without hidden speakers (as exported).
    var plan: CaptionPlan?
    /// Changes whenever `plan` or `underlay` is rebuilt.
    var revision = 0
    var fill: CaptionFill?
    var shadow: CaptionShadow? = nil
    var speakerFills: [String: CaptionFill] = [:]
    /// The video's registered subtitle preset, drawn instead of the plan's own style; nil keeps
    /// the plan's (style 20).
    var style: MotionCaptionStyle? = nil
    var showsCaptions = false
    var underlay: CaptionUnderlayImage?
    var safeZone: CaptionUnderlayImage? = nil
    /// Drawn instead of `underlay` on the plan's `iconsHidden` frames: without speaker icons.
    var iconless: CaptionUnderlayImage? = nil
    /// Speaker icons drawn with the captions on their own frames (the plan's `iconSpans`).
    var spanIcons: [CaptionSpanIcon] = []
    /// Shown in the caption column while no caption is on screen, inside these windows.
    var standIn: CGImage?
    var standInSlot: CGRect?
    var standInWindows: [(start: Int, end: Int)] = []
    /// Windows where caption titles are hidden while the stand-in is shown.
    var standInHiddenCaptionWindows: [(start: Int, end: Int)] = []
    /// Cross-fade duration for the stand-in (0 shows immediately on the interval's first frame).
    var standInFadeSeconds: Double = CaptionStandIn.fadeSeconds
    /// The 3-2-1 countdown drawn over its frames; never burned into the movie.
    var countdown: [CGImage] = []
    var countdownFrames: (start: Int, end: Int)?
    /// The edits' own box for them (canvas pixels, top left); nil centres each image.
    var countdownBox: [Int]? = nil
}

/// The live style-20 captions over `AVPlayerView`'s video, below its controls: one layer per
/// visible caption bitmap, placed on the displayed video rect and redrawn only when the set
/// of bitmaps changes. It never takes mouse events.
@MainActor
final class CaptionOverlayView: NSView {
    /// Receives a drawing failure (the captions are then hidden).
    var report: (String) -> Void = { _ in }
    private(set) var settings = CaptionOverlaySettings()
    private var overlay: CaptionOverlay?
    /// The drawn layers and their canvas rects, in drawing order (nameplate first).
    private(set) var placed: [(layer: CALayer, rect: CGRect)] = []
    private(set) var images: [CGImage] = []
    private weak var player: AVPlayer?
    private var timeObserver: Any?
    /// The media time the last observer tick delivered. `apply` draws from this rather than asking
    /// the player: `currentTime()` takes the item's timebase lock, which playback work holds long
    /// enough to freeze the window mid-layout (user, 2026-11-28).
    private var lastSeconds: Double = 0

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        autoresizingMask = [.width, .height]
    }

    required init?(coder: NSCoder) { nil }

    override func hitTest(_: NSPoint) -> NSView? { nil }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        place()
    }

    /// Applies `settings` for `player`, rebuilding the renderer only when the plan, fill, shadow
    /// or position or shown speakers changed.
    func apply(_ settings: CaptionOverlaySettings, player: AVPlayer) {
        let replaced =
            settings.captions !== self.settings.captions
            || settings.revision != self.settings.revision || settings.fill != self.settings.fill
            || settings.shadow != self.settings.shadow
            || settings.speakerFills != self.settings.speakerFills
            || settings.style != self.settings.style
        self.settings = settings
        if replaced || self.player !== player { stopObserving() }
        if replaced {
            overlay = nil
            do {
                // Already placed: no layout, so hiding a speaker moves no other caption.
                overlay = try settings.plan.map {
                    var made = try CaptionOverlay(
                        plan: $0, style: settings.style, fill: settings.fill,
                        shadow: settings.shadow, speakerFills: settings.speakerFills)
                    made.spanIcons = settings.spanIcons
                    return made
                }
            } catch {
                report("字幕を描けません: \(error)")
            }
        }
        guard let rate = settings.plan?.rate, settings.showsCaptions, overlay != nil else {
            stopObserving()
            show([])
            return
        }
        self.player = player
        if timeObserver == nil {
            // Media time: once per movie frame at any speed, and on every seek.
            timeObserver = player.addPeriodicTimeObserver(
                forInterval: CMTime(value: 1, timescale: CMTimeScale(rate)), queue: .main
            ) { [weak self] time in
                MainActor.assumeIsolated {
                    self?.lastSeconds = time.seconds
                    self?.draw(atSeconds: time.seconds)
                }
            }
        }
        draw(atSeconds: lastSeconds)
    }

    func stopObserving() {
        if let timeObserver { player?.removeTimeObserver(timeObserver) }
        timeObserver = nil
    }

    func draw(atSeconds seconds: Double) {
        guard settings.showsCaptions, var overlay, let plan = settings.plan else { return }
        let frame = CaptionGeometry.frame(atSeconds: seconds, rate: plan.rate)
        let hidesTitles =
            settings.standIn != nil
            && settings.standInHiddenCaptionWindows.contains {
                frame >= $0.start && frame < $0.end
            }
        let layers: [CaptionLayer]
        do {
            layers = hidesTitles ? [] : try overlay.layers(at: frame)
        } catch {
            self.overlay = nil
            show([])
            report("字幕を描けません: \(error)")
            return
        }
        self.overlay = overlay
        let canvas = CGRect(x: 0, y: 0, width: plan.width, height: plan.height)
        let layer = plan.showsIcons(at: frame) ? settings.underlay : settings.iconless
        let under = layer.map { [($0.image, canvas)] } ?? []
        let over = settings.safeZone.map { [($0.image, canvas)] } ?? []
        show(under + layers.map { ($0.image, $0.rect) } + over)
        // The stand-in is the caption column's backdrop: shown for its whole window and drawn
        // under the captions. Hiding it whenever a caption appeared made it blink through a
        // talking stretch, in the viewer and in the burned export (user, 2026-11-18).
        let inWindow =
            settings.standInWindows.isEmpty
            || settings.standInWindows.contains { (frame >= $0.start && frame < $0.end) }
        updateStandIn(showing: inWindow, image: settings.standIn, slot: settings.standInSlot)
        updateCountdown(frame)
    }

    private let countdownLayer = CALayer()

    /// The countdown image of `frame`, one per equal share of its frames. It is placed at once and
    /// fades in: a layer given its frame while it had none slid in from the corner.
    private func updateCountdown(_ frame: Int) {
        guard let span = settings.countdownFrames, !settings.countdown.isEmpty,
            (span.start..<span.end).contains(frame), let video = videoRect()
        else {
            fadeCountdown(to: 0)
            return
        }
        let share = Double(span.end - span.start) / Double(settings.countdown.count)
        let index = min(
            settings.countdown.count - 1, Int(Double(frame - span.start) / share))
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        countdownLayer.contents = settings.countdown[index]
        if let box = settings.countdownBox, box.count == 4 {
            // The edits' own place: canvas pixels from the top left. A picture that does not fit
            // is cropped, not shrunk to fit, so its size is the box's.
            countdownLayer.contentsGravity = .resizeAspectFill
            countdownLayer.frame = self.frame(
                of: CGRect(x: box[0], y: box[1], width: box[2], height: box[3]), in: video)
        } else {
            countdownLayer.contentsGravity = .resizeAspect
            let side = video.width * 0.34
            countdownLayer.frame = CGRect(
                x: video.midX - side / 2, y: video.midY - side / 2, width: side, height: side)
        }
        countdownLayer.zPosition = 3
        if countdownLayer.superlayer == nil {
            countdownLayer.opacity = 0
            layer?.addSublayer(countdownLayer)
        }
        CATransaction.commit()
        fadeCountdown(to: 1)
    }

    private func fadeCountdown(to opacity: Float) {
        guard countdownLayer.superlayer != nil, countdownLayer.opacity != opacity else { return }
        let animation = CABasicAnimation(keyPath: "opacity")
        animation.fromValue = countdownLayer.presentation()?.opacity ?? countdownLayer.opacity
        animation.toValue = opacity
        animation.duration = CaptionStandIn.fadeSeconds
        countdownLayer.opacity = opacity
        countdownLayer.add(animation, forKey: "fade")
    }

    private let standInLayer = CALayer()

    /// Fades the stand-in image in while no caption is showing, and out when one appears.
    private func updateStandIn(showing: Bool, image: CGImage?, slot: CGRect?) {
        guard showing, let image, let slot, let video = videoRect() else {
            fadeStandIn(to: 0)
            return
        }
        if standInLayer.superlayer == nil {
            standInLayer.contentsGravity = .resizeAspect
            standInLayer.opacity = 0
            // Under the captions, which keep their own zPosition 0.
            standInLayer.zPosition = -1
            layer?.addSublayer(standInLayer)
        }
        standInLayer.contents = image
        standInLayer.frame = frame(of: slot, in: video)
        fadeStandIn(to: 1)
    }

    private func fadeStandIn(to opacity: Float) {
        guard standInLayer.superlayer != nil else { return }
        if settings.standInFadeSeconds <= 0 {
            standInLayer.removeAnimation(forKey: "fade")
            standInLayer.opacity = opacity
            return
        }
        guard standInLayer.opacity != opacity else { return }
        let animation = CABasicAnimation(keyPath: "opacity")
        animation.fromValue = standInLayer.presentation()?.opacity ?? standInLayer.opacity
        animation.toValue = opacity
        animation.duration = settings.standInFadeSeconds
        standInLayer.opacity = opacity
        standInLayer.add(animation, forKey: "fade")
    }

    /// Puts `drawn` in the layers, each with its frame in the same transaction: a layer given a
    /// new bitmap while it kept the previous one's frame showed it stretched for a moment (the
    /// captions flickered larger, user 2026-11-14).
    func show(_ drawn: [(image: CGImage, rect: CGRect)]) {
        guard drawn.count != images.count || !zip(drawn, images).allSatisfy({ $0.image === $1 })
        else { return }
        images = drawn.map(\.image)
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        defer { CATransaction.commit() }
        for (index, item) in drawn.enumerated() {
            if index == placed.count {
                let sublayer = CALayer()
                sublayer.contentsGravity = .resize
                layer?.addSublayer(sublayer)
                placed.append((sublayer, item.rect))
            }
            // As is: the image's colour space is the one the video is decoded in.
            placed[index].layer.contents = item.image
            placed[index].rect = item.rect
            if let video = videoRect() {
                placed[index].layer.frame = frame(of: item.rect, in: video)
            }
        }
        for unused in placed.dropFirst(drawn.count) { unused.layer.removeFromSuperlayer() }
        placed.removeLast(placed.count - drawn.count)
    }

    /// Lays the drawn layers on the displayed video: the plan's canvas (the movie's size)
    /// fitted in this view, which covers the player's view as its aspect-fit video does.
    /// AVPlayerView's `videoBounds` is not used: it is empty until the movie is ready, and
    /// AVKit raises when its controller is freed while that property is observed.
    func place() {
        guard let video = videoRect() else { return }
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        defer { CATransaction.commit() }
        for item in placed { item.layer.frame = frame(of: item.rect, in: video) }
    }

    /// The plan's canvas fitted in this view, nil without a plan.
    private func videoRect() -> CGRect? {
        settings.plan.map {
            AVMakeRect(aspectRatio: CGSize(width: $0.width, height: $0.height), insideRect: bounds)
        }
    }

    private func frame(of rect: CGRect, in video: CGRect) -> CGRect {
        let canvas = settings.plan.map { CGSize(width: $0.width, height: $0.height) } ?? video.size
        return CaptionGeometry.frame(of: rect, canvas: canvas, in: video, flipped: isFlipped)
    }
}
