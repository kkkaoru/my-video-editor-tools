import AVFoundation
import AppKit
import CaptionRender
import Foundation
import TranscriptCore

/// Where the pinned export bar was last laid out, in screen coordinates: the app's own
/// `--self-check-layout` reads it to prove the bar stays inside the window at every height. Nil
/// in normal use, so nothing is recorded unless a check asks.
@MainActor
enum LayoutProbe {
    /// The detail column's frame, in the same SwiftUI global space as the bar's.
    static var detail: CGRect?
    static var footer: CGRect?
}

/// Checks this bundle by playing through its own `PlaybackSession`: `--self-check-join MOVIE`
/// plays the delivery's saved groups in the export panel's 順に再生 order and reports every piece
/// and every range as the real time observer sees them, so a join that stops at the first movie,
/// a range that never advances and a bundle built from older sources are measured rather than
/// guessed. The exit status is 0 only when the whole order played.
@MainActor
enum SelfCheck {
    /// `--self-check-launch`: the app's own launch path must list the library's movies without
    /// anyone pressing 再読み込み, and must name the folder it scanned when it cannot, so a blank
    /// sidebar is never mistaken for a list that loaded nothing (user, 2026-11-23).
    static func launchRequested(_ arguments: [String]) -> Bool {
        arguments.contains("--self-check-launch")
    }

