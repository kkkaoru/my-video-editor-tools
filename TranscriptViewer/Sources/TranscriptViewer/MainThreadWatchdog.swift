import Foundation

/// Pings the main queue from a background thread and keeps the longest unanswered ping, so the
/// app says its own window froze instead of a person finding one (user, 2026-11-28).
enum MainThreadWatchdog {
    /// What the background thread and the main thread both read, behind one lock.
    private final class State: @unchecked Sendable {
        let lock = NSLock()
        var worst = 0.0
        var started = false
    }

    private static let state = State()

    /// The longest the main queue has gone without answering a ping, in seconds.
    static var worst: Double {
        state.lock.lock()
        defer { state.lock.unlock() }
        return state.worst
    }

    /// Starts pinging once, every `interval` seconds. A ping unanswered for `limit` seconds is
    /// reported through `onStall` from this background thread and pinging stops, so a main thread
    /// that never returns still names its own stall.
    static func start(
        interval: Double = 0.1, limit: Double = 2,
        onStall: (@Sendable (Double) -> Void)? = nil
    ) {
        state.lock.lock()
        guard !state.started else {
            state.lock.unlock()
            return
        }
        state.started = true
        state.lock.unlock()
        Thread.detachNewThread {
            while true {
                let sent = Date()
                let answered = DispatchSemaphore(value: 0)
                DispatchQueue.main.async { answered.signal() }
                if answered.wait(timeout: .now() + limit) == .timedOut {
                    record(limit)
                    onStall?(limit)
                    return
                }
                record(Date().timeIntervalSince(sent))
                Thread.sleep(forTimeInterval: interval)
            }
        }
    }

    private static func record(_ seconds: Double) {
        state.lock.lock()
        defer { state.lock.unlock() }
        state.worst = max(state.worst, seconds)
    }
}
