import Foundation

// The --gui contract's two files (docs/simulator/gui-control.md): session.json (psl-sim-session/1) and
// live.json (psl-sim-live/1). Field names follow the files; everything the launcher may leave null is optional.

public enum Phase: String, Codable, Sendable, CaseIterable {
    case preparing, buildingQemu = "building-qemu", booting, ready, stopping, stopped, failed

    /// The launcher is (or claims to be) still running in this phase.
    public var running: Bool { self != .stopped && self != .failed }
}

public struct Milestone: Codable, Sendable, Equatable, Hashable {
    public var t: Double?
    public var text: String
}

public struct SessionError: Codable, Sendable, Equatable, Hashable {
    public enum Kind: String, Codable, Sendable {
        case die, qemuExit = "qemu-exit", guestTimeout = "guest-timeout", readyTimeout = "ready-timeout", panel
        case desktopBuild = "desktop-build"
        case other
        public init(from decoder: Decoder) throws {
            let s = try decoder.singleValueContainer().decode(String.self)
            self = Kind(rawValue: s) ?? .other
        }
    }
    public var t: Double?
    public var kind: Kind
    public var text: String
    public var file: String?

    public init(t: Double?, kind: Kind, text: String, file: String?) {
        self.t = t; self.kind = kind; self.text = text; self.file = file
    }
}

public struct SessionDoc: Codable, Sendable, Equatable {
    public var schema: String
    public var pid: Int32
    public var qemu_pid: Int32?
    public var cmd: String?
    public var argv: [String]?
    public var fake: Bool?
    public var mode: String
    public var link: String?
    public var no_tap: Bool?
    public var display: String?
    public var size: String?
    public var smp: Int?
    public var mem: Int?
    public var accel: String?
    public var gpu: String?
    public var desktop: String?
    public var setup: Bool?
    public var phase: Phase
    public var started: Double
    public var updated: Double?
    public var ready_s: Double?
    public var ctl: String?
    public var qmp_tools: String?
    public var run_dir: String?
    public var out: String?
    public var live: String?
    public var share: String?
    public var serial: String?
    public var qemu_out: String?
    public var milestones: [Milestone]
    public var errors: [SessionError]
    public var exit_code: Int?
    public var recording: String?

    public static let schemaName = "psl-sim-session/1"
    public var isFull: Bool { mode == "full" }
    public var isDebug: Bool { mode == "debug" }
}

public struct LiveInput: Codable, Sendable, Equatable {
    public var mode: String?
    public var head: [Double?]?
    public var yaw: Double?
    public var pitch: Double?
    public var points: String?
    public var keyboards: Int?
    public var mice: Int?
}

public struct LiveDesktop: Codable, Sendable, Equatable {
    public var submit_fps: Double?
    public var xr: String?
    public var session: String?
    public var windows: Int?
    public var attached: Int?
    public var monado: String?
    public var spaced: String?
}

public struct LiveLatency: Codable, Sendable, Equatable {
    public var bridge_to_compose_ms: Double?
    public var median_ms: Double?
    public var n: Int
    public var clock: String
}

public struct LiveModel: Codable, Sendable, Equatable {
    public var in_fps: Double?
    public var pairs_fps: Double?
    public var drops: Int?
    public var tap: String?
    public var view: String?
    public var stale: Bool?
    public var frame_no: Int?
    public var in_age_ms: Int?
    public var eye_age_ms: Int?
    public var live_msgs: Int?
    public var vst_state: String?
}

public struct LiveWindow: Codable, Sendable, Equatable, Identifiable {
    public var id: String
    public var anchor: String?
    public var pinned: Bool?
    public var pos: [Double?]?
    public var width: Double?
    public var pixels: String?
    public var output: String?
}

public struct LiveDoc: Codable, Sendable, Equatable {
    public var schema: String
    public var t: Double
    public var phase: Phase
    public var elapsed: Double?
    public var uptime: Double?
    public var input: LiveInput
    public var desktop: LiveDesktop
    public var composed_fps: Double?
    public var latency: LiveLatency
    public var model: LiveModel?
    public var no_output: String?
    public var windows: [LiveWindow]

