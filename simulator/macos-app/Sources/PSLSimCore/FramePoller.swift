import Foundation

/// How often to take a screendump. A screendump runs in QEMU's main loop under the big lock, so while it runs
/// the guest's vCPUs and the model wait. The period (start to start) is the smoothed cost divided by the budget
/// (10 %), never below `minPeriod` (10 Hz) or above `maxPeriod`. At about 9 ms per 1280x720 dump that is 10 Hz.
/// The cost measured is the app's round trip, which is longer than the lock hold: the real share is smaller.
public struct PollScheduler: Sendable, Equatable {
    public var minPeriod: TimeInterval
    public var maxPeriod: TimeInterval
    public var budget: Double
    public var alpha: Double
    /// A picture that stands still is looked at less and less often, down to once in `maxPeriod`: every dump keeps QEMU and
    /// this app busy for a while (1920x1200: 7 MB to write, read, compare and show).
    public var rests: Bool
    /// Smoothed cost of one dump in seconds (nil before the first).
    public private(set) var cost: TimeInterval?
    public private(set) var lastCost: TimeInterval?
    public private(set) var samples = 0

    public init(minPeriod: TimeInterval = 0.1, maxPeriod: TimeInterval = 2.0, budget: Double = 0.10, alpha: Double = 0.3,
                rests: Bool = false) {
        self.minPeriod = minPeriod
        self.maxPeriod = maxPeriod
        self.budget = budget
        self.alpha = alpha
        self.rests = rests
    }

    public mutating func record(cost c: TimeInterval) {
        let c = max(0, c)
        lastCost = c
        samples += 1
        // a slower dump moves the cost half way at once (back off quickly); faster ones bring it down slowly,
        // except after an outlier (a dump far below the estimate halves the gap too, so one slow dump does not
        // hold the period at seconds for many samples)
        if let old = cost {
            cost = c > old || c * 4 < old ? (c + old) / 2 : old + alpha * (c - old)
        } else {
            cost = c
        }
    }

    /// Start-to-start period.
    public var period: TimeInterval {
        guard let c = cost else { return minPeriod }
        return min(maxPeriod, max(minPeriod, c / budget))
    }

    /// The same for a picture that has not changed for `still` seconds. With `rests` a quarter of that time, so that the
    /// next change is seen late by no more than a quarter of the time without one.
    public func period(still: TimeInterval) -> TimeInterval {
        rests ? min(maxPeriod, max(period, still / 4)) : period
    }

    /// Sleep after a dump that took `took` seconds.
    public func delay(after took: TimeInterval, still: TimeInterval = 0) -> TimeInterval { max(0, period(still: still) - took) }

    /// The share of time the schedule plans for dumps (the budget unless capped by `maxPeriod`). By
    /// construction this stays at the budget; FrameStats.duty is what was measured.
    public var duty: Double { (cost ?? 0) / period }
}

/// What the poller measured; shown under the embedded picture.
public struct FrameStats: Sendable, Equatable, Codable {
    public var frames = 0
    public var errors = 0
    public var lastCostMs: Double?
    public var meanCostMs: Double?
    public var p95CostMs: Double?
    public var periodMs: Double?
    /// Measured: time spent in dumps over the last few seconds divided by the wall time they span.
    public var duty: Double?
    /// What the schedule plans for (smoothed cost ÷ period; the budget unless capped).
    public var plannedDuty: Double?
    public var fps: Double?          // frames per second over the last few seconds
    public var width: Int?
    public var height: Int?
    public var lastError: String?

    public init() {}
}

/// Polls screendump through the tools channel on its own thread into a named pipe (FramePipe) in a private 0700
/// temp dir, decodes the pictures and hands each frame over. Full mode: device "vivian" (the model's preview console);
/// fast mode: console 0 (no device). The raw gpu0 at link resolution is never fetched.
public final class FramePoller: @unchecked Sendable {
    public typealias FrameHandler = @Sendable (PPMImage, FrameStats) -> Void
    public typealias ErrorHandler = @Sendable (FrameStats) -> Void

    private let channel: ToolsChannel
    private let device: String?
    private let onFrame: FrameHandler
    private let onError: ErrorHandler?
    private let lock = NSLock()
    private let wake = DispatchSemaphore(value: 0)
    private var stopped = false
    private var thread: Thread?
    private var _stats = FrameStats()
    private var _scheduler: PollScheduler
    private var stillSince: TimeInterval = 0     // when the picture changed last, or something went to the guest
    private var resting = false                  // the wait in progress is longer than it would be if the picture moved
    private var costs: [Double] = []
    private var stamps: [(t: TimeInterval, cost: Double)] = []
    public private(set) var dir: URL?

