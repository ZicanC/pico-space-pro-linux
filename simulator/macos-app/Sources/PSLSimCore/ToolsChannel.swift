import Foundation

/// The app's one connection to qmp-tools.sock. QEMU serves one client per QMP socket, so the frame poller, the
/// captured input and the F1 / R buttons all go through this channel: one QMPClient on a serial queue, connected
/// on first use and again after an error. Input is fire-and-forget (in order); screendump waits for its reply.
/// Only what QMPClient allows can go over it: capabilities, input-send-event, screendump.
///
/// - Pure mouse motion is merged while it waits: a stall in QEMU (a slow screendump, the main loop busy) does
///   not pile up 125 motion requests a second to be replayed at once. Of positions (debugging mode) only the last
///   counts. A key or button batch ends the merge, so
///   the guest still sees motion and keys in the order they were made.
/// - A batch with no downs in it (the ups of a release) is sent again once after any failure, on a new
///   connection: ups are harmless twice, and a lost one would leave a key held in the guest (QEMU keeps the key
///   state across QMP clients). Any batch that never reached the socket (the connect failed) is tried once more.
/// - After a failed connect, input fails at once for `connectBackoff` instead of every queued event waiting
///   for its own connect attempt.
/// - close() never blocks: it shuts the socket down (a request in flight fails at once) and tears down on the
///   queue.
public final class ToolsChannel: @unchecked Sendable {
    public let path: String
    private let queue = DispatchQueue(label: "pslsim.tools-qmp")
    private let lock = NSLock()
    private var client: QMPClient?               // queue only
    private var live: QMPClient?                 // under lock: the connection close() shuts down
    private var closed = false
    private var connectFailedAt: TimeInterval?   // queue only
    private var openMotion: Motion?              // under lock: the merge waiting for its turn on the queue
    private var _sentBatches = 0
    private var _sentEvents = 0
    private var _errors = 0
    private var _retries = 0
    private var _merged = 0
    private var _lastError: String?
    private var _wire: [String] = []
    private var _onInput: (@Sendable () -> Void)?
    private let keepWire: Bool
    private let timeout: TimeInterval
    public var connectBackoff: TimeInterval = 1.0

    /// Motion merged while it waits on the queue (fields under the channel's lock).
    private final class Motion: @unchecked Sendable {
        var dx = 0, dy = 0
        var at: [String: Int] = [:]          // the pointer's position, per axis
        var done: [@Sendable (Error?) -> Void] = []

        func add(_ events: [InputEvent]) {
            for e in events {
                switch e {
                case let .rel(axis, v): if axis == "x" { dx += v } else { dy += v }
                case let .abs(axis, v): at[axis] = v
                default: break
                }
            }
        }

        var events: [InputEvent] {
            var ev: [InputEvent] = []
            if dx != 0 { ev.append(.rel(axis: "x", value: dx)) }
            if dy != 0 { ev.append(.rel(axis: "y", value: dy)) }
            for axis in ["x", "y"] { if let v = at[axis] { ev.append(.abs(axis: axis, value: v)) } }
            return ev
        }
    }

    /// `keepWire`: remember every request line (tests and pslsim check what went over the socket).
    public init(path: String, timeout: TimeInterval = 10, keepWire: Bool = false) {
        self.path = path
        self.timeout = timeout
        self.keepWire = keepWire
    }

    public var sentBatches: Int { lock.withLock { _sentBatches } }
    public var sentEvents: Int { lock.withLock { _sentEvents } }
    public var errors: Int { lock.withLock { _errors } }
    /// Batches sent a second time after a failure.
    public var retries: Int { lock.withLock { _retries } }
    /// Motion batches merged into one already waiting.
    public var merged: Int { lock.withLock { _merged } }
    public var lastError: String? { lock.withLock { _lastError } }
    /// Every request line sent (only with keepWire).
    public var wire: [String] { lock.withLock { _wire } }
    /// Called for every batch of input, when it has got its place in the queue (the frame poller: the picture may change).
    public var onInput: (@Sendable () -> Void)? {
        get { lock.withLock { _onInput } }
        set { lock.withLock { _onInput = newValue } }
    }

    private struct NotConnected: Error, CustomStringConvertible {
        let cause: Error
        var description: String { "\(cause)" }
    }