    public static let schemaName = "psl-sim-live/1"
}

public enum SessionFiles {
    public static func decodeSession(_ data: Data) throws -> SessionDoc {
        let d = try JSONDecoder().decode(SessionDoc.self, from: data)
        guard d.schema == SessionDoc.schemaName else { throw DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "schema \(d.schema)")) }
        return d
    }

    public static func decodeLive(_ data: Data) throws -> LiveDoc {
        let d = try JSONDecoder().decode(LiveDoc.self, from: data)
        guard d.schema == LiveDoc.schemaName else { throw DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "schema \(d.schema)")) }
        return d
    }

    public static func readSession(_ url: URL) -> SessionDoc? {
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? decodeSession(data)
    }

    public static func readLive(_ url: URL) -> LiveDoc? {
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? decodeLive(data)
    }

    // MARK: stale sessions

    public static func pidAlive(_ pid: Int32) -> Bool {
        guard pid > 0 else { return false }
        if kill(pid, 0) == 0 { return true }
        return errno == EPERM
    }

    /// True when nobody holds the launcher's run lock (out/interactive/.session.lock). Probes with a shared,
    /// non-blocking flock that is dropped at once; a missing file counts as free.
    public static func lockFree(_ lockPath: URL) -> Bool {
        let fd = open(lockPath.path, O_RDONLY)
        guard fd >= 0 else { return true }
        defer { close(fd) }
        if flock(fd, LOCK_SH | LOCK_NB) == 0 {
            flock(fd, LOCK_UN)
            return true
        }
        return false
    }

    /// A session.json left behind by a launcher that died without finishing it: the phase says running, but the
    /// launcher pid is gone or (real runs) nobody holds the run lock.
    public static func isStale(_ doc: SessionDoc, lockPath: URL?, alive: (Int32) -> Bool = pidAlive) -> Bool {
        guard doc.phase.running else { return false }
        if !alive(doc.pid) { return true }
        if let lockPath, doc.fake != true { return lockFree(lockPath) }
        return false
    }
}

/// Watches a session directory: a DispatchSource on the directory (the launcher renames new files into it) plus
/// a 1 s poll as a fallback. Calls `onChange` on the given queue with whatever decodes.
public final class SessionWatcher: @unchecked Sendable {
    public let dir: URL
    private let queue: DispatchQueue
    private var source: DispatchSourceFileSystemObject?
    private var timer: DispatchSourceTimer?
    private var fd: Int32 = -1
    private var lastSession: Data?
    private var lastLive: Data?
    private let onChange: @Sendable (SessionDoc?, LiveDoc?) -> Void

    public init(dir: URL, queue: DispatchQueue = .main, onChange: @escaping @Sendable (SessionDoc?, LiveDoc?) -> Void) {
        self.dir = dir
        self.queue = queue
        self.onChange = onChange
    }

    public func start() {
        stop()
        fd = open(dir.path, O_EVTONLY)
        if fd >= 0 {
            let s = DispatchSource.makeFileSystemObjectSource(fileDescriptor: fd, eventMask: [.write, .rename, .delete], queue: queue)
            s.setEventHandler { [weak self] in self?.check() }
            let f = fd
            s.setCancelHandler { close(f) }
            s.resume()
            source = s
        }
        let t = DispatchSource.makeTimerSource(queue: queue)
        t.schedule(deadline: .now(), repeating: 1.0)
        t.setEventHandler { [weak self] in self?.check() }
        t.resume()
        timer = t
    }

    public func stop() {
        source?.cancel()
        source = nil
        timer?.cancel()
        timer = nil
        fd = -1
    }

    deinit { stop() }

    /// Reads both files; calls back when either changed.
    public func check() {
        let s = try? Data(contentsOf: dir.appendingPathComponent("session.json"))
        let l = try? Data(contentsOf: dir.appendingPathComponent("live.json"))
        guard s != lastSession || l != lastLive else { return }
        lastSession = s
        lastLive = l
        onChange(s.flatMap { try? SessionFiles.decodeSession($0) }, l.flatMap { try? SessionFiles.decodeLive($0) })
    }
}
