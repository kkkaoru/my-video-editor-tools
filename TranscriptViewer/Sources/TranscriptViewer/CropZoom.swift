import AppKit
import Foundation

/// The movie's crop window, applied to the player: the picture is drawn as the window alone,
/// enlarged to fit the player without distortion, so playback shows what the export writes
/// (user, 2026-11-21). Coordinates are top-left origin, like the movie's pixels.
enum CropZoom {
    /// Where the player draws the picture inside `size`, keeping its shape (AVKit's resizeAspect).
    static func displayRect(frame: (width: Int, height: Int), in size: CGSize) -> CGRect {
        guard frame.width > 0, frame.height > 0, size.width > 0, size.height > 0 else {
            return CGRect(origin: .zero, size: CGSize(width: 0, height: 0))
        }
        let scale = min(size.width / CGFloat(frame.width), size.height / CGFloat(frame.height))
        let shown = CGSize(
            width: CGFloat(frame.width) * scale, height: CGFloat(frame.height) * scale)
        return CGRect(
            x: (size.width - shown.width) / 2, y: (size.height - shown.height) / 2,
            width: shown.width, height: shown.height)
    }

    /// The player's frame inside `size` so only `window` is seen: the window fills the player as
    /// far as its shape allows and sits centred, the rest of the player stays empty.
    static func playerFrame(
        window: CropWindow, frame: (width: Int, height: Int), in size: CGSize
    ) -> CGRect {
        let whole = CGRect(origin: .zero, size: size)
        let shown = displayRect(frame: frame, in: size)
        guard shown.width > 0, shown.height > 0 else { return whole }
        let scale = shown.width / CGFloat(frame.width)
        let windowed = CGRect(
            x: shown.minX + CGFloat(window.x) * scale, y: shown.minY + CGFloat(window.y) * scale,
            width: CGFloat(window.width) * scale, height: CGFloat(window.height) * scale)
        guard windowed.width > 0, windowed.height > 0 else { return whole }
        let zoom = min(size.width / windowed.width, size.height / windowed.height)
        return CGRect(
            x: (size.width - windowed.width * zoom) / 2 - windowed.minX * zoom,
            y: (size.height - windowed.height * zoom) / 2 - windowed.minY * zoom,
            width: size.width * zoom, height: size.height * zoom)
    }

    /// Where the window sits on a player laid out whole: what the drag shows while it is adjusted.
    static func windowRect(
        window: CropWindow, frame: (width: Int, height: Int), in size: CGSize
    ) -> CGRect {
        let shown = displayRect(frame: frame, in: size)
        guard shown.width > 0, frame.width > 0 else { return .zero }
        let scale = shown.width / CGFloat(frame.width)
        return CGRect(
            x: shown.minX + CGFloat(window.x) * scale, y: shown.minY + CGFloat(window.y) * scale,
            width: CGFloat(window.width) * scale, height: CGFloat(window.height) * scale)
    }
}

/// The player view inside a clipping box, scaled to the crop window: the crop applied to playback
/// (user, 2026-11-21). The window is nil while it is being adjusted, when the whole frame shows.
final class CropZoomView: NSView {
    let content: NSView
    var cropWindow: CropWindow? {
        didSet { needsLayout = true }
    }
    var frameSize: (width: Int, height: Int)? {
        didSet { needsLayout = true }
    }

    /// The box takes the window's shape while the crop is applied: fitted into a wide box the
    /// window would be a thin strip with the rest of the frame around it, so the crop would not
    /// reach playback (user, 2026-11-21).
    var aspectRatio: CGFloat? {
        didSet {
            guard aspectRatio != oldValue else { return }
            aspect?.isActive = false
            aspect = nil
            guard let aspectRatio, aspectRatio > 0 else { return }
            let constraint = widthAnchor.constraint(
                equalTo: heightAnchor, multiplier: aspectRatio)
            constraint.isActive = true
            aspect = constraint
        }
    }
    private var aspect: NSLayoutConstraint?

    init(content: NSView) {
        self.content = content
        super.init(frame: .zero)
        wantsLayer = true
        layer?.masksToBounds = true
        addSubview(content)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    override var isFlipped: Bool { true }

    override func layout() {
        super.layout()
        guard let cropWindow, let frameSize else {
            content.frame = bounds
            return
        }
        content.frame = CropZoom.playerFrame(window: cropWindow, frame: frameSize, in: bounds.size)
    }
}

/// The crop window drawn over the playing picture: drag it to move it, and the player keeps its
/// own controls everywhere the window is not (user, 2026-11-21). The video is never paused.
final class CropOverlayView: NSView {
    var cropWindow: CropWindow? {
        didSet { needsDisplay = true }
    }
    var frameSize: (width: Int, height: Int)? {
        didSet { needsDisplay = true }
    }
    /// The window a drag has drawn so far.
    var moved: (CropWindow) -> Void = { _ in }

    private var dragBase: CropWindow?
    private var dragStart: CGPoint = .zero

    override var isFlipped: Bool { true }
    override var isOpaque: Bool { false }

    private var windowRect: CGRect {
        guard let cropWindow, let frameSize else { return .zero }
        return CropZoom.windowRect(window: cropWindow, frame: frameSize, in: bounds.size)
    }

    /// Only the window takes the mouse, so the play, scrub and volume controls keep working.
    override func hitTest(_ point: NSPoint) -> NSView? {
        guard !isHidden else { return nil }
        let local = superview.map { convert(point, from: $0) } ?? point
        return windowRect.contains(local) ? self : nil
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        let rect = windowRect
        guard rect.width > 0, rect.height > 0 else { return }
        let surround = NSBezierPath(rect: bounds)
        surround.append(NSBezierPath(rect: rect))
        surround.windingRule = .evenOdd
        NSColor.black.withAlphaComponent(0.55).setFill()
        surround.fill()
        let border = NSBezierPath(rect: rect.insetBy(dx: 1, dy: 1))
        border.lineWidth = 2
        NSColor.systemYellow.setStroke()
        border.stroke()
    }

    override func mouseDown(with event: NSEvent) {
        dragBase = cropWindow
        dragStart = convert(event.locationInWindow, from: nil)
    }

    override func mouseDragged(with event: NSEvent) {
        guard let base = dragBase, let frameSize, frameSize.width > 0 else { return }
        let point = convert(event.locationInWindow, from: nil)
        let scale =
            CGFloat(frameSize.width)
            / CropZoom.displayRect(
                frame: frameSize, in: bounds.size
            ).width
        guard scale.isFinite, scale > 0 else { return }
        moved(
            base.moved(
                dx: Int(((point.x - dragStart.x) * scale).rounded()),
                dy: Int(((point.y - dragStart.y) * scale).rounded()),
                frameWidth: frameSize.width, frameHeight: frameSize.height))
    }

    override func mouseUp(with event: NSEvent) { dragBase = nil }
}