    /// `onError`: called after each failed dump with the stats (errors, lastError), so the picture does not
    /// sit frozen with no word of why.
    public init(channel: ToolsChannel, device: String?, scheduler: PollScheduler = PollScheduler(),
                onError: ErrorHandler? = nil, onFrame: @escaping FrameHandler) {
        self.channel = channel
        self.device = device
        self._scheduler = scheduler
        self.onError = onError
        self.onFrame = onFrame
    }

    public var stats: FrameStats { lock.withLock { _stats } }
    public var scheduler: PollScheduler { lock.withLock { _scheduler } }

    /// A fresh 0700 directory for the pipe (QEMU runs as the same user and writes into it).
    public static func makePrivateDir() throws -> URL {
        var tmpl = Array((FileManager.default.temporaryDirectory.path + "/pslsim-frames-XXXXXX").utf8CString)
        guard let p = mkdtemp(&tmpl) else { throw SocketError.io("mkdtemp", errno) }
        let path = String(cString: p)
        chmod(path, 0o700)
        return URL(fileURLWithPath: path)
    }

    public func start() throws {
        let d = try FramePoller.makePrivateDir()
        dir = d
        if scheduler.rests { channel.onInput = { [weak self] in self?.poke() } }
        let t = Thread { [self] in loop(d) }
        t.name = "pslsim.frame-poller"
        t.qualityOfService = .userInitiated
        thread = t
        t.start()
    }

    public func stop() {
        lock.withLock { stopped = true }
        wake.signal()
    }

    /// Something goes to the guest, so the picture may change: from now on as often as while it moves.
    private func poke() {
        let wakes = lock.withLock { () -> Bool in
            stillSince = ProcessInfo.processInfo.systemUptime
            defer { resting = false }
            return resting
        }
        if wakes { wake.signal() }
    }

    private var isStopped: Bool { lock.withLock { stopped } }

    private func loop(_ d: URL) {
        let pipe = FramePipe(path: d.appendingPathComponent("frame.ppm").path)
        let rests = scheduler.rests
        var last: PPMImage?
        while !isStopped {
            var wait: TimeInterval
            do {
                let (took, img) = try pipe.take { try channel.screendump(to: pipe.path, device: device) }
                let changed = rests && img != last
                if rests { last = img }
                let st = lock.withLock { () -> FrameStats in
                    _scheduler.record(cost: took)
                    costs.append(took * 1000)
                    if costs.count > 200 { costs.removeFirst(costs.count - 200) }
                    let now = ProcessInfo.processInfo.systemUptime
                    if changed { stillSince = now }
                    let period = _scheduler.period(still: now - stillSince)
                    stamps.append((now, took))
                    stamps.removeAll { now - $0.t > 5 }
                    _stats.frames += 1
                    _stats.lastCostMs = took * 1000
                    _stats.meanCostMs = costs.reduce(0, +) / Double(costs.count)
                    _stats.p95CostMs = costs.sorted()[min(costs.count - 1, Int(Double(costs.count) * 0.95))]
                    _stats.periodMs = period * 1000
                    _stats.plannedDuty = (_scheduler.cost ?? 0) / period
                    if stamps.count >= 2 {
                        // stamps are taken at the end of each dump: the window runs from the start of the first
                        let span = stamps.last!.t - stamps.first!.t + stamps.first!.cost
                        _stats.fps = Double(stamps.count - 1) / (stamps.last!.t - stamps.first!.t)
                        _stats.duty = span > 0 ? min(1, stamps.reduce(0) { $0 + $1.cost } / span) : nil
                    }
                    _stats.width = img.width
                    _stats.height = img.height
                    _stats.lastError = nil
                    return _stats
                }
                if !isStopped { onFrame(img, st) }
                wait = lock.withLock { () -> TimeInterval in
                    let still = ProcessInfo.processInfo.systemUptime - stillSince
                    resting = _scheduler.period(still: still) > _scheduler.period
                    return _scheduler.delay(after: took, still: still)
                }
            } catch {
                let st = lock.withLock { () -> FrameStats in
                    _stats.errors += 1
                    _stats.lastError = "\(error)"
                    return _stats
                }
                if !isStopped { onError?(st) }
                wait = 1.0          // the channel reconnects on the next call
            }
            _ = wake.wait(timeout: .now() + wait)
            lock.withLock { resting = false }
        }
        pipe.close()
        unlink(pipe.path)            // a dump under way when the channel went away may have made a file of that name
        rmdir(d.path)
    }
}
