import Foundation

/// A running (or finished) session as seen through its files: where session.json and live.json are, and the
/// clients for its sockets.
public struct SessionHandle: Sendable {
    public let dir: URL
    public let lockFile: URL?        // nil for --fake (it takes no lock)

    public init(dir: URL, lockFile: URL?) {
        self.dir = dir
        self.lockFile = lockFile
    }

    public init(repo: RepoLocation) {
        self.init(dir: repo.interactiveOut, lockFile: repo.lockFile)
    }

    public var sessionURL: URL { dir.appendingPathComponent("session.json") }
    public var liveURL: URL { dir.appendingPathComponent("live.json") }

    public func session() -> SessionDoc? { SessionFiles.readSession(sessionURL) }
    public func live() -> LiveDoc? { SessionFiles.readLive(liveURL) }

    public func isStale(_ doc: SessionDoc) -> Bool {
        SessionFiles.isStale(doc, lockPath: doc.fake == true ? nil : lockFile)
    }

    /// session.json written by this launcher child: same pid (workspace.py, psl and launch.py exec into each
    /// other) and started no earlier than the spawn (allowing a second for clock rounding).
    public static func matches(_ doc: SessionDoc, pid: Int32, spawnedAt: Date) -> Bool {
        doc.pid == pid && doc.started >= spawnedAt.timeIntervalSince1970 - 1
    }

    public static func control(_ doc: SessionDoc, timeout: TimeInterval = 10) -> ControlClient? {
        guard let p = doc.ctl, doc.phase.running else { return nil }
        return ControlClient(path: p, timeout: timeout)
    }

    public static func qmp(_ doc: SessionDoc, timeout: TimeInterval = 15) throws -> QMPClient {
        guard let p = doc.qmp_tools else { throw SocketError.connect("qmp-tools.sock", ENOENT) }
        return try QMPClient(path: p, connectTimeout: 3, timeout: timeout)
    }

    /// The screendump device: the model's preview console in full mode, the only console in the others.
    public static func screendumpDevice(_ doc: SessionDoc) -> String? { doc.isFull ? "vivian" : nil }

    /// How often to take a screendump. The debugging mode has no headset whose timing a screendump could spoil, and
    /// the picture is what somebody works with: up to 25 a second, and half of the time may go into them. While the picture
    /// stands still, which it does whenever nobody does anything, down to one a second.
    public static func pollScheduler(_ doc: SessionDoc) -> PollScheduler {
        doc.isDebug ? PollScheduler(minPeriod: 0.04, maxPeriod: 1, budget: 0.5, rests: true) : PollScheduler()
    }

    /// Polls session.json until `until` holds or the timeout passes.
    public func wait(timeout: TimeInterval, poll: TimeInterval = 0.1, until: (SessionDoc) -> Bool) -> SessionDoc? {
        let end = Date().addingTimeInterval(timeout)
        while true {
            if let d = session(), until(d) { return d }
            if Date() >= end { return nil }
            Thread.sleep(forTimeInterval: poll)
        }
    }

    public func waitLive(timeout: TimeInterval, poll: TimeInterval = 0.1, until: (LiveDoc) -> Bool) -> LiveDoc? {
        let end = Date().addingTimeInterval(timeout)
        while true {
            if let d = live(), until(d) { return d }
            if Date() >= end { return nil }
            Thread.sleep(forTimeInterval: poll)
        }
    }
}