    static func launchCheck(session: PlaybackSession, seconds: Double = 120) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let began = Date()
        session.loadDefaultLibrary()
        let settled = await wait(seconds) { !session.isScanning }
        let took = Date().timeIntervalSince(began)
        print(
            "self-check-launch library=\(session.libraryPath)"
                + " videos=\(session.videos.count)"
                + " selected=\(session.selectedVideoID?.lastPathComponent ?? "none")"
                + " scanning=\(session.isScanning)"
                + " seconds=\(String(format: "%.2f", took))")
        for issue in session.scanIssues { print("self-check-launch issue \(issue)") }
        if session.showsError { print("self-check-launch error \(session.errorText)") }
        // The list is what this check judges: a scan that failed leaves it empty and is named by
        // the failure below, while a movie that will not open is the player's own alert.
        var failures = 0
        if !settled {
            failures += 1
            print("self-check-launch FAIL the scan never finished")
        }
        if session.videos.isEmpty {
            failures += 1
            print("self-check-launch FAIL the list is empty for \(session.libraryPath)")
        }
        print("self-check-launch \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// A main queue that stops answering this long has frozen the window (user, 2026-11-28).
    static let stallLimit: Double = 2

    /// `--self-check-responsive`: the main queue answers a background ping while the app does its
    /// own startup work, so a frozen window is a failed check instead of a person's report
    /// (user, 2026-11-28).
    static func responsiveCheck(session: PlaybackSession, seconds: Double = 60) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        session.loadDefaultLibrary()
        let settled = await wait(seconds) { !session.isScanning }
        let worst = MainThreadWatchdog.worst
        print(
            "self-check-responsive videos=\(session.videos.count)"
                + " scanning=\(session.isScanning)"
                + " worst=\(String(format: "%.0f", worst * 1_000))ms")
        var failures = 0
        if !settled {
            failures += 1
            print("self-check-responsive FAIL the scan never finished")
        }
        if worst >= stallLimit {
            failures += 1
            print(
                "self-check-responsive FAIL main thread stalled"
                    + " \(String(format: "%.1f", worst))s")
        }
        print("self-check-responsive \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// The movie `--self-check-play-stop` asks to check, and how many resume/stop cycles.
    static func playStopRequest(_ arguments: [String]) -> (movie: URL, cycles: Int)? {
        guard let flag = arguments.firstIndex(of: "--self-check-play-stop"),
            arguments.indices.contains(flag + 1), !arguments[flag + 1].isEmpty
        else { return nil }
        let cycles = arguments.indices.contains(flag + 2)
            ? Int(arguments[flag + 2]) ?? 16 : 16
        return (URL(fileURLWithPath: arguments[flag + 1]), cycles)
    }

    /// `--self-check-play-stop MOVIE [CYCLES]`: resuming and stopping playback over and over
    /// while a clip image is previewed must cost no more each cycle, and the video view's own
    /// per-tick work must stay cheap — the two things that made clip creation crawl (user,
    /// 2026-12-02). No window and no mouse: the session and its models are driven directly.
    static func playStopCheck(
        movie: URL, cycles: Int = 16, session: PlaybackSession
    ) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        func fail(_ text: String) {
            failures += 1
            print("self-check-play-stop FAIL \(text)")
        }
        session.videos = [
            VideoTranscript(
                title: movie.deletingPathExtension().lastPathComponent, movieURL: movie,
                transcriptURL: movie, cues: [])
        ]
        session.selectedVideoID = movie
        session.openSelection()
        guard await wait(30, { session.player.currentItem != nil }) else {
            print("self-check-play-stop FAIL the movie never opened")
            return 2
        }
        // The plan is read off the main actor: a tick costs nothing until it is there, so the
        // measurement waits for it instead of passing on an empty model.
        _ = await wait(30) { session.captions.captions != nil }
        print(
            "self-check-play-stop movie=\(movie.lastPathComponent)"
                + " plan=\(session.captions.captions != nil)"
                + " groups=\(LoopClipFiles.savedGroups(of: movie).count)")
        if session.captions.captions == nil { fail("the movie's caption plan never loaded") }

        // What the video view pays on every playhead tick while a clip image animates: the
        // export panel's preview call, then the settings the player applies. A full caption
        // re-placement per tick made the whole window crawl (user, 2026-12-02).
        var perTick: [Double] = []
        let image = checkImage()
        for step in 0..<30 {
            let slot = CGRect(x: 40 + Double(step) * 3, y: 900, width: 300, height: 300)
            let began = Date()
            session.captions.previewClipImage(image, slot: slot)
            _ = session.captions.overlaySettings
            perTick.append(Date().timeIntervalSince(began) * 1_000)
        }
        session.captions.previewClipImage(nil, slot: nil)
        let mean = perTick.reduce(0, +) / Double(max(perTick.count, 1))
        let peak = perTick.max() ?? 0
        print(
            String(
                format: "self-check-play-stop per-tick mean=%.2fms peak=%.2fms", mean, peak))
        if mean > 4 {
            fail(String(format: "a playhead tick costs %.2fms", mean))
        }

        // Resume and stop again and again, with the video view's own per-tick preview work while a
        // clip image animates: the same work must not be left behind to grow.
        var cpu: [Double] = []
        var tickPeak = 0.0
        var lag = 0.0
        for _ in 1...max(cycles, 1) {
            let began = cpuSeconds()
            session.player.play()
            for step in 0..<6 {
                let slot = CGRect(x: 40 + Double(step) * 3, y: 900, width: 300, height: 300)
                let tick = Date()
                session.captions.previewClipImage(image, slot: slot)
                _ = session.captions.overlaySettings
                tickPeak = max(tickPeak, Date().timeIntervalSince(tick) * 1_000)
                lag = max(lag, await mainQueueLag(seconds: 0.1))
            }
            session.player.pause()
            lag = max(lag, await mainQueueLag(seconds: 0.2))
            cpu.append(cpuSeconds() - began)
        }
        session.captions.previewClipImage(nil, slot: nil)
        let window = min(4, cpu.count)
        let first = cpu.prefix(window).reduce(0, +) / Double(max(window, 1))
        let last = cpu.suffix(window).reduce(0, +) / Double(max(window, 1))
        print(
            String(
                format: "self-check-play-stop cycles=%d cpu-first=%.3fs cpu-last=%.3fs"
                    + " growth=%.2fx tick-peak=%.2fms lag=%.0fms",
                cycles, first, last, first > 0 ? last / first : 0, tickPeak, lag * 1_000))
        if tickPeak > 15 { fail(String(format: "a tick during playback costs %.2fms", tickPeak)) }
        if last > first * 1.5 + 0.05 {
            fail(String(format: "a later cycle costs %.2fx the first", last / max(first, 0.001)))
        }
        if lag > 0.25 { fail(String(format: "the main queue fell %.0fms behind", lag * 1_000)) }
        // The section marked off plays with its bed alone: the player is muted under the mark and
        // back on at the next section (user, 2026-12-03).
        if let muted = LoopClipFiles.savedGroups(of: movie)
            .flatMap(\.items).compactMap(\.range).first(where: \.speakerMuted)
        {
            session.updateCue(at: (muted.start + muted.end) / 2)
            print(
                "self-check-play-stop mute=\(session.player.isMuted)"
                    + " at \(String(format: "%.3f", muted.start))")
            if !session.player.isMuted {
                fail("the section marked off plays its speaker at \(muted.start)")
            }
        }
        print("self-check-play-stop \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// A plain square, so a preview needs no delivery's own clip image.
    private static func checkImage(_ side: Int = 64) -> CGImage? {
        guard let space = CGColorSpace(name: CGColorSpace.sRGB),
            let context = CGContext(
                data: nil, width: side, height: side, bitsPerComponent: 8, bytesPerRow: 0,
                space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        else { return nil }
        context.setFillColor(CGColor(red: 0.2, green: 0.6, blue: 0.9, alpha: 1))
        context.fill(CGRect(x: 0, y: 0, width: side, height: side))
        return context.makeImage()
    }

    /// This process's own CPU time, so a cycle that leaves work behind shows as a rising cost.
    private static func cpuSeconds() -> Double {
        var usage = rusage()
        guard getrusage(RUSAGE_SELF, &usage) == 0 else { return 0 }
        return Double(usage.ru_utime.tv_sec + usage.ru_stime.tv_sec)
            + Double(usage.ru_utime.tv_usec + usage.ru_stime.tv_usec) / 1_000_000
    }

    /// The longest a queued main-queue hop waited before it ran: how far behind the window's own
    /// work leaves the main queue.
    private static func mainQueueLag(seconds: Double) async -> Double {
        var worst = 0.0
        let deadline = Date().addingTimeInterval(seconds)
        while Date() < deadline {
            let sent = Date()
            await withCheckedContinuation { (resume: CheckedContinuation<Void, Never>) in
                DispatchQueue.main.async { resume.resume() }
            }
            worst = max(worst, Date().timeIntervalSince(sent))
            guard (try? await Task.sleep(for: .milliseconds(10))) != nil else { break }
        }
        return worst
    }

    /// The scratch folder the clip-toolbar check undoes an edit in: inside the checkout, never
    /// beside a delivery and never in a system temporary directory.
    static func undoScratch() -> URL? {
        guard let checkout = BGMLibraryModel.checkout else { return nil }
        return checkout.appending(path: "edits/work/clip-undo-check/\(UUID().uuidString)")
    }

    /// The movie `--self-check-clip-toolbar` asks to check, and the widest window it asks for.
    static func clipToolbarRequest(_ arguments: [String]) -> (movie: URL, width: Double)? {
        guard let flag = arguments.firstIndex(of: "--self-check-clip-toolbar"),
            arguments.indices.contains(flag + 1), !arguments[flag + 1].isEmpty
        else { return nil }
        let width = arguments.indices.contains(flag + 2)
            ? Double(arguments[flag + 2]) ?? 2400 : 2400
        return (URL(fileURLWithPath: arguments[flag + 1]), width)
    }

    /// `--self-check-clip-toolbar MOVIE [WIDTH]`: the 切り抜き tab's controls spend the window's
    /// width instead of its height — one line where they fit and a wrap only for what does not
    /// (user, 2026-12-02). The real window is laid out at three widths and the block's own line
    /// count and height are read back, so a return to the stacked rows fails the check.
    static func clipToolbarCheck(
        movie: URL, width: Double = 2400, session: PlaybackSession
    ) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        func fail(_ text: String) {
            failures += 1
            print("self-check-clip-toolbar FAIL \(text)")
        }
        session.videos = [
            VideoTranscript(
                title: movie.deletingPathExtension().lastPathComponent, movieURL: movie,
                transcriptURL: movie, cues: [])
        ]
        session.selectedVideoID = movie
        session.openSelection()
        session.detailTab = .export
        let window = await wait(30) {
            NSApp.windows.first { $0.isVisible && $0.contentView != nil }
        }
        guard let window else {
            print("self-check-clip-toolbar FAIL no window appeared")
            return 2
        }
        var measured: [(width: Double, rows: Int, height: Double)] = []
        // ⌘Z takes a clip edit back through the window's own undo manager (user, 2026-12-02): one
        // added range is undone and redone on a scratch movie, so no delivery's sidecar is touched.
        if let scratch = undoScratch() {
            try? FileManager.default.createDirectory(at: scratch, withIntermediateDirectories: true)
            let movie = scratch.appending(path: "movie.mp4")
            try? Data("movie".utf8).write(to: movie)
            session.export.open(movie)
            session.export.markStart(at: 1)
            session.export.markEnd(at: 3)
            let added = session.export.ranges.count
            window.undoManager?.undo()
            let taken = session.export.ranges.count
            window.undoManager?.redo()
            let put = session.export.ranges.count
            print(
                "self-check-clip-toolbar undo added=\(added) undone=\(taken) redone=\(put)"
                    + " name=\(window.undoManager?.undoActionName ?? "-")")
            if added != 1 || taken != 0 || put != 1 {
                fail("the window's undo did not take the added range back (\(added)→\(taken)→\(put))")
            }
            session.export.open(nil)
            try? FileManager.default.removeItem(at: scratch)
        } else {
            fail("no checkout for the undo scratch movie")
        }
        for asked in [width, 1600, 1100] {
            ClipToolbarProbe.rows = 0
            ClipToolbarProbe.height = 0
            window.setContentSize(NSSize(width: asked, height: 900))
            _ = await wait(5) {
                window.layoutIfNeeded()
                window.contentView?.layoutSubtreeIfNeeded()
                return ClipToolbarProbe.rows > 0
            }
            guard ClipToolbarProbe.rows > 0 else {
                fail("the clip controls were never laid out at \(Int(asked))")
                continue
            }
            measured.append(
                (asked, ClipToolbarProbe.rows, Double(ClipToolbarProbe.height)))
            print(
                String(
                    format: "self-check-clip-toolbar width=%d rows=%d height=%.0fpt",
                    Int(asked), ClipToolbarProbe.rows, Double(ClipToolbarProbe.height)))
        }
        guard let wide = measured.first else {
            print("self-check-clip-toolbar FAIL nothing was measured")
            return 3
        }
        // The stacked layout this replaced was five rows: the controls have to share lines on a
        // wide window, and a narrow one may only wrap, never clip.
        if wide.rows > 2 {
            fail("the controls still take \(wide.rows) lines at \(Int(wide.width))")
        }
        if let narrow = measured.last, narrow.rows <= wide.rows {
            fail("a narrow window used \(narrow.rows) lines, the wide one \(wide.rows)")
        }
        if wide.height > 100 {
            fail(String(format: "the block is %.0fpt tall at %d", wide.height, Int(wide.width)))
        }
        // The detail tabs, left to right: 切り抜き first, and the tab a new session opens on
        // (user, 2026-12-02).
        let tabs = ["切り抜き", "要約", "認識結果", "おすすめ"]
        let shown = DebugCapture.report(window).elements
            .filter { tabs.contains($0.label) }
            .sorted { $0.x < $1.x }
            .map(\.label)
        let opens = PlaybackSession().detailTab
        print(
            "self-check-clip-toolbar tabs=\(shown.joined(separator: ",")) default=\(opens)")
        if shown != tabs { fail("the detail tabs read \(shown)") }
        if opens != .export { fail("a new session opens on \(opens)") }
        // The bed picker shows its title whole instead of "この動画の…" (user, 2026-12-02).
        let bedTitle = "この動画のBGM"
        let needed = (bedTitle as NSString).size(
            withAttributes: [.font: NSFont.systemFont(ofSize: NSFont.systemFontSize)]).width
        let pickers = DebugCapture.report(window).elements.filter {
            $0.role == NSAccessibility.Role.popUpButton.rawValue
        }
        let bed = pickers.first { $0.value == bedTitle || $0.label == "このグループのBGM" }
        print(
            String(
                format: "self-check-clip-toolbar bgm-picker width=%.0fpt title=%.0fpt",
                bed?.width ?? 0, needed)
            + " pickers="
            + pickers.map { "\($0.label)=\($0.value)@\(Int($0.width))pt" }.joined(
                separator: " "))
        if let bed, bed.width < needed {
            fail("the BGM picker is \(Int(bed.width))pt for a \(Int(needed))pt title")
        } else if bed == nil {
            fail("the BGM picker is not in the window")
        }
        print("self-check-clip-toolbar \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// The movie `--self-check-space` asks to check.
    static func spaceRequest(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-space"),
            arguments.indices.contains(flag + 1), !arguments[flag + 1].isEmpty
        else { return nil }
        return URL(fileURLWithPath: arguments[flag + 1])
    }

    /// A Space press for `window`, the way the keyboard sends it.
    static func spaceKeyEvent(_ window: NSWindow, flags: NSEvent.ModifierFlags = []) -> NSEvent? {
        NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: flags,
            timestamp: ProcessInfo.processInfo.systemUptime,
            windowNumber: window.windowNumber, context: nil, characters: " ",
            charactersIgnoringModifiers: " ", isARepeat: false, keyCode: 49)
    }

    /// The first editable text field in `view`: the Space check's typing probe.
    static func firstTextField(in view: NSView?) -> NSTextField? {
        guard let view else { return nil }
        if let field = view as? NSTextField, field.isEditable { return field }
        for child in view.subviews {
            if let found = firstTextField(in: child) { return found }
        }
        return nil
    }

    /// `--self-check-space MOVIE`: Space plays and pauses from the 切り抜き tab, the transport's
    /// button follows what the player is really doing (including a pause the player made on its
    /// own), resuming keeps the chosen speed, and a text field that has the keyboard still gets
    /// its space (user, 2026-12-02).
    static func spaceCheck(movie: URL, session: PlaybackSession) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        func fail(_ text: String) {
            failures += 1
            print("self-check-space FAIL \(text)")
        }
        session.videos = [
            VideoTranscript(
                title: movie.deletingPathExtension().lastPathComponent, movieURL: movie,
                transcriptURL: movie, cues: [])
        ]
        session.selectedVideoID = movie
        session.openSelection()
        session.detailTab = .export
        guard
            let window = await wait(30, {
                NSApp.windows.first { $0.isVisible && $0.contentView != nil }
            })
        else {
            print("self-check-space FAIL no window appeared")
            return 2
        }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        func press() {
            guard let event = spaceKeyEvent(window) else { return }
            NSApp.postEvent(event, atStart: true)
        }
        if session.isPlaying {
            press()
            _ = await wait(5) { !session.isPlaying }
        }
        print("self-check-space start playing=\(session.isPlaying) label=\(session.transportTitle)")
        if session.isPlaying { fail("the movie was playing before Space was pressed") }

        press()
        let started = await wait(10) { session.isPlaying }
        let runningLabel = session.transportTitle
        print(
            "self-check-space space playing=\(session.isPlaying)"
                + " rate=\(session.player.rate) label=\(runningLabel)")
        if !started { fail("Space did not start the movie") }
        if runningLabel != "一時停止" { fail("the button reads \(runningLabel) while playing") }

        // A pause the player makes on its own reaches the button too.
        session.player.pause()
        _ = await wait(5) { !session.isPlaying }
        let pausedLabel = session.transportTitle
        print(
            "self-check-space player-paused playing=\(session.isPlaying) label=\(pausedLabel)")
        if session.isPlaying || pausedLabel != "再生" {
            fail("the button reads \(pausedLabel) after the player paused")
        }

        // Resuming keeps the chosen speed.
        session.playbackSpeed = .double
        press()
        _ = await wait(10) { session.isPlaying && session.player.rate == 2 }
        print(
            "self-check-space resume playing=\(session.isPlaying)"
                + " rate=\(session.player.rate) label=\(session.transportTitle)")
        if abs(session.player.rate - 2) > 0.001 {
            fail("resuming played at \(session.player.rate)x, not the chosen 2.0x")
        }
        press()
        _ = await wait(5) { !session.isPlaying }
        session.playbackSpeed = .normal
        if session.isPlaying { fail("the second Space did not stop the movie") }

        // The decision itself: a bare space in the window plays or pauses, Shift+Space and a
        // space going to a field editor do not (user, 2026-12-02).
        window.makeFirstResponder(nil)
        let plain = spaceKeyEvent(window).map(PlaybackSession.spacePlaysOrPauses)
        let modified = spaceKeyEvent(window, flags: .shift)
            .map(PlaybackSession.spacePlaysOrPauses)
        print("self-check-space decision plain=\(plain ?? false) shift=\(modified ?? true)")
        if plain != true { fail("a plain space in the window was not a play/pause") }
        if modified != false { fail("Shift+Space was taken as a play/pause") }

        // Space typed into a field that has the keyboard stays a space: the movie must not move,
        // and the decision says no while that field holds the keyboard.
        if let field = firstTextField(in: window.contentView) {
            let focused = window.makeFirstResponder(field)
            press()
            _ = await wait(2) { session.isPlaying }
            let typing = spaceKeyEvent(window).map(PlaybackSession.spacePlaysOrPauses)
            print(
                "self-check-space text-field focused=\(focused) playing=\(session.isPlaying)"
                    + " taken=\(typing ?? true)")
            if !focused { fail("no text field took the keyboard") }
            if typing != false { fail("a space going to a text field was taken as a play/pause") }
            if session.isPlaying { fail("Space played the movie while a text field was typing") }
        } else {
            print("self-check-space text-field none")
        }
        print("self-check-space \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// The movie and library `arguments` ask to link-picker-check, if they ask for it.
    static func linkPickerRequest(_ arguments: [String]) -> (movie: URL, library: URL)? {
        guard let flag = arguments.firstIndex(of: "--self-check-link-picker") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        guard !path.isEmpty else { return nil }
        let movie = URL(fileURLWithPath: path)
        let given = arguments.indices.contains(flag + 2) ? arguments[flag + 2] : ""
        if !given.isEmpty { return (movie, URL(fileURLWithPath: given, isDirectory: true)) }
        // `<library>/<recording>/revisions/<revision>/delivery/<movie>`: the library is three
        // folders above the delivery.
        let revision = movie.deletingLastPathComponent().deletingLastPathComponent()
        guard revision.deletingLastPathComponent().lastPathComponent == "revisions" else {
            return nil
        }
        return (
            movie,
            revision.deletingLastPathComponent().deletingLastPathComponent()
                .deletingLastPathComponent()
        )
    }

    /// `--self-check-link-picker MOVIE [LIBRARY]`: the picker's filter and the link it adds,
    /// measured against the real library, so "the other videos in the group cannot be selected"
    /// is proved or disproved instead of guessed (user, 2026-11-25). The movie is only read; the
    /// link is added to a scratch copy of its sidecar, so no delivery is written.
    static func linkPickerCheck(movie: URL, library: URL, session: PlaybackSession) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        func fail(_ text: String) {
            failures += 1
            print("self-check-link-picker FAIL \(text)")
        }
        let scan = (try? TranscriptCatalog.scan(in: library)) ?? CatalogScan()
        let videos = scan.videos
        let open = videos.first { $0.movieURL == movie }
        print(
            "self-check-link-picker library=\(library.path(percentEncoded: false)) videos=\(videos.count)"
                + " open=\(movie.lastPathComponent) listed=\(open != nil)"
                + " recording=\(open?.recordingID ?? "none")")
        if open == nil { fail("the delivery is not listed by the library") }
        let all = ExportPanel.linkCandidates(in: videos, openMovie: movie, search: "")
        print("self-check-link-picker candidates=\(all.count)")
        if all.isEmpty { fail("no listed video can be linked") }
        if all.contains(where: { $0.movieURL == movie }) {
            fail("the open movie is offered as a link to itself")
        }
        // A recording's own videos come first: they are the group's siblings.
        if let recording = open?.recordingID,
            all.contains(where: { $0.recordingID == recording }),
            ExportPanel.siblingsFirst(all, openMovie: movie).first?.recordingID != recording
        {
            fail("a sibling of the open recording is not offered first")
        }
        // The search finds a video by what the sidebar shows of it, not only by its title.
        for video in all.prefix(8) {
            let queries = [
                video.recordingID, video.broadcastStartJST.map { String($0.prefix(10)) },
            ]
            .compactMap { $0 }
            for query in queries {
                let found = ExportPanel.linkCandidates(
                    in: videos, openMovie: movie, search: query)
                if !found.contains(where: { $0.movieURL == video.movieURL }) {
                    fail("searching \(query) does not find \(video.movieURL.lastPathComponent)")
                }
            }
        }
        let deliveries = ExportPanel.linkCandidates(
            in: videos, openMovie: movie, search: "", kind: .delivery)
        let originals = ExportPanel.linkCandidates(
            in: videos, openMovie: movie, search: "", kind: .original)
        print(
            "self-check-link-picker kinds delivery=\(deliveries.count) original=\(originals.count)"
        )
        if deliveries.contains(where: \.isOriginalOnly) { fail("納品物 lists an unedited original") }
        if originals.contains(where: { !$0.isOriginalOnly }) {
            fail("元動画 lists something that is not an original")
        }
        if let recording = open?.recordingID {
            let only = ExportPanel.linkCandidates(
                in: videos, openMovie: movie, search: "", sameRecordingOnly: true)
            if only.contains(where: { $0.recordingID != recording }) {
                fail("この録画のみ lists another recording")
            }
        }
        // The delivery's own groups resolve into the ranges the player and the export use.
        let groups = LoopClipFiles.savedGroups(of: movie)
        let pieces = ExportJoin.pieces(groups: groups, movie: movie)
        print(
            "self-check-link-picker groups=\(groups.count)"
                + " ranges=\(groups.map(\.ranges.count)) pieces=\(pieces.count)")
        if groups.isEmpty { fail("the delivery has no saved group") }
        if pieces.isEmpty { fail("the delivery's groups make no playable piece") }
        if groups.flatMap(\.ranges).contains(where: { !($0.start < $0.end) }) {
            fail("a group range has no length")
        }
        // Linking writes a sidecar beside the movie, so it is done on a scratch copy: the link
        // must land in the group, resolve to that group's ranges, and open that movie.
        if let target = all.first(where: { !LoopClipFiles.savedGroups(of: $0.movieURL).isEmpty }),
            let scratch = linkPickerScratch()
        {
            defer { try? FileManager.default.removeItem(at: scratch) }
            let copy = scratch.appending(path: movie.lastPathComponent)
            try? FileManager.default.createDirectory(
                at: scratch, withIntermediateDirectories: true)
            try? Data().write(to: copy)
            if let saved = try? Data(contentsOf: LoopClipFiles.groupsURL(of: movie)) {
                try? saved.write(to: LoopClipFiles.groupsURL(of: copy))
            }
            let model = ExportModel(exporter: { _, _ in })
            model.open(copy)
            let targetGroups = LoopClipFiles.savedGroups(of: target.movieURL)
            model.addLink(LinkedGroup(movie: target.movieURL, group: targetGroups[0].name))
            let linked = model.items.compactMap(\.link)
            print(
                "self-check-link-picker linked=\(linked.count) to=\(target.movieURL.lastPathComponent)"
                    + " group=\(linked.first?.group ?? "none")"
                    + " ranges=\(linked.first?.ranges?.count ?? -1)"
                    + " pieces=\(ExportJoin.pieces(groups: targetGroups, movie: target.movieURL).count)"
            )
            if linked.count != 1 { fail("the chosen group was not added to the open group") }
            if linked.first?.ranges?.isEmpty != false {
                fail("the linked group resolves to no range")
            }
            if ExportJoin.pieces(groups: targetGroups, movie: target.movieURL).isEmpty {
                fail("the linked group makes no playable piece")
            }
            if !session.moveToMovie(target.movieURL) || session.selectedVideoID != target.movieURL {
                fail("selecting the linked movie does not open it")
            }
        } else {
            fail("no linkable video with a saved group, or no checkout for the scratch copy")
        }
        print("self-check-link-picker \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// The scratch folder the link check writes its copy into: inside the checkout, never beside
    /// the delivery and never in a system temporary directory.
    static func linkPickerScratch() -> URL? {
        guard let checkout = BGMLibraryModel.checkout else { return nil }
        return checkout.appending(path: "edits/work/link-picker-check/\(UUID().uuidString)")
    }

    /// The movie and, optionally, the preset `arguments` ask to check for a stored subtitle
    /// preset. Naming a preset stores it beside the movie first, through the same store the 字幕
    /// window writes, so a written preset is read back and drawn from that one record.
    static func subtitlePresetMovie(_ arguments: [String]) -> (movie: URL, preset: String?)? {
        guard let flag = arguments.firstIndex(of: "--self-check-subtitle-preset") else {
            return nil
        }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        guard !path.isEmpty else { return nil }
        let preset = arguments.indices.contains(flag + 2) ? arguments[flag + 2] : ""
        return (URL(fileURLWithPath: path), preset.isEmpty ? nil : preset)
    }

    /// `--self-check-subtitle-preset MOVIE [PRESET-ID]`: the preset stored beside `movie`
    /// (`<stem>.subtitle-preset.json`) must name a registered preset whose stored style and
    /// colours are the ones the viewer draws and the plan writer reads. A missing or unknown
    /// preset is a failure, not a fallback (user, 2026-11-23).
    static func subtitlePresetCheck(movie: URL, preset chosen: String? = nil) -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let url = SubtitlePresetStore.url(beside: movie)
        if let chosen {
            guard let preset = SubtitlePresets.preset(chosen) else {
                print(
                    "self-check-subtitle-preset FAIL no registered preset \(chosen)"
                        + " (catalog=\(SubtitlePresets.all.count))")
                return 5
            }
            do {
                try SubtitlePresetStore.save(SubtitlePresetSelection(preset), beside: movie)
                print("self-check-subtitle-preset wrote \(preset.id) to \(url.lastPathComponent)")
            } catch {
                print("self-check-subtitle-preset FAIL cannot store the preset: \(error)")
                return 6
            }
        }
        let stored: SubtitlePresetSelection?
        do {
            stored = try SubtitlePresetStore.load(beside: movie)
        } catch {
            print(
                "self-check-subtitle-preset FAIL \(url.lastPathComponent) is unreadable: \(error)")
            return 1
        }
        guard let stored else {
            print(
                "self-check-subtitle-preset FAIL no preset stored beside \(movie.lastPathComponent)"
                    + " (catalog=\(SubtitlePresets.all.count), default=\(SubtitlePresets.defaultID))"
            )
            return 2
        }
        guard let preset = stored.resolved else {
            print(
                "self-check-subtitle-preset FAIL unknown preset \(stored.preset)"
                    + " (catalog=\(SubtitlePresets.all.count))")
            return 3
        }
        do {
            try stored.style.validate()
        } catch {
            print("self-check-subtitle-preset FAIL stored style is invalid: \(error)")
            return 4
        }
        let matches = preset.appliedStyle == stored.style
        print(
            "self-check-subtitle-preset preset=\(preset.id) name=\(preset.name)"
                + " kind=\(preset.kind.rawValue) font=\(stored.style.fontName)"
                + "@\(stored.style.fontSize) colours=\(stored.colours.top)→\(stored.colours.bottom)"
                + " gradient=\(stored.colours.gradient) shadow=\(stored.colours.shadow)"
                + " matches=\(matches)")
        let failures = matches ? 0 : 1
        if !matches {
            print("self-check-subtitle-preset FAIL the stored style is not the preset's")
        }
        print("self-check-subtitle-preset \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// `--self-check-subtitle-delete`: the 字幕 window deletes an added preset from its row's
    /// right-click menu and from a left swipe, both through `CaptionsModel.removePreset`, which
    /// must drop the preset and leave a shipped one alone (user, 2026-11-24).
    static func subtitleDeleteRequested(_ arguments: [String]) -> Bool {
        arguments.contains("--self-check-subtitle-delete")
    }

    /// Deletes through the model call the menu and the swipe share, in a scratch defaults suite,
    /// so the check measures that path and never touches the person's own presets.
    static func subtitleDeleteCheck() -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let suite = "self-check-subtitle-delete-\(UUID().uuidString)"
        guard let defaults = UserDefaults(suiteName: suite) else {
            print("self-check-subtitle-delete FAIL no scratch defaults\(suite)")
            return 2
        }
        defer { defaults.removePersistentDomain(forName: suite) }
        var draft = SubtitlePresetDraft(SubtitlePresets.standard)
        draft.name = "セルフチェック"
        let added = draft.preset(id: "custom-self-check")
        UserSubtitlePresets.add(added, to: defaults)
        let captions = CaptionsModel(defaults: defaults)
        var failures = 0
        if !UserSubtitlePresets.isRemovable(added.id, from: defaults) {
            print("self-check-subtitle-delete FAIL the added preset is not deletable")
            failures += 1
        }
        if UserSubtitlePresets.isRemovable(SubtitlePresets.defaultID, from: defaults) {
            print("self-check-subtitle-delete FAIL a shipped preset claims to be deletable")
            failures += 1
        }
        captions.removePreset(id: added.id, from: defaults)
        if UserSubtitlePresets.presets(from: defaults).contains(where: { $0.id == added.id }) {
            print("self-check-subtitle-delete FAIL \(added.id) is still listed after the delete")
            failures += 1
        }
        captions.removePreset(id: SubtitlePresets.defaultID, from: defaults)
        if SubtitlePresets.preset(SubtitlePresets.defaultID)?.id != SubtitlePresets.defaultID {
            print("self-check-subtitle-delete FAIL the shipped style 20 is gone")
            failures += 1
        }
        print(
            "self-check-subtitle-delete added=\(added.id)"
                + " remaining=\(UserSubtitlePresets.presets(from: defaults).count)"
                + " shipped=\(SubtitlePresets.preset(SubtitlePresets.defaultID)?.id ?? "missing")")
        print("self-check-subtitle-delete \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// The movie `arguments` ask to check, if they ask for the join check at all.
    static func joinMovie(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-join") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        return path.isEmpty ? nil : URL(fileURLWithPath: path)
    }

    /// The library `--self-check-join MOVIE [LIBRARY]` asks the order to be checked against.
    static func joinLibrary(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-join") else { return nil }
        let path = arguments.indices.contains(flag + 2) ? arguments[flag + 2] : ""
        return path.isEmpty ? nil : URL(fileURLWithPath: path)
    }

    /// The movie, folder and optional group `arguments` ask to export-check, if they ask for it
    /// at all. Naming a group exports that group alone, which is how a delivery made from one
    /// group is written again without the other groups' ranges (user, 2026-11-21).
    static func exportMovie(_ arguments: [String]) -> (movie: URL, folder: URL, group: String?)? {
        guard let flag = arguments.firstIndex(of: "--self-check-export") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        let folder = arguments.indices.contains(flag + 2) ? arguments[flag + 2] : ""
        let group = arguments.indices.contains(flag + 3) ? arguments[flag + 3] : ""
        guard !path.isEmpty, !folder.isEmpty else { return nil }
        return (
            URL(fileURLWithPath: path), URL(fileURLWithPath: folder, isDirectory: true),
            group.isEmpty ? nil : group
        )
    }

    /// Writes `movie`'s saved groups in the export panel's 順に再生 order, with the BGM the app
    /// mixes, so the written audio is measured instead of guessed: `--self-check-export MOVIE
    /// FOLDER` exits 0 only when the whole join was written.
    static func exportCheck(movie: URL, folder: URL, group: String? = nil) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let saved = LoopClipFiles.savedGroups(of: movie)
        let groups = group.map { name in saved.filter { $0.name == name } } ?? saved
        let pieces = ExportJoin.pieces(groups: groups, movie: movie)
        print(
            "self-check-export movie=\(movie.lastPathComponent) groups=\(groups.count) pieces=\(pieces.count)"
        )
        guard !pieces.isEmpty else {
            print("self-check-export FAIL no saved groups with ranges")
            return 2
        }
        guard let captions = (try? DeliveryCaptions.load(movie: movie)) ?? nil else {
            print("self-check-export FAIL the delivery's caption plan is unreadable")
            return 3
        }
        let own = pieces.filter { $0.movie == movie }.flatMap(\.ranges)
        let images = own.compactMap(\.imagePath)
        let missing = ExportModel.missingImages(ranges: own, movie: movie)
        let drawn = ExportModel.registeredStandIns(
            ranges: own, movie: movie, plan: captions.plan, anchor: .center,
            rate: ExportModel.standInRate(canvas: 0, plan: captions.plan))
        print(
            "self-check-export images=\(images.count) missing=\(missing.count) standIns=\(drawn.count) rate=\(captions.plan.rate)"
        )
        guard missing.isEmpty else {
            print(
                "self-check-export FAIL the clip images are not beside the movie: \(missing.joined(separator: ", "))"
            )
            return 5
        }
        guard images.isEmpty || !drawn.isEmpty else {
            print("self-check-export FAIL \(images.count) images are registered but none is drawn")
            return 6
        }
        let leftovers = ExportHighQuality.leftovers(in: movie.deletingLastPathComponent())
        guard leftovers.isEmpty else {
            print(
                "self-check-export FAIL a high-quality pass left its job behind: \(leftovers.joined(separator: ", "))"
            )
            return 7
        }
        let processes = await BGMLibraryModel.run(
            URL(fileURLWithPath: "/bin/ps"), ["-axo", "pid,ppid,command"],
            in: URL(fileURLWithPath: NSTemporaryDirectory()),
            environment: ["PATH": "/usr/bin:/bin"])
        let orphans = ExportHighQuality.orphaned(processes.output)
        guard orphans.isEmpty else {
            print("self-check-export FAIL a high-quality pass is still running with no app: \(orphans)")
            return 8
        }
        let look = SavedCaptionLook.saved(for: movie)
        // The join's loop is fixed before it runs, so the written export records the loop its bed
        // wraps in: the export check reads it and holds the bed to it (user, 2026-11-21).
        let music = try? await (VideoBGMModel.music(for: movie, ranges: own))?
            .fitted(seconds: ExportModel.joinSeconds(pieces))
        // The groups' own bed settings travel with the join, so the written audio is measured
        // against what the groups ask for (user, 2026-11-26).
        let bed = groups.flatMap { ExportModel.bgmSegments($0) }
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let output = folder.appending(
            path: movie.deletingPathExtension().lastPathComponent + "-join.mp4")
        try? FileManager.default.removeItem(at: output)
        let job = ExportJob(
            movie: movie, plan: captions.plan,
            ranges: own.map {
                CaptionExportRange(start: $0.start, end: $0.end, speakerMuted: $0.speakerMuted)
            },
            fill: look?.fill(plan: captions.plan), shadow: look?.shadow,
            speakerFills: look?.speakerFills(plan: captions.plan) ?? [:], nameplate: nil,
            // The clip images travel in the job, so the checked movie holds them; counting
            // them here without writing them checked nothing (user, 2026-11-23).
            standIns: drawn,
            allowBurned: false, output: output, music: music?.segmenting(bed))
        do {
            try await ExportModel.join(
                pieces, job: job, output: output, jingle: nil,
                progress: { _, _ in }, finish: {})
        } catch {
            print("self-check-export FAIL \(error)")
            return 4
        }
        print(
            "self-check-export wrote \(output.path) music=\(music?.file.lastPathComponent ?? "none") ranges=\(own.map { "\($0.start)-\($0.end)" }.joined(separator: ","))"
        )
        if let music {
            let mark = BGMMark(file: music.file.path(percentEncoded: false), loop: music.fit)
            try? JSONEncoder().encode(mark).write(to: LoopClipFiles.bgmMark(of: output))
        }
        print("self-check-export PASS")
        return 0
    }

    /// The movie, group and folder `arguments` ask to group-export-check, if they ask for it.
    static func groupExportMovie(_ arguments: [String])
        -> (movie: URL, group: String, folder: URL, sourceResolution: Bool, inLibrary: Bool,
            noReplace: Bool, upscale: Bool, noHighQuality: Bool, skipFaceGate: Bool)?
    {
        guard let flag = arguments.firstIndex(of: "--self-check-group-export") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        let group = arguments.indices.contains(flag + 2) ? arguments[flag + 2] : ""
        let folder = arguments.indices.contains(flag + 3) ? arguments[flag + 3] : ""
        guard !path.isEmpty, !group.isEmpty, !folder.isEmpty else { return nil }
        return (
            URL(fileURLWithPath: path), group, URL(fileURLWithPath: folder, isDirectory: true),
            // The check exports at 720p unless asked for the movie's own resolution, which is
            // what a delivery of the source's picture needs (user, 2026-11-26).
            arguments.contains("--source-resolution"),
            // `-` as the folder means the 書き出し button's own place: the loop library's folder
            // and name, so the file judged here is the delivery the app itself would write
            // (user, 2026-12-02).
            folder == "-",
            // A second write only proves Replace: a delivery that needs the high-quality pass
            // once says so instead of paying for that pass twice (user, 2026-11-30).
            arguments.contains("--no-replace"),
            // The pass's own larger picture as the deliverable, without the 720p switch's
            // downscale, which the check used to make unreachable (user, 2026-11-30).
            arguments.contains("--upscale"),
            // A delivery judged before its quality pass: 720p with 高画質化 off, which the
            // check used to make unreachable (user, 2026-12-03).
            arguments.contains("--no-high-quality"),
            // The plan's own placement can be known wrong already: the run then measures the
            // written file instead of stopping on that report (agent, 2026-12-03).
            arguments.contains("--skip-face-gate")
        )
    }

    /// Writes the named group through `ExportModel.export` — the 書き出し button's own path, high-quality pass
    /// included — and judges the written movie: its ranges are that group's alone and the delivered
    /// picture is the height the 720p switch asks for. Every group used to be written under the
    /// chosen group's captions, and an enabled high-quality pass skipped itself (user, 2026-11-23).
    static func groupExportCheck(
        movie: URL, group: String, folder: URL, sourceResolution: Bool = false,
        inLibrary: Bool = false, noReplace: Bool = false, upscale: Bool = false,
        noHighQuality: Bool = false, skipFaceGate: Bool = false
    ) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let saved = LoopClipFiles.savedGroups(of: movie).filter { $0.name == group }
        let expected = ExportJoin.pieces(groups: saved, movie: movie)
        guard !expected.isEmpty else {
            print("self-check-group-export FAIL no saved group named \(group) with ranges")
            return 2
        }
        let model = ExportModel()
        model.open(movie)
        guard let index = model.groups.firstIndex(where: { $0.name == group }) else {
            print("self-check-group-export FAIL the panel has no group named \(group)")
            return 3
        }
        model.selectGroup(at: index)
        model.highQuality = !sourceResolution && !noHighQuality
        model.outputs720p = !sourceResolution && !upscale
        let chosen = model.pieces()
        print(
            "self-check-group-export group=\(group) pieces=\(chosen.count) seconds=\(Self.seconds(chosen)) saved=\(Self.seconds(expected)) muted=\(chosen.flatMap(\.ranges).filter(\.speakerMuted).count)"
        )
        let chosenStarts = chosen.map { $0.ranges.map(\.start) }
        let expectedStarts = expected.map { $0.ranges.map(\.start) }
        guard chosenStarts == expectedStarts else {
            print("self-check-group-export FAIL the panel writes other groups' ranges")
            return 4
        }
        let captions = CaptionsModel()
        captions.open(movie)
        for _ in 0..<120 where captions.captions == nil {
            try? await Task.sleep(for: .milliseconds(250))
        }
        let own = chosen.filter { $0.movie == movie }.flatMap(\.ranges)
        // The button's own switches decide whether the bed goes in, so a panel left with BGM off
        // fails here instead of passing on a bed the button would not have mixed.
        print(
            "self-check-group-export includesBGM=\(model.includesBGM) loopsBGM=\(model.loopsBGM)"
        )
        let music =
            model.includesBGM
            ? try? await (VideoBGMModel.music(for: movie, ranges: own))?
                .looping(model.loopsBGM)
                .fitted(seconds: ExportModel.joinSeconds(chosen))
            : nil
        let musicWithBGM = ExportModel.withBGM(music, saved.first)
        // A button that says BGM in must mix a bed: a nil bed here is the export the user heard
        // without its music, so it fails instead of measuring nothing (user, 2026-12-02).
        print(
            "self-check-group-export bed="
                + (musicWithBGM.map {
                    "\($0.file.lastPathComponent) gain=\(String(format: "%.2f", $0.gain))"
                } ?? "none"))
        if model.includesBGM, music == nil, !(saved.first?.bgm.off ?? false) {
            print("self-check-group-export FAIL includesBGM is on but no bed resolved")
            return 5
        }
        // Two defects the viewer reported are arithmetic on the plan, so the check names the
        // offending frames instead of a person finding them in a frame (user, 2026-12-01): an
        // icon drawn where its speaker has no caption, and a caption drawn over a face.
        // The gate must judge the placement the export draws: `placed` is only filled by the
        // viewer's refresh, so a path that never refreshed skipped every check below and passed
        // silently (measured 2026-12-01). It is resolved here instead, and a plan that cannot be
        // placed fails rather than skipping the gate.
        let placed =
            captions.placed
            ?? captions.captions.flatMap { source in
                try? CaptionPlacement.resolve(
                    plan: source.plan, layout: captions.layout, faces: source.faces)
            }
        guard let placed else {
            print(
                "self-check-group-export FAIL the captions could not be placed: "
                    + (captions.placementIssue ?? "no plan"))
            return 14
        }
        do {
            // The check judges the movie this export writes: a title outside the group's ranges is
            // not on screen, so it cannot fail the delivery (みらいちゃ's 17:27 block is not in
            // group 1).
            let written = own.map {
                Int(($0.start * Double(placed.rate)).rounded())
                    ..< Int(($0.end * Double(placed.rate)).rounded())
            }
            let orphanIcons = CaptionChecks.iconsWithoutCaptions(
                captions.spanIcons, plan: placed, within: written)
            print(
                "self-check-group-export icons-without-caption="
                    + (orphanIcons.isEmpty
                        ? "none" : orphanIcons.map(String.init).joined(separator: ",")))
            guard orphanIcons.isEmpty else {
                print(
                    "self-check-group-export FAIL an icon shows where its speaker has no caption")
                return 11
            }
            let overFaces = CaptionChecks.captionsOverFaces(
                plan: placed, faces: captions.captions?.faces, within: written)
            print(
                "self-check-group-export captions-over-face="
                    + (overFaces.isEmpty
                        ? "none" : overFaces.map(String.init).joined(separator: ",")))
            func oneDecimal(_ value: Double) -> String { String(format: "%.1f", value) }
            for miss in CaptionChecks.faceMisses(
                plan: placed, faces: captions.captions?.faces, within: written)
            {
                let block =
                    "\(oneDecimal(miss.top))..\(oneDecimal(miss.bottom))"
                    + "x\(oneDecimal(miss.left))..\(oneDecimal(miss.right))"
                let face =
                    "\(oneDecimal(miss.faceX)),\(oneDecimal(miss.faceY))"
                    + "+\(oneDecimal(miss.faceWidth))x\(oneDecimal(miss.faceHeight))"
                print(
                    "self-check-group-export face-miss frame=\(miss.frame)"
                        + " faceFrame=\(miss.faceFrame) block=\(block) face=\(face)")
            }
            guard overFaces.isEmpty || skipFaceGate else {
                print("self-check-group-export FAIL a caption is drawn over a face")
                return 12
            }
            if skipFaceGate, !overFaces.isEmpty {
                print("self-check-group-export face-gate=skipped \(overFaces.count) frames")
            }
            // A caption escaping the plan's safe zone on any side is arithmetic too, so the export
            // fails here naming the frames instead of shipping a clipped row (user, 2026-12-01).
            let misses = CaptionChecks.safeZoneMisses(plan: placed, within: written)
            print(
                "self-check-group-export captions-outside-safe-zone="
                    + (misses.isEmpty
                        ? "none" : misses.map { String($0.frame) }.joined(separator: ",")))
            for miss in misses {
                print(
                    "self-check-group-export safe-zone-miss frame=\(miss.frame)"
                        + " top=\(String(format: "%.1f", miss.top))"
                        + " bottom=\(String(format: "%.1f", miss.bottom))"
                        + " left=\(String(format: "%.1f", miss.left))"
                        + " right=\(String(format: "%.1f", miss.right))"
                        + " speaker=\(miss.speaker ?? "-")"
                        + " size=\(String(format: "%.1f", miss.size))"
                        + " text=\(miss.text)")
            }
            guard misses.isEmpty else {
                print("self-check-group-export FAIL a caption leaves the safe zone")
                return 13
            }
        }
        // `-` writes where the 書き出し button puts a loop clip, so the file measured here is the
        // delivery the app itself would have written, name and library record included.
        let first = chosen.first?.ranges.first?.start ?? 0
        let output =
            inLibrary
            ? (LoopClipFiles.output(movie: movie, recordingID: nil, start: first)
                ?? folder.appending(path: "-group-\(group).mp4"))
            : folder.appending(
                path: movie.deletingPathExtension().lastPathComponent + "-group-\(group).mp4")
        try? FileManager.default.createDirectory(
            at: output.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? FileManager.default.removeItem(at: output)
        for suffix in [".srt", ".bgm.json"] {
            try? FileManager.default.removeItem(at: DeliveryCaptions.sibling(of: output, suffix))
        }
        model.export(to: output, captions: captions, music: musicWithBGM, cues: [])
        guard model.isExporting else {
            print(
                "self-check-group-export FAIL the export never started: \(model.status ?? "no status")"
            )
            return 5
        }
        while model.isExporting { try? await Task.sleep(for: .seconds(1)) }
        print("self-check-group-export status \(model.status ?? "none")")
        guard let written = model.finished else {
            print("self-check-group-export FAIL nothing was written")
            return 6
        }
        // The save panel's Replace answer writes over the file it found: macOS no longer deletes
        // that file itself, so the same group is written again onto the file just made (user,
        // 2026-11-29).
        if !noReplace {
            model.export(
                to: output, captions: captions, music: musicWithBGM, cues: [], replacing: true)
            guard model.isExporting else {
                print(
                    "self-check-group-export FAIL Replace refused the file it found: \(model.status ?? "no status")"
                )
                return 8
            }
            while model.isExporting { try? await Task.sleep(for: .seconds(1)) }
            guard model.finished == output else {
                print("self-check-group-export FAIL Replace wrote nothing: \(model.status ?? "none")")
                return 9
            }
            print("self-check-group-export replace PASS \(output.lastPathComponent)")
        }
        let asset = AVURLAsset(url: written)
        guard let track = try? await asset.loadTracks(withMediaType: .video).first,
            let size = try? await track.load(.naturalSize),
            let seconds = try? await asset.load(.duration).seconds
        else {
            print("self-check-group-export FAIL \(written.lastPathComponent) cannot be read")
            return 7
        }
        let short = Int(min(size.width, size.height).rounded())
        // The 720p switch decides the delivered picture: it is made from the high-quality pass's larger one
        // (user, 2026-11-30). The high-quality pass is a quality pass, so it must run before that write —
        // a 720p export that skipped it is the bug this check names.
        // The delivered picture is the 720p switch's, else the high-quality pass's own edge when it
        // ran, else the movie's own: judging against 1080 named a real 2160 delivery a failure
        // (user, 2026-11-30).
        let asked = model.outputs720p ? 720 : (model.qualityEdge ?? ExportHighQuality.shortEdge)
        print(
            "self-check-group-export high-quality pass edge=\(model.qualityEdge.map(String.init) ?? "none") applied=\(model.highQualityApplied) asked=\(asked)p")
        // The export may snap a boundary to a pause, and a crossfade shortens the join by its own
        // length: a file no shorter than the ranges means the transition never reached it
        // (user, 2026-11-23).
        let pieces = model.pieces()
        let durations = pieces.map(\.seconds)
        let fades = pieces.indices.filter { index in
            index > 0 && ExportJoin.crossfade(pieces[index].transition ?? .cut) != nil
        }.map { ExportJoin.fade($0, pieces: pieces, durations: durations) }
        let shortened = fades.reduce(0, +)
        let wanted = ExportModel.joinSeconds(pieces) - shortened
        print(
            "self-check-group-export wrote \(written.path) size=\(Int(size.width))x\(Int(size.height)) seconds=\(String(format: "%.3f", seconds)) wanted=\(String(format: "%.3f", wanted)) fades=\(fades.map { String(format: "%.3f", $0) })"
        )
        guard short == asked else {
            print(
                "self-check-group-export FAIL the delivered short edge is \(short)p, not \(asked)p"
            )
            return 8
        }
        // The picture the 720p file was made from is the high-quality pass's, not the source's: a write that
        // never reached that edge is the bug this check names (user, 2026-11-30).
        if model.highQuality, BGMLibraryModel.checkout != nil {
            guard let edge = model.qualityEdge, edge >= ExportHighQuality.shortEdge else {
                print(
                    "self-check-group-export FAIL the \(asked)p file was made from \(model.qualityEdge.map(String.init) ?? "none")p, not the high-quality pass's \(ExportHighQuality.shortEdge)p"
                )
                return 8
            }
        }
        guard abs(seconds - wanted) <= 0.5 else {
            print(
                "self-check-group-export FAIL the written movie is \(seconds)s, not the group's \(wanted)s with its transitions"
            )
            return 9
        }
        // The audio of the written clip, segment by segment: a bed that faded out and back in at
        // every join cut it off at every other segment, which the settings never showed (user,
        // 2026-12-02).
        let measured = await SelfCheck.pieceLevels(written, pieces: pieces)
        for (index, low) in measured {
            print(
                "self-check-group-export audio segment=\(index)"
                    + " min=\(String(format: "%.1f", low))dB")
        }
        // Where each segment sits in the written movie: a dip is only a cut at a join, so the
        // log names the joins it judged (user, 2026-12-03).
        let begins = ExportJoin.bedStarts(pieces)
        for (index, start) in begins.enumerated() {
            print(
                "self-check-group-export span segment=\(index)"
                    + " from=\(String(format: "%.2f", start))s"
                    + " to=\(String(format: "%.2f", start + pieces[index].seconds))s")
        }
        let dips = SelfCheck.bedDips(
            await SelfCheck.rmsWindows(written, window: 0.25), starts: begins,
            lengths: pieces.map(\.seconds), pieces: pieces)
        guard dips.isEmpty else {
            print(
                "self-check-group-export FAIL the bed breaks inside segment "
                    + Set(dips.map(\.segment)).sorted().map(String.init).joined(separator: ","))
            return 10
        }
        print("self-check-group-export PASS")
        return 0
    }

    /// `--self-check-group-bgm-audio WORK`: a synthetic movie with a tone bed in a three-range
    /// group, written through the panel's own export, must keep the bed through every segment.
    /// The pre-fix export faded it out and back in at every join, so every other segment read as
    /// silence (user, 2026-12-02).
    static func groupBGMAudioRequest(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-group-bgm-audio") else {
            return nil
        }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        return path.isEmpty ? nil : URL(fileURLWithPath: path, isDirectory: true)
    }

    static func groupBGMAudioCheck(work: URL) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        try? FileManager.default.createDirectory(at: work, withIntermediateDirectories: true)
        let movie = work.appending(path: "self-check-bgm-audio.mp4")
        let tone = work.appending(path: "self-check-bgm-tone.m4a")
        let output = work.appending(path: "self-check-bgm-audio-group.mp4")
        for url in [movie, tone, output] { try? FileManager.default.removeItem(at: url) }
        _ = await runCapturing(
            ffmpegURL,
            [
                "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:r=30:d=18",
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-shortest",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                movie.path(percentEncoded: false),
            ])
        _ = await runCapturing(
            ffmpegURL,
            [
                "-y", "-f", "lavfi", "-i", "sine=frequency=440:r=48000:d=18",
                "-c:a", "aac", tone.path(percentEncoded: false),
            ])
        guard FileManager.default.fileExists(atPath: movie.path(percentEncoded: false)),
            FileManager.default.fileExists(atPath: tone.path(percentEncoded: false))
        else {
            print("self-check-group-bgm-audio FAIL could not make the synthetic movie and tone")
            return 2
        }
        let group = ExportGroup(
            name: "1",
            items: [0.0, 6.0, 12.0].map { .range(ExportRange(start: $0, end: $0 + 6)) },
            // Segments long enough that a fade at a cut is a trough against the steady middle,
            // which is what the pre-fix export left at every join (user, 2026-12-02).
            bgmFadeSeconds: 1)
        LoopClipFiles.saveGroups([group], for: movie)
        let model = ExportModel()
        model.open(movie)
        // The synthetic picture is already small, so the high-quality pass switch stays off.
        model.highQuality = false
        model.outputs720p = false
        guard model.groups.firstIndex(where: { $0.name == "1" }) != nil else {
            print("self-check-group-bgm-audio FAIL the panel has no saved group")
            return 3
        }
        model.selectGroup(at: 0)
        let captions = CaptionsModel()
        captions.open(movie)
        // The bed the panel mixes: one file, its fades only where it starts and ends.
        let music = ExportModel.withBGM(
            CaptionExportMusic(file: tone, gain: 0.5, compressorEnabled: false, start: 0), group)
        model.export(to: output, captions: captions, music: music, cues: [])
        guard model.isExporting else {
            print(
                "self-check-group-bgm-audio FAIL the export never started: \(model.status ?? "no status")"
            )
            return 4
        }
        while model.isExporting { try? await Task.sleep(for: .seconds(1)) }
        guard let written = model.finished else {
            print(
                "self-check-group-bgm-audio FAIL nothing was written: \(model.status ?? "none")")
            return 5
        }
        let pieces = model.pieces()
        let measured = await SelfCheck.pieceLevels(written, pieces: pieces)
        for (index, low) in measured {
            print(
                "self-check-group-bgm-audio segment=\(index)"
                    + " min=\(String(format: "%.1f", low))dB")
        }
        guard measured.count == pieces.count else {
            print(
                "self-check-group-bgm-audio FAIL measured \(measured.count) of \(pieces.count) segments"
            )
            return 6
        }
        let dips = SelfCheck.bedDips(
            await SelfCheck.rmsWindows(written, window: 0.25),
            starts: ExportJoin.bedStarts(pieces), lengths: pieces.map(\.seconds), pieces: pieces)
        guard dips.isEmpty else {
            print(
                "self-check-group-bgm-audio FAIL the bed breaks inside segment "
                    + Set(dips.map(\.segment)).sorted().map(String.init).joined(separator: ","))
            return 7
        }
        // A bed that never reached the write reads as silence in every segment, which the dip
        // check cannot see because it judges each segment against its own median (user,
        // 2026-12-03).
        let silent = SelfCheck.silentSegments(measured, pieces: pieces)
        guard silent.isEmpty else {
            print(
                "self-check-group-bgm-audio FAIL the bed is silent in segment "
                    + silent.map {
                        "\($0.index) (\(String(format: "%.1f", $0.level))dB)"
                    }.joined(separator: ","))
            return 8
        }
        print("self-check-group-bgm-audio PASS")
        return 0
    }

    /// `--self-check-group-audio MOVIE GROUP WRITTEN`: judges an already written group clip's bed
    /// segment by segment, so a delivery can be measured without writing it again (user,
    /// 2026-12-02).
    static func groupAudioRequest(_ arguments: [String])
        -> (movie: URL, group: String, written: URL)?
    {
        guard let flag = arguments.firstIndex(of: "--self-check-group-audio") else { return nil }
        let movie = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        let group = arguments.indices.contains(flag + 2) ? arguments[flag + 2] : ""
        let written = arguments.indices.contains(flag + 3) ? arguments[flag + 3] : ""
        guard !movie.isEmpty, !group.isEmpty, !written.isEmpty else { return nil }
        return (URL(fileURLWithPath: movie), group, URL(fileURLWithPath: written))
    }

    static func groupAudioCheck(movie: URL, group: String, written: URL) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let saved = LoopClipFiles.savedGroups(of: movie).filter { $0.name == group }
        let pieces = ExportJoin.pieces(groups: saved, movie: movie)
        guard !pieces.isEmpty else {
            print("self-check-group-audio FAIL no saved group named \(group) with ranges")
            return 2
        }
        let measured = await SelfCheck.pieceLevels(written, pieces: pieces)
        for (index, low) in measured {
            print(
                "self-check-group-audio segment=\(index)"
                    + " min=\(String(format: "%.1f", low))dB")
        }
        guard measured.count == pieces.count else {
            print(
                "self-check-group-audio FAIL measured \(measured.count) of \(pieces.count) segments"
            )
            return 3
        }
        let starts = ExportJoin.bedStarts(pieces)
        let dips = SelfCheck.bedDips(
            await SelfCheck.rmsWindows(written, window: 0.25), starts: starts,
            lengths: pieces.map(\.seconds), pieces: pieces)
        for dip in dips {
            print(
                "self-check-group-audio segment=\(dip.segment) at=\(String(format: "%.2f", dip.at))s"
                    + " level=\(String(format: "%.1f", dip.level))dB DIPS")
        }
        guard dips.isEmpty else {
            print(
                "self-check-group-audio FAIL the bed breaks inside segment "
                    + Set(dips.map(\.segment)).sorted().map(String.init).joined(separator: ","))
            return 4
        }
        let silent = SelfCheck.silentSegments(measured, pieces: pieces)
        guard silent.isEmpty else {
            print(
                "self-check-group-audio FAIL the bed is silent in segment "
                    + silent.map {
                        "\($0.index) (\(String(format: "%.1f", $0.level))dB)"
                    }.joined(separator: ","))
            return 5
        }
        print("self-check-group-audio PASS")
        return 0
    }

    /// The movie and optional SRT `arguments` ask to check for deleted captions.
    static func captionDeletionsRequest(_ arguments: [String]) -> (movie: URL, srt: URL?)? {
        guard let flag = arguments.firstIndex(of: "--self-check-caption-deletions") else {
            return nil
        }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        let srt = arguments.indices.contains(flag + 2) ? arguments[flag + 2] : ""
        guard !path.isEmpty else { return nil }
        return (URL(fileURLWithPath: path), srt.isEmpty ? nil : URL(fileURLWithPath: srt))
    }

    /// The movie and optional SRT `arguments` ask to check saved caption edits.
    /// The movie `arguments` ask to live-edit-check, if they ask for it.
    static func captionEditLiveRequest(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-caption-edit-live") else {
            return nil
        }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        return path.isEmpty ? nil : URL(fileURLWithPath: path)
    }

    static func captionEditLiveSeconds(_ arguments: [String]) -> Double {
        guard let flag = arguments.firstIndex(of: "--self-check-caption-edit-live"),
            arguments.indices.contains(flag + 2), let seconds = Double(arguments[flag + 2])
        else { return 628.0 }
        return seconds
    }

    /// A scratch copy of `movie`'s caption sidecars beside a link to the movie, so a check that
    /// saves edits exactly as the sheet does cannot change the delivery it checks (user,
    /// 2026-11-24: the live check left a deleted caption in the delivery's own saved edits).
    static func captionEditScratch(of movie: URL) throws -> URL {
        let folder = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
            .appending(path: "edits/work/caption-edits-check/live", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let scratch = folder.appending(path: movie.lastPathComponent)
        try? FileManager.default.removeItem(at: scratch)
        try FileManager.default.createSymbolicLink(at: scratch, withDestinationURL: movie)
        for suffix in [
            ".captions.json", CaptionEdits.suffix, ".caption-edits.recovery.json", ".srt",
        ] {
            let from = DeliveryCaptions.sibling(of: movie, suffix)
            let to = DeliveryCaptions.sibling(of: scratch, suffix)
            try? FileManager.default.removeItem(at: to)
            guard FileManager.default.fileExists(atPath: from.path) else { continue }
            try FileManager.default.copyItem(at: from, to: to)
        }
        return scratch
    }

    /// `--self-check-caption-edit-live MOVIE [SECONDS]`: saves an edit exactly as the 字幕を編集
    /// sheet does and asserts the open player draws it, without reopening the movie. A cold open
    /// already applies saved edits, so only this path covers what the user does (user,
    /// 2026-11-24: their own saved edit was still drawn as the old text).
    static func captionEditLiveCheck(movie delivery: URL, seconds: Double) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let movie: URL
        do {
            movie = try captionEditScratch(of: delivery)
        } catch {
            print(
                "self-check-caption-edit-live FAIL cannot make a scratch copy of "
                    + delivery.lastPathComponent + ": \(error)")
            return 1
        }
        let model = CaptionsModel()
        model.open(movie)
        for _ in 0..<120 where model.captions == nil {
            try? await Task.sleep(for: .milliseconds(250))
        }
        guard let plan = model.captions?.plan else {
            print(
                "self-check-caption-edit-live FAIL no readable plan beside "
                    + movie.lastPathComponent)
            return 2
        }
        let rate = Double(max(plan.rate, 1))
        let frame = Int(seconds * rate)
        let unbroken = { (text: String) in String(text.filter { $0 != "\n" }) }
        let drawnAt = { () -> String in
            guard let placed = model.overlaySettings.plan else { return "<nothing placed>" }
            return unbroken(
                placed.titles.filter { $0.startFrame <= frame && frame < $0.endFrame }
                    .map(\.text).joined())
        }
        let before = drawnAt()
        let draft: CaptionEditDraft
        do {
            draft = try CaptionEditDraft(movie: movie, seconds: seconds)
        } catch {
            print("self-check-caption-edit-live FAIL cannot open the edit sheet: \(error)")
            return 3
        }
        guard
            let index = draft.lines.firstIndex(where: {
                $0.title.startFrame <= frame && frame < $0.title.endFrame
            })
        else {
            print("self-check-caption-edit-live FAIL the sheet lists no caption at \(seconds)s")
            return 4
        }
        let sentinel = "ライブ編集の確認"
        draft.lines[index].text = sentinel
        guard draft.save() else {
            print("self-check-caption-edit-live FAIL the edit was not saved: \(draft.issue ?? "")")
            return 5
        }
        model.reload()
        var after = drawnAt()
        for _ in 0..<60 where after != sentinel {
            try? await Task.sleep(for: .milliseconds(250))
            after = drawnAt()
        }
        print("self-check-caption-edit-live before=\(before) after=\(after) saved=\(sentinel)")
        guard after == sentinel else {
            print(
                "self-check-caption-edit-live FAIL the open player still draws \"\(after)\" "
                    + "after saving \"\(sentinel)\"")
            return 6
        }
        // The list above the video is `PlaybackSession.listedCues`; it must show the edit too.
        let srtURL = DeliveryCaptions.sibling(of: movie, ".srt")
        let source = (try? TranscriptSRT.cues(contentsOf: srtURL)) ?? []
        let listed = PlaybackSession.listedCues(beside: movie, source: source)
        let listedAt = unbroken(
            listed.filter { $0.startSeconds <= seconds && seconds <= $0.endSeconds }
                .map(\.text).joined())
        print("self-check-caption-edit-live listed=\(listedAt)")
        guard listedAt.contains(sentinel) else {
            print(
                "self-check-caption-edit-live FAIL the list above the video still says "
                    + "\"\(listedAt)\" after saving \"\(sentinel)\"")
            return 7
        }
        print("self-check-caption-edit-live PASS the open player draws the edit as it is saved")
        // 2. Deleting the same caption must take it off the screen and out of the list, while the
        // movie stays open (user, 2026-11-24: a deleted caption was still displayed).
        let deletion: CaptionEditDraft
        do {
            deletion = try CaptionEditDraft(movie: movie, seconds: seconds)
        } catch {
            print("self-check-caption-edit-live FAIL cannot reopen the edit sheet: \(error)")
            return 8
        }
        guard
            let deleting = deletion.lines.first(where: {
                $0.title.startFrame <= frame && frame < $0.title.endFrame
            })
        else {
            print("self-check-caption-edit-live FAIL the sheet lists no caption to delete")
            return 9
        }
        deletion.deleteLine(deleting.id)
        guard deletion.save() else {
            print(
                "self-check-caption-edit-live FAIL the delete was not saved: \(deletion.issue ?? "")"
            )
            return 10
        }
        model.reload()
        var gone = drawnAt()
        for _ in 0..<60 where !gone.isEmpty {
            try? await Task.sleep(for: .milliseconds(250))
            gone = drawnAt()
        }
        let listedGone = unbroken(
            PlaybackSession.listedCues(
                beside: movie, source: (try? TranscriptSRT.cues(contentsOf: srtURL)) ?? []
            ).filter { $0.startSeconds <= seconds && seconds <= $0.endSeconds }.map(\.text).joined()
        )
        print("self-check-caption-edit-live deleted drawn=\"\(gone)\" listed=\"\(listedGone)\"")
        guard gone.isEmpty, !listedGone.contains(sentinel) else {
            print(
                "self-check-caption-edit-live FAIL the caption deleted while the movie stayed open "
                    + "is still shown: drawn=\"\(gone)\" listed=\"\(listedGone)\"")
            return 11
        }
        print("self-check-caption-edit-live PASS a deletion is drawn and listed as deleted")
        return 0
    }

    /// `--self-check-caption-batch MOVIE`: the 字幕を一括置換 sheet's own path on a scratch copy
    /// of the delivery — two replacements in a row, each previewed, written beside the plan and
    /// drawn by the open player, then undone one step at a time back to the text it started with
    /// (user, 2026-11-26).
    static func captionBatchRequest(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-caption-batch") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        return path.isEmpty ? nil : URL(fileURLWithPath: path)
    }

    static func captionBatchCheck(movie delivery: URL) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let movie: URL
        do {
            movie = try captionEditScratch(of: delivery)
        } catch {
            print(
                "self-check-caption-batch FAIL cannot make a scratch copy of "
                    + delivery.lastPathComponent + ": \(error)")
            return 1
        }
        let model = CaptionsModel()
        model.open(movie)
        for _ in 0..<120 where model.captions == nil {
            try? await Task.sleep(for: .milliseconds(250))
        }
        let draft: CaptionBatchDraft
        do {
            draft = try CaptionBatchDraft(movie: movie)
        } catch {
            print(
                "self-check-caption-batch FAIL no readable plan beside "
                    + movie.lastPathComponent + ": \(error)")
            return 2
        }
        draft.reload = { model.reload() }
        let unbroken = { (text: String) in String(text.filter { $0 != "\n" }) }
        guard let title = draft.plan.titles.first(where: { !$0.text.isEmpty }) else {
            print("self-check-caption-batch FAIL the plan has no caption to replace")
            return 3
        }
        let frame = (title.startFrame + title.endFrame) / 2
        let drawn = { () -> String in
            guard let placed = model.overlaySettings.plan else { return "<nothing placed>" }
            return unbroken(
                placed.titles.filter { $0.startFrame <= frame && frame < $0.endFrame }
                    .map(\.text).joined())
        }
        let started = draft.edits
        let original = unbroken(title.text)
        guard drawn() == original else {
            print(
                "self-check-caption-batch FAIL the player draws \"\(drawn())\", not \"\(original)\""
            )
            return 4
        }
        // 1. The preview names the title, where it is, and its text before and after.
        draft.find = original
        draft.replace = "一括置換その1"
        let preview = draft.changes
        print(
            "self-check-caption-batch preview=\(preview.count)"
                + " at=\(preview.first?.position(rate: draft.plan.rate) ?? "none")"
                + " before=\"\(preview.first?.before ?? "")\""
                + " after=\"\(preview.first?.after ?? "")\"")
        guard let change = preview.first, change.before == original,
            change.after == "一括置換その1", preview.count >= 1
        else {
            print("self-check-caption-batch FAIL the preview does not describe the replacement")
            return 5
        }
        // 2. Applying it writes the captions the open player draws.
        draft.apply()
        var first = drawn()
        for _ in 0..<60 where first != "一括置換その1" {
            try? await Task.sleep(for: .milliseconds(250))
            first = drawn()
        }
        print(
            "self-check-caption-batch applied=\"\(first)\" steps=\(draft.steps.count)"
                + " file=\(FileManager.default.fileExists(atPath: draft.url.path))")
        guard first == "一括置換その1", draft.steps.count == 1,
            FileManager.default.fileExists(atPath: draft.url.path)
        else {
            print("self-check-caption-batch FAIL the first replacement is not drawn and saved")
            return 6
        }
        // 3. A second replacement reads the text the first one wrote.
        draft.find = "一括置換その1"
        draft.replace = "一括置換その2"
        guard draft.changes.first?.before == "一括置換その1" else {
            print("self-check-caption-batch FAIL the second find does not see the first text")
            return 7
        }
        draft.apply()
        var second = drawn()
        for _ in 0..<60 where second != "一括置換その2" {
            try? await Task.sleep(for: .milliseconds(250))
            second = drawn()
        }
        guard second == "一括置換その2", draft.steps.count == 2 else {
            print(
                "self-check-caption-batch FAIL the second replacement is drawn as \"\(second)\""
                    + " with \(draft.steps.count) step(s)")
            return 8
        }
        // 4. Undo walks back one step at a time, the player following each step.
        draft.undo()
        var undone = drawn()
        for _ in 0..<60 where undone != "一括置換その1" {
            try? await Task.sleep(for: .milliseconds(250))
            undone = drawn()
        }
        print("self-check-caption-batch undo1=\"\(undone)\" steps=\(draft.steps.count)")
        guard undone == "一括置換その1", draft.steps.count == 1 else {
            print("self-check-caption-batch FAIL the first undo does not restore the first text")
            return 9
        }
        draft.undo()
        var back = drawn()
        for _ in 0..<60 where back != original {
            try? await Task.sleep(for: .milliseconds(250))
            back = drawn()
        }
        let restored = (try? CaptionEdits.load(beside: movie)) ?? .init()
        print(
            "self-check-caption-batch undo2=\"\(back)\" steps=\(draft.steps.count)"
                + " saved=\(restored == started)")
        guard back == original, draft.steps.isEmpty, restored == started else {
            print("self-check-caption-batch FAIL the second undo does not restore the saved edits")
            return 10
        }
        print("self-check-caption-batch PASS two replacements, each previewed, drawn and undone")
        return 0
    }

    static func captionEditsRequest(_ arguments: [String]) -> (movie: URL, srt: URL?)? {
        guard let flag = arguments.firstIndex(of: "--self-check-caption-edits") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        let srt = arguments.indices.contains(flag + 2) ? arguments[flag + 2] : ""
        guard !path.isEmpty else { return nil }
        return (URL(fileURLWithPath: path), srt.isEmpty ? nil : URL(fileURLWithPath: srt))
    }

    static func speakersRequest(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-speakers"),
            arguments.indices.contains(flag + 1), !arguments[flag + 1].isEmpty
        else { return nil }
        return URL(fileURLWithPath: arguments[flag + 1])
    }

    /// `--self-check-speakers MOVIE`: the Viewer's own path reads the delivery's speaker table and
    /// the labels beside the movie, and every caption the player is given names one of them — what
    /// a human's separation of the speakers is judged by (user, 2026-11-29).
    static func speakersCheck(movie: URL) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let model = CaptionsModel()
        model.open(movie)
        for _ in 0..<120 where model.captions == nil {
            try? await Task.sleep(for: .milliseconds(250))
        }
        guard let captions = model.captions else {
            print(
                "self-check-speakers FAIL the Viewer reads no plan beside "
                    + movie.lastPathComponent)
            return 2
        }
        let plan = captions.plan
        let speakers = plan.speakers ?? []
        var failures = 0
        if plan.version < 2 || speakers.count < 2 {
            print("self-check-speakers FAIL version=\(plan.version) speakers=\(speakers.count)")
            failures += 1
        }
        let ids = Set(speakers.map(\.id))
        let stray = plan.titles.filter { title in title.speaker.map { !ids.contains($0) } ?? false }
        if !stray.isEmpty {
            print(
                "self-check-speakers FAIL \(stray.count) captions name a speaker the plan has not")
            failures += 1
        }
        if model.speakers.map(\.id) != speakers.map(\.id) {
            print("self-check-speakers FAIL the Viewer draws \(model.speakers.count) of them")
            failures += 1
        }
        for speaker in speakers {
            let titles = plan.titles.filter { $0.speaker == speaker.id }.count
            print(
                "self-check-speakers speaker id=\(speaker.id) name=\(speaker.name)"
                    + " fill=\(speaker.colorBottom) titles=\(titles)")
        }
        let labels = DeliveryCaptions.sibling(of: movie, ".srt.speakers.json")
        let read =
            (try? JSONSerialization.jsonObject(with: Data(contentsOf: labels)))
            as? [String: Any]
        let table = read?["speakers"] as? [String: [String: Any]] ?? [:]
        for speaker in speakers where table[speaker.id]?["label"] as? String != speaker.name
            || table[speaker.id]?["color"] as? String != speaker.colorBottom
        {
            print("self-check-speakers FAIL \(labels.lastPathComponent) disagrees about \(speaker.id)")
            failures += 1
        }
        print(
            "self-check-speakers \(failures == 0 ? "PASS" : "FAIL")"
                + " speakers=\(speakers.count) captions=\(plan.titles.count)")
        return failures == 0 ? 0 : 1
    }

    /// `--write-caption-srt MOVIE`: rewrite the `.srt` beside the movie as its transcript with
    /// only the captions the viewer corrected merged in — the sidecar an export writes beside the
    /// movie it writes — so a revision built again from the source carries the saved edits
    /// (user, 2026-11-24: the sidecar kept the uncorrected transcript).
    static func writeCaptionSrtRequest(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--write-caption-srt"),
            arguments.indices.contains(flag + 1), !arguments[flag + 1].isEmpty
        else { return nil }
        return URL(fileURLWithPath: arguments[flag + 1])
    }

    static func writeCaptionSrt(movie: URL) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let plan: CaptionPlan
        do {
            guard let captions = try DeliveryCaptions.load(movie: movie) else {
                print("write-caption-srt FAIL no caption plan beside \(movie.lastPathComponent)")
                return 2
            }
            plan = captions.plan
        } catch {
            print("write-caption-srt FAIL cannot read the plan: \(error)")
            return 3
        }
        let srtURL = DeliveryCaptions.sibling(of: movie, ".srt")
        let source = (try? TranscriptSRT.cues(contentsOf: srtURL)) ?? []
        guard !source.isEmpty else {
            print("write-caption-srt FAIL no cues in \(srtURL.lastPathComponent)")
            return 4
        }
        let cues = LoopClipFiles.cues(from: plan, merging: source)
        let seconds = (try? await AVURLAsset(url: movie).load(.duration).seconds) ?? 0
        let text = LoopClipFiles.transcript(
            cues, ranges: [CaptionExportRange(start: 0, end: max(seconds, 0))])
        do {
            try Data(text.utf8).write(to: srtURL, options: .atomic)
        } catch {
            print("write-caption-srt FAIL cannot write \(srtURL.lastPathComponent): \(error)")
            return 5
        }
        let written = text.split(separator: "\n").filter { $0.contains(" --> ") }.count
        print(
            "write-caption-srt \(srtURL.lastPathComponent) cues=\(written) source=\(source.count)")
        return 0
    }

