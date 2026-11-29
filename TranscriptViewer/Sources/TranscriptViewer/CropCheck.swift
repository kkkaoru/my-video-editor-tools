import AVFoundation
import AVKit
import AppKit
import CaptionRender
import CoreGraphics
import Foundation
import TranscriptCore

/// `--self-check-crop MOVIE FOLDER`: this bundle writes a 9:16 window of a landscape movie and
/// measures the result — the written picture is the window's shape, its frames are the window's
/// pixels and not the whole frame's, and the written file plays as a piece of a join with another
/// movie's group (user, 2026-11-21).
@MainActor
enum CropCheck {
    /// The movie and folder `arguments` ask to crop-check, if they ask for it at all.
    static func request(_ arguments: [String]) -> (movie: URL, folder: URL)? {
        guard let flag = arguments.firstIndex(of: "--self-check-crop") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        let folder = arguments.indices.contains(flag + 2) ? arguments[flag + 2] : ""
        guard !path.isEmpty, !folder.isEmpty else { return nil }
        return (URL(fileURLWithPath: path), URL(fileURLWithPath: folder, isDirectory: true))
    }

    /// `--self-check-crop-playback`: the player's own views draw the window alone, and the overlay
    /// takes the mouse only inside it, so the range is adjusted while the movie plays
    /// (user, 2026-11-21). No movie needed: the geometry and the views are what is measured.
    static func playbackRequested(_ arguments: [String]) -> Bool {
        arguments.contains("--self-check-crop-playback")
    }

    static func runPlayback() -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        let frame = (width: 3840, height: 2160)
        let size = CGSize(width: 800, height: 600)
        guard let window = CropWindow.centered(width: frame.width, height: frame.height) else {
            print("self-check-crop-playback FAIL no window for a landscape frame")
            return 2
        }

        // 1. Playback shows the window alone: the player is enlarged past the box and placed so
        // the window fills the box as far as its shape allows, centred.
        let content = NSView(frame: CGRect(origin: .zero, size: size))
        let zoom = CropZoomView(content: content)
        zoom.frame = CGRect(origin: .zero, size: size)
        zoom.frameSize = frame
        zoom.cropWindow = window
        zoom.layout()
        let wanted = CropZoom.playerFrame(window: window, frame: frame, in: size)
        let placed = content.frame.equalTo(wanted)
        // The window, in the box's coordinates: centred, touching one side, 9:16.
        let shown = CropZoom.displayRect(frame: frame, in: size)
        let scale = shown.width / CGFloat(frame.width)
        let factor = content.frame.width / size.width
        let originX = content.frame.minX + (shown.minX + CGFloat(window.x) * scale) * factor
        let originY = content.frame.minY + (shown.minY + CGFloat(window.y) * scale) * factor
        let inBox = CGRect(
            x: originX, y: originY, width: CGFloat(window.width) * scale * factor,
            height: CGFloat(window.height) * scale * factor)
        let centred =
            abs(inBox.midX - size.width / 2) < 0.5 && abs(inBox.midY - size.height / 2) < 0.5
        let touches =
            abs(inBox.width - size.width) < 0.5 || abs(inBox.height - size.height) < 0.5
        let inside =
            inBox.minX > -0.5 && inBox.minY > -0.5 && inBox.maxX < size.width + 0.5
            && inBox.maxY < size.height + 0.5
        let narrow = abs(inBox.width / inBox.height - CropWindow.aspect) < 0.01
        let cropped = inBox.height > size.height - 0.5 || inBox.width > size.width - 0.5
        let zoomed =
            content.frame.width > size.width + 0.5 || content.frame.height > size.height + 0.5
        let playback = placed && centred && touches && inside && narrow && cropped && zoomed
        print(
            "self-check-crop-playback zoom \(playback ? "PASS" : "FAIL")"
                + " box=\(Int(inBox.width))x\(Int(inBox.height))"
                + " at=\(Int(inBox.minX)),\(Int(inBox.minY))"
                + " player=\(Int(content.frame.width))x\(Int(content.frame.height))"
                + " placed=\(placed) centred=\(centred) touches=\(touches) inside=\(inside)"
                + " narrow=\(narrow) cropped=\(cropped) zoomed=\(zoomed)")
        if !playback { failures += 1 }