    private func connected() throws -> QMPClient {
        if let c = client { return c }
        guard !lock.withLock({ closed }) else { throw QMPError.closed }
        let now = ProcessInfo.processInfo.systemUptime
        if let t = connectFailedAt, now - t < connectBackoff {
            throw NotConnected(cause: SocketError.connect(path, ECONNREFUSED))
        }
        do {
            let c = try QMPClient(path: path, connectTimeout: 3, timeout: timeout, keepSent: keepWire)
            connectFailedAt = nil
            let isClosed = lock.withLock { () -> Bool in
                if !closed { live = c }
                return closed
            }
            if isClosed {
                c.close()
                throw QMPError.closed
            }
            client = c
            return c
        } catch let e as QMPError {
            throw e
        } catch {
            connectFailedAt = ProcessInfo.processInfo.systemUptime
            throw NotConnected(cause: error)
        }
    }

    private func note(_ c: QMPClient, from: Int) {
        guard keepWire else { return }
        let lines = Array(c.sent[from...])
        lock.withLock { _wire += lines }
    }

    private func failed(_ e: Error) {
        client?.close()
        client = nil
        lock.withLock {
            live = nil
            _errors += 1
            _lastError = "\(e)"
        }
    }

    /// No downs: only ups (and maybe the motion before them). Safe to send twice.
    public static func onlyReleases(_ events: [InputEvent]) -> Bool {
        var ups = false
        for e in events {
            switch e {
            case let .key(_, down), let .button(_, down):
                if down { return false }
                ups = true
            case .rel, .abs:
                break
            }
        }
        return ups
    }

    /// Queues one input-send-event (nothing for an empty list). `done` runs on the channel's queue, once,
    /// with the final result (after the retry, if there was one).
    public func send(_ events: [InputEvent], done: (@Sendable (Error?) -> Void)? = nil) {
        guard !events.isEmpty else { return }
        defer { onInput?() }
        if events.allSatisfy({ e in
            switch e {
            case .rel, .abs: return true
            default: return false
            }
        }) {
            sendMotion(events, done: done)
            return
        }
        lock.withLock { openMotion = nil }       // later motion goes after this batch
        queue.async { self.deliver(events, done: done) }
    }

    private func sendMotion(_ events: [InputEvent], done: (@Sendable (Error?) -> Void)?) {
        let fresh = lock.withLock { () -> Motion? in
            if let m = openMotion {
                m.add(events)
                if let done { m.done.append(done) }
                _merged += 1
                return nil
            }
            let m = Motion()
            m.add(events)
            if let done { m.done.append(done) }
            openMotion = m
            return m
        }
        guard let m = fresh else { return }
        queue.async { self.flushMotion(m) }
    }

    private func flushMotion(_ m: Motion) {
        let (ev, dones): ([InputEvent], [@Sendable (Error?) -> Void]) = lock.withLock {
            if openMotion === m { openMotion = nil }
            return (m.events, m.done)
        }
        if ev.isEmpty {
            for d in dones { d(nil) }
            return
        }
        if dones.isEmpty {
            deliver(ev, done: nil)
        } else {
            let each = dones
            deliver(ev, done: { (e: Error?) in
                for d in each { d(e) }
            })
        }
    }

    /// On the queue: send, and once more on a new connection when that is safe (see the type's notes).
    private func deliver(_ events: [InputEvent], done: (@Sendable (Error?) -> Void)?) {
        var result: Error? = attempt(events)
        if let e = result, !lock.withLock({ closed }) {
            let neverSent = e is NotConnected
            if neverSent || Self.onlyReleases(events) {
                lock.withLock { _retries += 1 }
                if !neverSent { connectFailedAt = nil }      // a dropped connection: reconnect right away
                result = attempt(events)
            }
        }
        done?(result)
    }

    private func attempt(_ events: [InputEvent]) -> Error? {
        do {
            let c = try connected()
            let n = c.sent.count
            try c.send(events: events)
            note(c, from: n)
            lock.withLock { _sentBatches += 1; _sentEvents += events.count }
            return nil
        } catch {
            failed(error)
            return error
        }
    }

    /// Waits until everything queued before it has been sent.
    public func drain() { queue.sync {} }

    /// screendump into `file` (full mode: device "vivian"); returns the round trip in seconds.
    public func screendump(to file: String, device: String?) throws -> TimeInterval {
        try queue.sync {
            do {
                let c = try connected()
                let n = c.sent.count
                let t0 = DispatchTime.now().uptimeNanoseconds
                try c.screendump(to: file, device: device)
                let dt = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1e9
                note(c, from: n)
                return dt
            } catch {
                failed(error)
                throw error
            }
        }
    }

    /// Returns at once: a request in flight fails now (the socket is shut down), the rest is torn down on the
    /// queue. Input queued after this fails without connecting.
    public func close() {
        let c = lock.withLock { () -> QMPClient? in
            closed = true
            openMotion = nil
            let c = live
            live = nil
            return c
        }
        c?.shutdownNow()
        queue.async {
            self.client?.close()
            self.client = nil
        }
    }
}