    /// `--self-check-caption-edits MOVIE [SRT]`: every saved edit of the movie's captions (new
    /// text, new speaker, a split into parts, a removal) must be in the captions the Viewer draws
    /// and — for the SRT given, the export sidecar — in the SRT. An edit that names no plan title
    /// is silently ignored and its caption comes back unchanged, which is what this reports
    /// (user, 2026-11-24: Group 2's edits were not reflected in the Viewer).
    static func captionEditsCheck(movie: URL, srt: URL?) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let planURL = DeliveryCaptions.planURL(for: movie)
        let plan: CaptionPlan
        do {
            plan = try CaptionPlan.decode(Data(contentsOf: planURL))
        } catch {
            print(
                "self-check-caption-edits FAIL no readable plan beside "
                    + "\(movie.lastPathComponent): \(error)")
            return 2
        }
        let edits: CaptionEdits
        do {
            edits = try CaptionEdits.load(beside: movie)
        } catch {
            print("self-check-caption-edits FAIL cannot read the edits: \(error)")
            return 3
        }
        let applied: [MotionCaptionTitle]
        do {
            applied = try edits.applied(to: plan).titles
        } catch {
            print("self-check-caption-edits FAIL the edits do not apply: \(error)")
            return 4
        }
        // The captions the Viewer draws: the plan as `CaptionsModel` places it, or the applied
        // plan when placing failed (the failure is printed either way).
        let model = CaptionsModel()
        model.open(movie)
        for _ in 0..<120 where model.captions == nil {
            try? await Task.sleep(for: .milliseconds(250))
        }
        var failures = 0
        if let issue = model.placementIssue {
            print("self-check-caption-edits FAIL the Viewer cannot place the captions: \(issue)")
            failures += 1
        }
        let drawn = model.placed?.titles ?? applied
        // What the player draws is `overlaySettings.plan`, a different value from `placed` in the
        // model; assert on it so the check covers the surface the user sees, not a lookalike.
        let playing = model.overlaySettings.plan?.titles ?? []
        let rate = Double(max(plan.rate, 1))
        let unbroken = { (text: String) in String(text.filter { $0 != "\n" }) }
        if playing.map({ unbroken($0.text) }) != drawn.map({ unbroken($0.text) }) {
            print(
                "self-check-caption-edits FAIL the player is given \(playing.count) captions "
                    + "that are not the \(drawn.count) the model placed")
            failures += 1
        }
        // The words the player puts on screen, as images: a caption drawn from the wrong text is
        // then visible in the report, not only compared inside the model (user, 2026-11-24).
        let drawEdited = { (stamp: (Int) -> String) in
            guard let playingPlan = model.overlaySettings.plan else { return }
            let settings = model.overlaySettings
            do {
                var overlay = try CaptionOverlay(
                    plan: playingPlan, style: settings.style, fill: settings.fill,
                    shadow: settings.shadow, speakerFills: settings.speakerFills)
                let folder = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
                    .appending(path: "edits/work/caption-edits-check")
                try FileManager.default.createDirectory(
                    at: folder, withIntermediateDirectories: true)
                for edit in edits.titles where edit.newText != nil || edit.removed == true {
                    let frame = edit.startFrame + 5
                    let layers = try overlay.layers(at: frame)
                    guard let image = layers.first?.image,
                        let data = NSBitmapImageRep(cgImage: image).representation(
                            using: .png, properties: [:])
                    else { continue }
                    let url = folder.appending(
                        path: "drawn-\(frame)-\(stamp(edit.startFrame)).png")
                    try? data.write(to: url)
                    print("self-check-caption-edits drew \(url.lastPathComponent)")
                }
            } catch {
                print("self-check-caption-edits FAIL cannot draw the captions: \(error)")
            }
        }
        let stamp = { (frame: Int) in
            let total = Int((Double(frame) / rate * 1000).rounded())
            return String(
                format: "%02d:%02d:%02d,%03d", total / 3_600_000, total / 60000 % 60,
                total / 1000 % 60, total % 1000)
        }
        drawEdited(stamp)
        // The drawn words over `start..<end`, joined: placing may wrap one caption into several.
        let drawnIn = { (start: Int, end: Int) in
            drawn.filter { $0.startFrame >= start && $0.startFrame < max(end, start + 1) }
                .sorted { $0.startFrame < $1.startFrame }.map { unbroken($0.text) }.joined()
        }
        let cues = srt.flatMap { try? TranscriptSRT.cues(contentsOf: $0) } ?? []
        // A cue says `text` at `seconds` when it covers that time and holds exactly those words:
        // the un-edited text is often a prefix of the edited one, so a substring is no proof.
        let covering = { (seconds: Double) in
            cues.filter { $0.startSeconds <= seconds + 0.001 && seconds <= $0.endSeconds + 0.001 }
        }
        let says = { (text: String, seconds: Double) in
            covering(seconds).contains { unbroken($0.text) == text }
        }
        let saysAt = { (seconds: Double) in
            covering(seconds).map { unbroken($0.text) }.joined(separator: " / ")
        }
        if let srt, cues.isEmpty {
            print(
                "self-check-caption-edits FAIL \(srt.lastPathComponent) has no cues to compare "
                    + "against the \(drawn.count) drawn captions")
            failures += 1
        }
        func report(_ edit: CaptionEdits.Title, _ what: String, _ said: String) {
            print(
                "self-check-caption-edits FAIL \(stamp(edit.startFrame)) "
                    + "\"\(unbroken(edit.text))\" \(what)\(said)")
            failures += 1
        }
        var checked = 0
        for edit in edits.titles {
            let changed =
                edit.newText != nil || edit.newSpeaker != nil || edit.parts != nil
                || edit.removed == true
            guard changed else { continue }
            checked += 1
            guard let matched = plan.titles.first(where: { edit.matches($0) }) else {
                let sameStart = plan.titles.contains {
                    $0.startFrame == edit.startFrame && $0.speaker == edit.speaker
                }
                report(
                    edit,
                    "names no plan title, so it is ignored and the caption is drawn unchanged",
                    sameStart ? " (its start and speaker name a title with other text)" : "")
                continue
            }
            if edit.removed == true {
                let words = unbroken(edit.text)
                if drawnIn(matched.startFrame, matched.endFrame) == words {
                    report(edit, "is drawn although it was removed", "")
                }
                continue
            }
            for part in edit.parts ?? [] {
                if drawnIn(part.startFrame, part.endFrame) != unbroken(part.text) {
                    report(
                        edit,
                        "is split into \"\(unbroken(part.text))\" at "
                            + "\(stamp(part.startFrame)) and that is not what is drawn there",
                        "")
                }
                if srt != nil,
                    !says(
                        unbroken(part.text), Double(part.startFrame) / rate)
                {
                    report(
                        edit,
                        "is split into \"\(unbroken(part.text))\" and the SRT says "
                            + "\"\(saysAt(Double(part.startFrame) / rate))\" at "
                            + "\(stamp(part.startFrame))", "")
                }
            }
            if edit.parts != nil { continue }
            let text = unbroken(edit.newText ?? edit.text)
            let words = drawnIn(matched.startFrame, matched.endFrame)
            if words != text {
                report(
                    edit,
                    "is edited to \"\(text)\" and the caption drawn at "
                        + "\(stamp(matched.startFrame)) says \"\(words)\"",
                    "")
            }
            if let speaker = edit.newSpeaker,
                !drawn.contains(where: {
                    $0.startFrame >= matched.startFrame && $0.startFrame < matched.endFrame
                        && $0.speaker == speaker
                })
            {
                report(edit, "is given the speaker \(speaker) and is not drawn for it", "")
            }
            if srt != nil,
                !says(text, Double(edit.startFrame) / rate)
            {
                report(
                    edit,
                    "is edited to \"\(text)\" and the SRT says "
                        + "\"\(saysAt(Double(edit.startFrame) / rate))\" at "
                        + "\(stamp(edit.startFrame))", "")
            }
        }
        // The transcript the Viewer lists beside the movie must say the edit too: the list is what
        // the user reads, and it is the export's merge source (user, 2026-11-24).
        let source =
            (try? TranscriptSRT.cues(contentsOf: DeliveryCaptions.sibling(of: movie, ".srt")))
            ?? []
        // The merge of the plan's titles with the transcript is seconds of work on a long
        // movie; off the main queue it cannot trip the self-check's own stall watchdog.
        let listed = await Task.detached {
            PlaybackSession.listedCues(beside: movie, source: source)
        }.value
        let listedAt = { (seconds: Double) in
            listed.filter { $0.startSeconds <= seconds + 0.001 && seconds <= $0.endSeconds + 0.001 }
                .map { unbroken($0.text) }.joined(separator: " / ")
        }
        for edit in edits.titles where edit.newText != nil || edit.parts != nil {
            // A split is listed as its parts, each at its own frame: the unsplit text is at no
            // single moment, so comparing it would fail a correct split (user, 2026-11-29).
            let wanted =
                edit.parts.map { $0.map { ($0.startFrame, unbroken($0.text)) } }
                ?? [(edit.startFrame, unbroken(edit.newText ?? edit.text))]
            for (frame, text) in wanted {
                let seconds = Double(frame) / rate
                let says = listed.contains {
                    $0.startSeconds <= seconds + 0.001 && seconds <= $0.endSeconds + 0.001
                        && unbroken($0.text) == text
                }
                guard !says else { continue }
                print(
                    "self-check-caption-edits FAIL \(stamp(frame)) the Viewer lists "
                        + "\"\(listedAt(seconds))\" for the caption edited to \"\(text)\"")
                failures += 1
            }
        }
        print(
            "self-check-caption-edits edits=\(edits.titles.count) checked=\(checked) "
                + "drawn=\(drawn.count) placed=\(model.placed != nil) listed=\(listed.count) "
                + "srt=\(cues.count) \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// `--self-check-caption-deletions MOVIE [SRT]`: a caption deleted in the 字幕 window must not
    /// reach the output. Every saved deletion still names a plan title (a deletion whose text no
    /// longer matches is silently ignored, so its caption comes back), no drawn title says its
    /// words, and the SRT given (the export sidecar; the movie's own SRT is its transcript, which
    /// keeps them by design) says none of its words and keeps no cue inside its span (user,
    /// 2026-11-24: a caption deleted in the Viewer was still in the SRT beside the movie).
    static func captionDeletionsCheck(movie: URL, srt: URL?) -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let planURL = DeliveryCaptions.planURL(for: movie)
        let plan: CaptionPlan
        do {
            plan = try CaptionPlan.decode(Data(contentsOf: planURL))
        } catch {
            print(
                "self-check-caption-deletions FAIL no readable plan beside "
                    + "\(movie.lastPathComponent): \(error)")
            return 2
        }
        let edits: CaptionEdits
        do {
            edits = try CaptionEdits.load(beside: movie)
        } catch {
            print("self-check-caption-deletions FAIL cannot read the deletions: \(error)")
            return 3
        }
        let drawn: [MotionCaptionTitle]
        do {
            // The edits this check loaded, not a second read from beside the plan's own movie:
            // the answer must come from the file beside the movie being checked.
            drawn = try edits.applied(to: plan).titles
        } catch {
            print("self-check-caption-deletions FAIL the deletions do not apply: \(error)")
            return 4
        }
        let removed = edits.titles.filter { $0.removed == true }
        let cues = srt.flatMap { try? TranscriptSRT.cues(contentsOf: $0) } ?? []
        let unbroken = { (text: String) in String(text.filter { $0 != "\n" }) }
        let stamp = { (seconds: Double) in
            let total = Int((seconds * 1000).rounded())
            return String(
                format: "%02d:%02d:%02d,%03d", total / 3_600_000, total / 60000 % 60,
                total / 1000 % 60, total % 1000)
        }
        let rate = Double(max(plan.rate, 1))
        var failures = 0
        // An SRT named here is the sidecar beside the export, so an empty or unreadable one is a
        // failure in its own right: nothing proves a deleted caption is absent from it.
        if let srt, cues.isEmpty {
            print(
                "self-check-caption-deletions FAIL \(srt.lastPathComponent) has no cues to "
                    + "compare against the \(drawn.count) drawn captions")
            failures += 1
        }
        for edit in removed {
            let matched = plan.titles.first { edit.matches($0) }
            let start = Double(edit.startFrame) / rate
            let end = matched.map { Double($0.endFrame) / rate } ?? start
            let words = unbroken(edit.text)
            let named = "\(stamp(start))-\(stamp(end)) \"\(words)\""
            if matched == nil {
                let sameStart = plan.titles.contains {
                    $0.startFrame == edit.startFrame && $0.speaker == edit.speaker
                }
                print(
                    "self-check-caption-deletions FAIL \(named) names no plan title, so the "
                        + "deletion is ignored and the caption is drawn again"
                        + (sameStart ? " (its start and speaker name a title with other text)" : "")
                )
                failures += 1
            }
            for title in drawn where !words.isEmpty && unbroken(title.text).contains(words) {
                print(
                    "self-check-caption-deletions FAIL \(named) is still drawn at "
                        + "\(stamp(Double(title.startFrame) / rate))")
                failures += 1
            }
            for cue in cues {
                let middle = (cue.startSeconds + cue.endSeconds) / 2
                if !words.isEmpty && unbroken(cue.text).contains(words) {
                    print(
                        "self-check-caption-deletions FAIL \(named) is still in the SRT at "
                            + "\(stamp(cue.startSeconds)): \"\(unbroken(cue.text))\"")
                    failures += 1
                } else if middle >= start - 0.001 && middle < end - 0.001 {
                    // A neighbouring title's span may cover the deleted caption's time; the SRT
                    // legitimately says that title there. A cue over time the movie draws
                    // nothing at is what must not survive.
                    let drawnThere = drawn.contains { title in
                        middle >= Double(title.startFrame) / rate - 0.001
                            && middle <= Double(title.endFrame) / rate + 0.001
                    }
                    if !drawnThere {
                        print(
                            "self-check-caption-deletions FAIL the SRT keeps a cue inside \(named) "
                                + "at \(stamp(cue.startSeconds)) where nothing is drawn: "
                                + "\"\(unbroken(cue.text))\"")
                        failures += 1
                    }
                }
            }
        }
        print(
            "self-check-caption-deletions removed=\(removed.count) drawn=\(drawn.count) "
                + "srt=\(cues.count) \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// The movie, group, folder and optional delivery `arguments` ask to SRT-check.
    static func srtExportRequest(_ arguments: [String])
        -> (movie: URL, group: String, folder: URL, delivery: URL?)?
    {
        guard let flag = arguments.firstIndex(of: "--self-check-export-srt") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        let group = arguments.indices.contains(flag + 2) ? arguments[flag + 2] : ""
        let folder = arguments.indices.contains(flag + 3) ? arguments[flag + 3] : ""
        let delivery = arguments.indices.contains(flag + 4) ? arguments[flag + 4] : ""
        guard !path.isEmpty, !group.isEmpty, !folder.isEmpty else { return nil }
        return (
            URL(fileURLWithPath: path), group, URL(fileURLWithPath: folder, isDirectory: true),
            delivery.isEmpty ? nil : URL(fileURLWithPath: delivery)
        )
    }

    /// Writes the named group through `ExportModel.export` — the 書き出し button's own path — with
    /// the movie's own transcript cues, so the `.srt` beside the movie must be that SRT with only
    /// the captions the viewer corrected (the plan with its `CaptionEdits` applied) merged in, the
    /// rest of its text and timings untouched, re-timed to the group's ranges, and covering the
    /// written movie. A delivery named in `delivery` gets the same sidecar written beside it,
    /// replacing the one an earlier export left there, but only once its own length proves the
    /// ranges are its own (user, 2026-11-24: the SRT beside the video carried the uncorrected
    /// transcript, then the plan's display text instead of a merge).
    static func srtExportCheck(
        movie: URL, group: String, folder: URL, delivery: URL? = nil
    ) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let model = ExportModel()
        model.open(movie)
        guard let index = model.groups.firstIndex(where: { $0.name == group }) else {
            print("self-check-export-srt FAIL the panel has no group named \(group)")
            return 2
        }
        model.selectGroup(at: index)
        model.highQuality = false
        let captions = CaptionsModel()
        captions.open(movie)
        for _ in 0..<120 where captions.captions == nil {
            try? await Task.sleep(for: .milliseconds(250))
        }
        guard let plan = captions.captions?.plan else {
            print("self-check-export-srt FAIL the movie's caption plan is unreadable")
            return 3
        }
        let ranges = model.ranges.map { CaptionExportRange(start: $0.start, end: $0.end) }
        let source =
            (try? TranscriptSRT.cues(contentsOf: DeliveryCaptions.sibling(of: movie, ".srt")))
            ?? []
        let cues = LoopClipFiles.cues(from: plan, merging: source)
        guard !cues.isEmpty, !ranges.isEmpty else {
            print("self-check-export-srt FAIL no cues or ranges to write")
            return 4
        }
        let expected = LoopClipFiles.transcript(cues, ranges: ranges)
        let length = ranges.reduce(0) { $0 + $1.end - $1.start }
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let output = folder.appending(
            path: movie.deletingPathExtension().lastPathComponent + "-srt-check.mp4")
        try? FileManager.default.removeItem(at: output)
        for suffix in [".srt", ".bgm.json"] {
            try? FileManager.default.removeItem(at: DeliveryCaptions.sibling(of: output, suffix))
        }
        model.export(to: output, captions: captions, music: nil, cues: source)
        guard model.isExporting else {
            print(
                "self-check-export-srt FAIL the export never started: \(model.status ?? "no status")"
            )
            return 5
        }
        while model.isExporting { try? await Task.sleep(for: .seconds(1)) }
        guard let written = model.finished else {
            print("self-check-export-srt FAIL nothing was written: \(model.status ?? "no status")")
            return 6
        }
        let srtURL = DeliveryCaptions.sibling(of: written, ".srt")
        guard let text = try? String(contentsOf: srtURL, encoding: .utf8) else {
            print("self-check-export-srt FAIL no \(srtURL.lastPathComponent) beside the movie")
            return 7
        }
        var failures = 0
        if text.trimmingCharacters(in: .whitespacesAndNewlines)
            != expected.trimmingCharacters(in: .whitespacesAndNewlines)
        {
            failures += 1
            print(
                "self-check-export-srt FAIL the SRT is not the captions the movie draws, re-timed")
        }
        let seconds = (try? await AVURLAsset(url: written).load(.duration).seconds) ?? 0
        if abs(length - seconds) > 0.5 {
            failures += 1
            print(
                "self-check-export-srt FAIL the SRT covers \(String(format: "%.3f", length))s of a \(String(format: "%.3f", seconds))s movie"
            )
        }
        let writtenCues = text.split(separator: "\n").filter { $0.contains(" --> ") }.count
        print(
            "self-check-export-srt cues=\(cues.count) srt=\(writtenCues) source=\(source.count) ranges=\(ranges.count) chars=\(text.count) seconds=\(String(format: "%.3f", seconds))"
        )
        // The plan's display blocks must not have replaced the source SRT: a cue of its own that
        // no title draws word for word has to be there, text and timing as the source wrote it
        // (user, 2026-11-24).
        let drawn = Set(plan.titles.map(\.text))
        let kept = source.contains { cue in
            let middle = (cue.startSeconds + cue.endSeconds) / 2
            return ranges.contains { middle >= $0.start && middle < $0.end }
                && !drawn.contains(cue.text) && text.contains(cue.text)
        }
        if !kept {
            failures += 1
            print(
                "self-check-export-srt FAIL the SRT is the plan's display text, not the source SRT with only the corrections merged"
            )
        }
        // And it has to say what the movie draws, block for block: every drawn caption in the
        // SRT's text, and no cue where the movie draws nothing (user, 2026-11-24).
        let drawnBlocks = LoopClipFiles.clipped(
            LoopClipFiles.cues(from: plan) ?? [], ranges: ranges)
        if writtenCues != drawnBlocks.count {
            failures += 1
            print(
                "self-check-export-srt FAIL the SRT lists \(writtenCues) cues for \(drawnBlocks.count) drawn captions"
            )
        }
        let mismatches = LoopClipFiles.srtMismatches(text, drawn: drawnBlocks)
        if !mismatches.isEmpty {
            failures += 1
            print(
                "self-check-export-srt FAIL \(mismatches.count) block(s) of the SRT are not what the movie draws"
            )
            for line in mismatches.prefix(5) { print("self-check-export-srt   \(line)") }
        }
        if let delivery {
            let own = (try? await AVURLAsset(url: delivery).load(.duration).seconds) ?? 0
            // The panel's group is the latest cut; the movie on disk may predate it, and its own
            // ranges are the ones saved beside the source (user, 2026-11-24).
            let saved = LoopClipFiles.savedRanges(of: movie).map {
                CaptionExportRange(start: $0.start, end: $0.end)
            }
            let savedLength = saved.reduce(0) { $0 + $1.end - $1.start }
            let text: String?
            if abs(length - own) <= 0.5 {
                text = expected
            } else if !saved.isEmpty, abs(savedLength - own) <= 0.5 {
                text = LoopClipFiles.transcript(cues, ranges: saved)
                print(
                    "self-check-export-srt delivery ranges=\(saved.count) seconds=\(String(format: "%.3f", savedLength))"
                )
            } else {
                text = nil
            }
            if let text {
                do {
                    try Data(text.utf8).write(
                        to: DeliveryCaptions.sibling(of: delivery, ".srt"), options: .atomic)
                    print(
                        "self-check-export-srt delivery=\(delivery.lastPathComponent) seconds=\(String(format: "%.3f", own))"
                    )
                } catch {
                    failures += 1
                    print("self-check-export-srt FAIL cannot write the delivery's SRT: \(error)")
                }
            } else {
                failures += 1
                print(
                    "self-check-export-srt FAIL neither the group (\(String(format: "%.3f", length))s) nor the saved ranges (\(String(format: "%.3f", savedLength))s) are the delivery's \(String(format: "%.3f", own))s: not its SRT"
                )
            }
        }
        // The same target with different ranges must replace that SRT with the new ranges' text
        // (user, 2026-11-24). The target is its own, so the group export above keeps the SRT of
        // the whole group instead of being left beside a shorter movie.
        if ranges.count >= 2 {
            let target = folder.appending(
                path: movie.deletingPathExtension().lastPathComponent + "-srt-check-ranges.mp4")
            let targetSRT = DeliveryCaptions.sibling(of: target, ".srt")
            try? FileManager.default.removeItem(at: target)
            try? FileManager.default.removeItem(at: targetSRT)
            for (step, subset) in [Array(ranges.prefix(2)), Array(ranges.suffix(2))].enumerated() {
                model.ranges = subset.map { ExportRange(start: $0.start, end: $0.end) }
                // Only the movie goes: the earlier SRT stays, so a stale sidecar would be caught.
                if step > 0 { try? FileManager.default.removeItem(at: target) }
                model.export(to: target, captions: captions, music: nil, cues: source)
                while model.isExporting { try? await Task.sleep(for: .seconds(1)) }
                let wanted = LoopClipFiles.transcript(cues, ranges: subset)
                let subsetLength = subset.reduce(0) { $0 + $1.end - $1.start }
                let secondText =
                    (try? String(contentsOf: targetSRT, encoding: .utf8)) ?? ""
                let secondSeconds =
                    (try? await AVURLAsset(url: target).load(.duration).seconds) ?? 0
                if model.finished != target {
                    failures += 1
                    print(
                        "self-check-export-srt FAIL re-export \(step + 1) was refused: \(model.status ?? "no status")"
                    )
                }
                if secondText.trimmingCharacters(in: .whitespacesAndNewlines)
                    != wanted.trimmingCharacters(in: .whitespacesAndNewlines)
                {
                    failures += 1
                    print(
                        "self-check-export-srt FAIL re-export \(step + 1) kept the earlier SRT instead of its own ranges' text"
                    )
                }
                if abs(subsetLength - secondSeconds) > 0.5 {
                    failures += 1
                    print(
                        "self-check-export-srt FAIL re-export \(step + 1) SRT covers \(String(format: "%.3f", subsetLength))s of a \(String(format: "%.3f", secondSeconds))s movie"
                    )
                }
                print(
                    "self-check-export-srt re-export \(step + 1) ranges=\(subset.count) seconds=\(String(format: "%.3f", secondSeconds)) chars=\(secondText.count)"
                )
            }
        }
        print("self-check-export-srt \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    private static func seconds(_ pieces: [ExportJoin.Piece]) -> String {
        String(format: "%.3f", ExportModel.joinSeconds(pieces))
    }

    /// The `.bgm.json` the export check reads: the track mixed in and the loop its bed wraps in.
    private struct BGMMark: Codable {
        let file: String
        let loop: CaptionExportMusicFit?
    }

    /// Plays `movie`'s saved groups in the export panel's order and returns the exit status.
    static func join(movie: URL, library: URL? = nil, session: PlaybackSession) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let groups = LoopClipFiles.savedGroups(of: movie)
        // The panel's 順に再生 plays the selected group, so the group under test is the one that
        // links another movie's group: its last piece is that other movie's footage, which is
        // where the player is left when the order ends (user, 2026-11-24).
        let linked = groups.filter { !$0.links.isEmpty }
        let pieces = ExportJoin.pieces(groups: linked.isEmpty ? groups : linked, movie: movie)
        print(
            "self-check-join movie=\(movie.lastPathComponent) groups=\(groups.count) pieces=\(pieces.count)"
        )
        guard !pieces.isEmpty else {
            print("self-check-join FAIL no saved groups with ranges")
            return 2
        }
        // The listed movies the order opens: a piece whose movie is not listed is skipped, which
        // is one of the ways 順に再生 stops early. With a LIBRARY the check opens the library's own
        // list, so an unlisted linked movie fails the check instead of being hidden by it.
        var movies = [movie]
        for piece in pieces where !movies.contains(piece.movie) { movies.append(piece.movie) }
        if let library {
            let listed = (try? TranscriptCatalog.scan(in: library))?.videos ?? []
            let missing = movies.filter { url in !listed.contains { $0.movieURL == url } }
            for url in missing {
                print(
                    "self-check-join FAIL \(url.lastPathComponent) is not listed by"
                        + " \(library.path(percentEncoded: false)), so 順に再生 skips it")
            }
            guard missing.isEmpty else { return 4 }
            session.videos = listed
        } else {
            session.videos = movies.map { url in
                VideoTranscript(
                    title: url.deletingPathExtension().lastPathComponent, movieURL: url,
                    transcriptURL: url, cues: [])
            }
        }
        session.selectedVideoID = movie
        session.openSelection()
        guard await wait(30, { session.player.currentItem != nil }) else {
            print("self-check-join FAIL the first movie never opened")
            return 3
        }
        // The panel's 順に再生 plays from a player the user has already started.
        session.player.play()
        // The delivery's BGM must stay for the whole order, other movies' pieces included
        // (user, 2026-11-21).
        let bgm = session.videoBGM.key
        session.playJoin(pieces, restartBGM: true)

        // Every piece and range the order enters, in the order the observer advances them. A
        // blocking wait per piece cannot see this: a 7 s piece starts and ends inside the
        // previous piece's wait, which reads as "the order stopped at piece 0".
        var seen: [(piece: Int, range: Int, movie: Bool)] = []
        // The sidebar selection and the clip group panel belong to the delivery for the whole
        // order: only the player shows another movie's footage (user, 2026-11-21).
        var selectionMoved: URL?
        var groupLeft: URL?
        var bgmChanged: String?
        // The BGM's own position through the order: one track carried on, never moved back.
        var bgmFirst: Double?
        var bgmLast: Double?
        var bgmFirstAt: Date?
        var bgmBackTo: (from: Double, to: Double, piece: Int)?
        // Each boundary's transition as playback showed it: a link's own transition must reach
        // the player, not only the written movie (user, 2026-11-23).
        var fades: [Int: (low: Double, high: Double, movie: URL, black: Bool)] = [:]
        // The furthest the player reached inside each range: a jump that fires early cuts the tail
        // off the piece, which is what "the other video does not play in full" looks like
        // (user, 2026-11-24).
        var reachedSeconds: [String: Double] = [:]
        let deadline = Date().addingTimeInterval(300)
        var idle = 0.0
        while Date() < deadline, idle < 30 {
            if session.selectedVideoID != movie, selectionMoved == nil {
                selectionMoved = session.selectedVideoID
            }
            if session.export.movie != movie, groupLeft == nil { groupLeft = session.export.movie }
            if session.videoBGM.key != bgm, bgmChanged == nil {
                bgmChanged = session.videoBGM.key ?? "nil"
            }
            if let at = session.videoBGM.playingSeconds {
                if let before = bgmLast, at < before - 0.25, bgmBackTo == nil {
                    bgmBackTo = (before, at, session.joinPlaying?.piece ?? -1)
                }
                if bgmFirst == nil {
                    bgmFirst = at
                    bgmFirstAt = Date()
                }
                bgmLast = at
            }
            if let playing = session.joinPlaying, let range = session.joinRangeIndex {
                let now = (
                    piece: playing.piece, range: range,
                    movie: session.playingVideoID == pieces[playing.piece].movie
                )
                if seen.last.map({ $0 != now }) ?? true { seen.append(now) }
                let seconds = session.player.currentTime().seconds
                if seconds.isFinite {
                    let key = "\(playing.piece)/\(range)"
                    reachedSeconds[key] = max(reachedSeconds[key] ?? -.infinity, seconds)
                }
                idle = 0
            } else if session.joinPlaying == nil, !seen.isEmpty {
                break
            }
            if let fade = session.joinFade {
                let next = (session.joinPlaying?.piece ?? -1) + 1
                if let seenFade = fades[next] {
                    fades[next] = (
                        min(seenFade.low, fade.progress), max(seenFade.high, fade.progress),
                        fade.movie, fade.throughBlack
                    )
                } else {
                    fades[next] = (fade.progress, fade.progress, fade.movie, fade.throughBlack)
                }
                idle = 0
            }
            guard (try? await Task.sleep(for: .milliseconds(50))) != nil else { break }
            idle += 0.05
        }

        var failures = 0
        var expected: [(piece: Int, range: Int)] = []
        for (index, piece) in pieces.enumerated() {
            for range in piece.ranges.indices { expected.append((index, range)) }
        }
        for (index, piece) in pieces.enumerated() {
            let played = seen.filter { $0.piece == index }
            let wanted = piece.ranges.count
            let ok = played.count == wanted && played.allSatisfy(\.movie)
            if !ok { failures += 1 }
            // Each range must be seen to its end, not only entered.
            var playedSeconds = 0.0
            var short: [String] = []
            for (offset, range) in piece.ranges.enumerated() {
                let reached = reachedSeconds["\(index)/\(offset)"] ?? range.start
                let stoppedAt = min(max(reached, range.start), range.end)
                playedSeconds += stoppedAt - range.start
                if range.end - stoppedAt > 0.3 {
                    short.append("\(offset):\(range.end - stoppedAt)")
                }
            }
            if !short.isEmpty { failures += 1 }
            print(
                "piece \(index) movie=\(piece.movie.lastPathComponent) ranges=\(wanted)"
                    + " played=\(played.count) playerShows=\(played.allSatisfy(\.movie))"
                    + " seconds=\(playedSeconds) wanted=\(piece.seconds)"
                    + (short.isEmpty ? "" : " short=\(short.joined(separator: ","))")
                    + " verdict=\(ok && short.isEmpty ? "PASS" : "FAIL")")
        }
        if let moved = selectionMoved {
            failures += 1
            print(
                "self-check-join FAIL the sidebar selection moved to"
                    + " \(moved.lastPathComponent) during the order")
        }
        if let changed = bgmChanged {
            failures += 1
            print("self-check-join FAIL the BGM changed to \(changed) during the order")
        }
        if let back = bgmBackTo {
            failures += 1
            print(
                "self-check-join FAIL the BGM jumped back from \(back.from) s to \(back.to) s"
                    + " at piece \(back.piece)")
        }
        if let first = bgmFirst, let last = bgmLast, let started = bgmFirstAt {
            let progress = last - first
            let bgmElapsed = Date().timeIntervalSince(started)
            if abs(progress - bgmElapsed) > 1.5 {
                failures += 1
                print(
                    "self-check-join FAIL the BGM moved \(progress) s over \(bgmElapsed) s of"
                        + " the order")
            } else {
                print("bgm start=\(first) end=\(last) order=\(bgmElapsed) verdict=PASS")
            }
        }
        if let left = groupLeft {
            failures += 1
            print(
                "self-check-join FAIL the clip group panel left the delivery for"
                    + " \(left.lastPathComponent)")
        }
        // The order ends on another movie's footage when the group links one: the player must show
        // the delivery again, or the next playback clips that other movie to this delivery's
        // ranges and it never plays in full (user, 2026-11-24).
        if let shown = session.playingVideoID, shown != movie {
            failures += 1
            print(
                "self-check-join FAIL the player is left on \(shown.lastPathComponent) after the"
                    + " order, so the next playback clips that movie to this delivery's ranges")
        }
        for (index, piece) in pieces.enumerated() where index > 0 {
            let wanted = ExportJoin.crossfade(piece.transition ?? .cut)
            let shown = fades[index]
            let ok: Bool
            switch (wanted, shown) {
            case (nil, nil):
                ok = true
            case (let wanted?, let shown?):
                ok =
                    shown.movie == piece.movie && shown.low < 0.25 && shown.high > 0.75
                    && shown.black == (wanted == "fadeblack")
            default:
                ok = false
            }
            if !ok { failures += 1 }
            print(
                "fade piece=\(index) movie=\(piece.movie.lastPathComponent)"
                    + " wanted=\(wanted ?? "cut") shown=\(shown.map { "\($0.low)…\($0.high)" } ?? "none")"
                    + " verdict=\(ok ? "PASS" : "FAIL")")
        }
        let ran =
            seen.map { "\($0.piece)-\($0.range)" } == expected.map { "\($0.piece)-\($0.range)" }
        if !ran {
            failures += 1
            print(
                "self-check-join FAIL the order ran \(seen.map { "\($0.piece)-\($0.range)" })"
                    + " not \(expected.map { "\($0.piece)-\($0.range)" })"
                    + " \(Self.snapshot(session))")
        }
        if session.joinPlaying != nil {
            failures += 1
            print("self-check-join FAIL the order never finished \(Self.snapshot(session))")
        }
        print("self-check-join \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// Where the player and the order actually are, printed when a wait times out.
    private static func snapshot(_ session: PlaybackSession) -> String {
        let time = session.player.currentTime().seconds
        let status = session.player.currentItem.map { "\($0.status.rawValue)" } ?? "none"
        return "at=\(time) rate=\(session.player.rate) item=\(status)"
            + " piece=\(session.joinPlaying.map { "\($0.piece)" } ?? "nil")"
            + " range=\(session.joinRangeIndex.map { "\($0)" } ?? "nil")"
            + " playing=\(session.playingVideoID?.lastPathComponent ?? "nil")"
            + " selected=\(session.selectedVideo?.movieURL.lastPathComponent ?? "nil")"
            + " bgm=\(session.videoBGM.playingSeconds.map { "\($0)" } ?? "silent")"
    }

    /// The movie `arguments` ask to lay out, if they ask for the layout check at all.
    static func layoutMovie(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-layout") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        return path.isEmpty ? nil : URL(fileURLWithPath: path)
    }

    /// Lays the real window out at shrinking heights and reports whether the pinned export bar
    /// stayed inside it: the 書き出し button vanished from short windows before (user, 2026-11-21).
    static func layout(movie: URL, session: PlaybackSession) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        session.videos = [
            VideoTranscript(
                title: movie.deletingPathExtension().lastPathComponent, movieURL: movie,
                transcriptURL: movie, cues: [])
        ]
        session.selectedVideoID = movie
        session.openSelection()
        session.detailTab = .export
        let window = await wait(30) {
            NSApp.windows.first { $0.isVisible && $0.contentView != nil }
        }
        guard let window else {
            print("self-check-layout FAIL no window appeared")
            return 2
        }
        var failures = 0
        for asked in [900.0, 760.0, 640.0, 560.0, 520.0, 440.0] {
            LayoutProbe.footer = nil
            window.setContentSize(NSSize(width: 1100, height: asked))
            _ = await wait(3) {
                window.layoutIfNeeded()
                window.contentView?.layoutSubtreeIfNeeded()
                return LayoutProbe.footer != nil
            }
            guard let footer = LayoutProbe.footer, let detail = LayoutProbe.detail else {
                print("self-check-layout FAIL the export bar was never laid out at \(Int(asked))")
                failures += 1
                continue
            }
            // Both rects come from the same SwiftUI space, so they compare directly: the bar is
            // shown only when it lies inside the detail column the window draws.
            let inside =
                footer.height > 0 && footer.width > 0
                && footer.minY >= detail.minY - 1 && footer.maxY <= detail.maxY + 1
                && footer.minX >= detail.minX - 1 && footer.maxX <= detail.maxX + 1
            print(
                "self-check-layout asked=\(Int(asked)) window=\(Int(window.frame.height))"
                    + " bar=\(Self.describe(footer)) detail=\(Self.describe(detail))"
                    + (inside ? " inside" : " OUTSIDE"))
            if !inside { failures += 1 }
        }
        print("self-check-layout \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    private static func describe(_ rect: CGRect) -> String {
        "x=\(Int(rect.minX.rounded())) y=\(Int(rect.minY.rounded()))"
            + " w=\(Int(rect.width.rounded())) h=\(Int(rect.height.rounded()))"
    }

    /// `--self-check-search-thumbnails LIBRARY QUERY`, if the arguments ask for it.
    static func searchThumbnailsRequest(_ arguments: [String]) -> (library: URL, query: String)? {
        guard let flag = arguments.firstIndex(of: "--self-check-search-thumbnails") else {
            return nil
        }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        let query = arguments.indices.contains(flag + 2) ? arguments[flag + 2] : ""
        guard !path.isEmpty, !query.isEmpty else { return nil }
        return (URL(fileURLWithPath: path, isDirectory: true), query)
    }

    /// The search window the app really shows draws a frame at each hit's own timestamp, in the
    /// one window every result shares; the check also writes that window's PNG, so the picture is
    /// looked at rather than only counted (user, 2026-11-27).
    static func searchThumbnailsCheck(
        library: URL, query: String, session: PlaybackSession
    ) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        func fail(_ text: String) {
            failures += 1
            print("self-check-search-thumbnails FAIL \(text)")
        }
        session.openLibrary(url: library)
        guard await wait(120, { !session.isScanning && !session.videos.isEmpty }) else {
            print(
                "self-check-search-thumbnails FAIL \(library.path(percentEncoded: false)) listed"
                    + " \(session.videos.count) videos")
            return 2
        }
        session.searchScope = .allVideos
        session.searchQuery = query
        session.showsSearch = true
        guard await wait(60, { !session.isSearching && !session.searchHits.isEmpty }) else {
            print("self-check-search-thumbnails FAIL no hit for \(query)")
            return 2
        }
        let hits = session.searchHits.count
        // The rows ask for their own frames once they are on screen, after their delay.
        let frames = await wait(60) {
            let made = session.thumbnails.images.count
            return made > 0 ? made : nil
        }
        // One more moment, so the rows that were decoding while the count was read draw theirs.
        try? await Task.sleep(for: .seconds(1))
        let drawn = session.thumbnails.images.count
        print(
            "self-check-search-thumbnails videos=\(session.videos.count) hits=\(hits)"
                + " frames=\(frames ?? 0) drawn=\(drawn) window=\(Int(SearchThumbnail.width))x"
                + "\(Int(SearchThumbnail.height))")
        if drawn == 0 { fail("no result's frame was made") }
        for (key, image) in session.thumbnails.images
        where image.width > 192 || image.height > 108 {
            fail("\(key.movie.lastPathComponent)#\(key.second) is \(image.width)x\(image.height)")
        }
        // The PNG of the window as it is on screen, for the picture itself.
        if let root = DebugCapture.root,
            let folder = try? DebugCapture.capture(
                NSApp.windows.filter(\.isVisible), into: root)
        {
            print(
                "self-check-search-thumbnails capture"
                    + " \(folder.path(percentEncoded: false))")
        } else {
            fail("the window's PNG was not written")
        }
        print(
            "self-check-search-thumbnails \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// Waits up to `seconds` for the first value `done` produces, letting the main actor run.
    private static func wait<T>(_ seconds: Double, _ done: () -> T?) async -> T? {
        for _ in 0..<Int(seconds * 20) {
            if let value = done() { return value }
            guard (try? await Task.sleep(for: .milliseconds(50))) != nil else { return nil }
        }
        return done()
    }

    /// Waits up to `seconds` for `done`, letting the main actor run the player's callbacks.
    private static func wait(_ seconds: Double, _ done: () -> Bool) async -> Bool {
        for _ in 0..<Int(seconds * 20) {
            if done() { return true }
            guard (try? await Task.sleep(for: .milliseconds(50))) != nil else { return false }
        }
        return done()
    }
}