        // 2. While the range is adjusted the whole frame shows, so the window never jumps away.
        zoom.cropWindow = nil
        zoom.layout()
        let whole = content.frame.equalTo(zoom.bounds)
        print("self-check-crop-playback whole-frame-while-editing \(whole ? "PASS" : "FAIL")")
        if !whole { failures += 1 }

        // 3. The overlay takes the mouse inside the window only: the player keeps its controls.
        let overlay = CropOverlayView(frame: CGRect(origin: .zero, size: size))
        overlay.frameSize = frame
        overlay.cropWindow = window
        let box = CropZoom.windowRect(window: window, frame: frame, in: size)
        let hitInside = overlay.hitTest(NSPoint(x: box.midX, y: box.midY)) === overlay
        let hitOutside =
            overlay.hitTest(NSPoint(x: box.minX - 4, y: box.midY)) === nil
            || overlay.hitTest(NSPoint(x: box.minX - 4, y: box.midY)) !== overlay
        overlay.isHidden = true
        let hitHidden = overlay.hitTest(NSPoint(x: box.midX, y: box.midY)) !== overlay
        let mouse = hitInside && hitOutside && hitHidden
        print("self-check-crop-playback mouse \(mouse ? "PASS" : "FAIL")")
        if !mouse { failures += 1 }

        print("self-check-crop-playback \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// The movie `arguments` ask to check in the real window, if they ask for it at all.
    static func liveMovie(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-crop-live") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        return path.isEmpty ? nil : URL(fileURLWithPath: path)
    }

    /// `--self-check-crop-live MOVIE`: the window the app really shows puts the player where the
    /// crop window needs it, with the editor bar closed and open, so the range reaches playback
    /// instead of only the written file (user, 2026-11-21).
    static func runLive(movie: URL, session: PlaybackSession) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        print("self-check-crop-live start \(movie.lastPathComponent)")
        session.videos = [
            VideoTranscript(
                title: movie.deletingPathExtension().lastPathComponent, movieURL: movie,
                transcriptURL: movie, cues: [])
        ]
        session.selectedVideoID = movie
        session.openSelection()
        session.detailTab = .export
        print("self-check-crop-live opened")
        guard await wait(30, { session.export.frameSize }) != nil else {
            print("self-check-crop-live FAIL the movie's frame size was never read")
            return 2
        }
        // The window the app draws for this movie, set rather than toggled: the check must not
        // depend on what a previous run left in the sidecar, and it puts that back afterwards.
        guard let frame = session.export.frameSize,
            let crop = CropWindow.centered(width: frame.width, height: frame.height)
        else {
            print("self-check-crop-live FAIL \(movie.lastPathComponent) is not a landscape movie")
            return 2
        }
        let previous = session.export.crop
        session.export.setCrop(crop)
        print(
            "self-check-crop-live movie=\(movie.lastPathComponent) frame=\(frame.width)x\(frame.height)"
                + " window=\(crop.x),\(crop.y) \(crop.width)x\(crop.height)")
        var failures = 0
        for editing in [false, true] {
            session.export.showsCropEditor = editing
            guard
                let window = await wait(
                    30,
                    {
                        NSApp.windows.first { $0.isVisible && $0.contentView != nil }
                    })
            else {
                print("self-check-crop-live FAIL no window appeared")
                return 2
            }
            window.setContentSize(NSSize(width: 1100, height: 900))
            let mode = editing ? "editing" : "playing"
            var measured: String?
            for _ in 0..<60 {
                window.layoutIfNeeded()
                window.contentView?.layoutSubtreeIfNeeded()
                if let line = measure(window: window, crop: crop, frame: frame, editing: editing) {
                    measured = line
                    break
                }
                guard (try? await Task.sleep(for: .milliseconds(50))) != nil else { break }
            }
            guard let measured else {
                print("self-check-crop-live \(mode) FAIL the window has no player")
                failures += 1
                continue
            }
            print("self-check-crop-live \(mode) \(measured)")
            if measured.contains("FAIL") { failures += 1 }
        }
        session.export.setCrop(previous)
        print("self-check-crop-live \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// Where the window's player sits against where the crop window puts it: enlarged past the
    /// box and offset so the window alone fills it.
    private static func measure(
        window: NSWindow, crop: CropWindow, frame: (width: Int, height: Int), editing: Bool
    ) -> String? {
        guard let root = window.contentView,
            let box = first(CropZoomView.self, in: root),
            let player = first(AVPlayerView.self, in: root),
            box.bounds.width > 0, box.bounds.height > 0
        else { return nil }
        let boxInWindow = box.convert(box.bounds, to: nil)
        let playerInWindow = player.convert(player.bounds, to: nil)
        let wanted = CropZoom.playerFrame(window: crop, frame: frame, in: box.bounds.size)
        let wantedInWindow = CGRect(
            origin: CGPoint(x: boxInWindow.minX + wanted.minX, y: boxInWindow.minY + wanted.minY),
            size: wanted.size)
        let placed =
            abs(playerInWindow.minX - wantedInWindow.minX) < 1
            && abs(playerInWindow.minY - wantedInWindow.minY) < 1
            && abs(playerInWindow.width - wantedInWindow.width) < 1
            && abs(playerInWindow.height - wantedInWindow.height) < 1
        // The crop is applied only when the player is bigger than the box it is clipped to.
        let enlarged =
            playerInWindow.width > boxInWindow.width + 1
            || playerInWindow.height > boxInWindow.height + 1
        let cropAspect = CGFloat(crop.width) / CGFloat(crop.height)
        let shape = abs(cropAspect - (wantedInWindow.width / max(1, wantedInWindow.height))) < 0.01
        // The box itself takes the window's shape, so the window covers it: fitted into a wide
        // box it was a thin strip with the rest of the frame beside it (user, 2026-11-21).
        let filled = abs(cropAspect - (boxInWindow.width / max(1, boxInWindow.height))) < 0.01
        // While the window is dragged the whole frame shows with the window drawn over it, so the
        // box keeps the frame's shape and the player fills it (user, 2026-11-21).
        let drawn = CropZoom.windowRect(window: crop, frame: frame, in: box.bounds.size)
        let drawing =
            first(CropOverlayView.self, in: window.contentView!)?.isHidden == false
            && drawn.width > 0 && abs(cropAspect - (drawn.width / drawn.height)) < 0.01
            && box.bounds.contains(drawn)
        let boxSize = "\(Int(boxInWindow.width))x\(Int(boxInWindow.height))"
        let playerSize = "\(Int(playerInWindow.width))x\(Int(playerInWindow.height))"
        let offset =
            "\(Int(playerInWindow.minX - boxInWindow.minX)),"
            + "\(Int(playerInWindow.minY - boxInWindow.minY))"
        let wired =
            (box.cropWindow == nil ? "nil" : "set") + "/"
            + (box.frameSize.map { "\($0.width)x\($0.height)" } ?? "nil")
        let ok =
            editing
            ? (placed && !enlarged && drawing)
            : (placed && enlarged && shape && filled)
        let verdict = ok ? " PASS" : " FAIL"
        return "box=\(boxSize) player=\(playerSize) at=\(offset) wired=\(wired)"
            + " placed=\(placed) enlarged=\(enlarged) shape=\(shape) filled=\(filled)"
            + " drawing=\(drawing)"
            + verdict
    }

    private static func first<T: NSView>(_ type: T.Type, in view: NSView) -> T? {
        if let match = view as? T { return match }
        for child in view.subviews {
            if let match = first(type, in: child) { return match }
        }
        return nil
    }

    private static func wait<T>(_ seconds: Double, _ done: () -> T?) async -> T? {
        for _ in 0..<Int(seconds * 20) {
            if let value = done() { return value }
            guard (try? await Task.sleep(for: .milliseconds(50))) != nil else { return nil }
        }
        return done()
    }

    static func run(movie: URL, folder: URL) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        guard let frame = await CropSettings.frameSize(of: movie),
            let window = CropWindow.centered(width: frame.width, height: frame.height)
        else {
            print("self-check-crop FAIL \(movie.lastPathComponent) is not a landscape movie")
            return 2
        }
        print(
            "self-check-crop movie=\(movie.lastPathComponent) frame=\(frame.width)x\(frame.height)"
                + " window=\(window.x),\(window.y) \(window.width)x\(window.height)")
        let stem = movie.deletingPathExtension().lastPathComponent
        let start = 0.5
        let end = min(2.5, start + 2)
        var failures = 0

        // 1. The written picture is the window's shape.
        let output = folder.appending(path: "\(stem)-crop.mp4")
        try? FileManager.default.removeItem(at: output)
        let job = ExportJob(
            movie: movie, plan: nil,
            ranges: [CaptionExportRange(start: start, end: end)],
            fill: nil, shadow: nil, speakerFills: [:], nameplate: nil,
            allowBurned: false, output: output, crop: window.crop)
        do {
            try await ExportModel.run(job, progress: { _, _ in })
        } catch {
            print("self-check-crop FAIL the export failed: \(error)")
            return 3
        }
        guard let written = await CropSettings.frameSize(of: output) else {
            print("self-check-crop FAIL the written movie has no picture")
            return 4
        }
        let narrow = Double(written.width) / Double(max(written.height, 1))
        let expected = Double(window.width) / Double(window.height)
        let shape = abs(narrow - expected) < 0.01 && abs(narrow - CropWindow.aspect) < 0.01
        print(
            "self-check-crop shape \(written.width)x\(written.height) \(shape ? "PASS" : "FAIL")"
                + " (9:16 window \(window.width)x\(window.height))")
        if !shape { failures += 1 }

        // 2. Its frames are the window's pixels: a frame of the written movie matches the same
        // window of the source, and not the same-sized window on the other side of the frame.
        let source = await still(movie, at: start + 0.6)
        let picture = await still(output, at: 0.6)
        if let source, let picture {
            let windowed = source.cropping(
                to: CGRect(x: window.x, y: window.y, width: window.width, height: window.height))
            let elsewhere = source.cropping(
                to: CGRect(x: 0, y: window.y, width: window.width, height: window.height))
            let actual = pixels(picture, width: 68, height: 120)
            let inside = windowed.flatMap { pixels($0, width: 68, height: 120) }
            let outside = elsewhere.flatMap { pixels($0, width: 68, height: 120) }
            let match = (inside != nil && actual != nil) ? difference(inside!, actual!) : 255
            let other = (outside != nil && actual != nil) ? difference(outside!, actual!) : 0
            // The same window of the same frame: only the encode's own noise differs.
            let placed = match < 12 && other > match + 6
            print(
                "self-check-crop pixels \(placed ? "PASS" : "FAIL")"
                    + " window=\(String(format: "%.1f", match))"
                    + " elsewhere=\(String(format: "%.1f", other))")
            if !placed { failures += 1 }
        } else {
            print("self-check-crop pixels FAIL no frame could be read")
            failures += 1
        }

        // 3. The written file is a piece of a join: another movie's group pads onto its canvas,
        // so the joined movie keeps the 9:16 shape and both pieces' lengths.
        let joined = folder.appending(path: "\(stem)-crop-join.mp4")
        try? FileManager.default.removeItem(at: joined)
        let other = URL(
            fileURLWithPath:
                "/Volumes/m.2-ssd/movie/x-posts/x-Tesla-2110913438293647789/"
                + "2026-10-16_10-59-17_JST_x-Tesla-2110913438293647789.mp4")
        let otherSeconds = min(
            1.5, (try? await AVURLAsset(url: other).load(.duration).seconds) ?? 0)
        let pieces =
            otherSeconds > 0.2
            ? [
                ExportJoin.Piece(
                    movie: output, ranges: [ExportRange(start: 0, end: 1.5)], transition: nil,
                    fadeSeconds: 0, imageAnchor: .center),
                ExportJoin.Piece(
                    movie: other, ranges: [ExportRange(start: 0, end: otherSeconds)],
                    transition: .cut, fadeSeconds: 0, imageAnchor: .center),
            ]
            : [
                ExportJoin.Piece(
                    movie: output, ranges: [ExportRange(start: 0, end: 1.5)], transition: nil,
                    fadeSeconds: 0, imageAnchor: .center)
            ]
        let joinJob = ExportJob(
            movie: output, plan: nil,
            ranges: pieces.flatMap(\.ranges).map {
                CaptionExportRange(start: $0.start, end: $0.end)
            },
            fill: nil, shadow: nil, speakerFills: [:], nameplate: nil,
            allowBurned: false, output: joined)
        do {
            try await ExportModel.join(
                pieces, job: joinJob, output: joined, jingle: nil, progress: { _, _ in },
                finish: {})
            let size = await CropSettings.frameSize(of: joined)
            let seconds = (try? await AVURLAsset(url: joined).load(.duration).seconds) ?? 0
            let wanted = pieces.reduce(0.0) { $0 + $1.seconds }
            let ok =
                size.map { $0.width == written.width && $0.height == written.height } == true
                && abs(seconds - wanted) < 0.5
            print(
                "self-check-crop join \(ok ? "PASS" : "FAIL")"
                    + " size=\(size.map { "\($0.width)x\($0.height)" } ?? "nil")"
                    + " seconds=\(String(format: "%.2f", seconds))"
                    + " wanted=\(String(format: "%.2f", wanted)) pieces=\(pieces.count)")
            if !ok { failures += 1 }
        } catch {
            print("self-check-crop join FAIL \(error)")
            failures += 1
        }

        print("self-check-crop \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// One frame of `movie` at `seconds`, upright, with the track's own orientation applied.
    private static func still(_ movie: URL, at seconds: Double) async -> CGImage? {
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: movie))
        generator.appliesPreferredTrackTransform = true
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        return try? await generator.image(
            at: CMTime(seconds: max(0, seconds), preferredTimescale: 600)
        ).image
    }

    /// `image` drawn into a small RGBA canvas: two frames compare in the same space whatever
    /// their sizes.
    private static func pixels(_ image: CGImage, width: Int, height: Int) -> [UInt8]? {
        guard
            let space = CGColorSpace(name: CGColorSpace.sRGB),
            let context = CGContext(
                data: nil, width: width, height: height, bitsPerComponent: 8,
                bytesPerRow: width * 4, space: space,
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue),
            let data = context.data
        else { return nil }
        context.interpolationQuality = .high
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        return Array(
            UnsafeBufferPointer(
                start: data.bindMemory(to: UInt8.self, capacity: width * height * 4),
                count: width * height * 4))
    }

    /// Mean absolute difference per colour channel, 0...255.
    private static func difference(_ left: [UInt8], _ right: [UInt8]) -> Double {
        guard left.count == right.count, !left.isEmpty else { return 255 }
        var total = 0.0
        var counted = 0
        for index in stride(from: 0, to: left.count, by: 4) {
            for channel in 0..<3 {
                total += abs(Double(left[index + channel]) - Double(right[index + channel]))
                counted += 1
            }
        }
        return counted == 0 ? 255 : total / Double(counted)
    }
}
