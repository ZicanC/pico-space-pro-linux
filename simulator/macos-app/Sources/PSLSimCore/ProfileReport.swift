import Foundation

/// The part of a `launch.py profile` report.json (segtiming.analyse) the app shows: rates, the host-clock input
/// to picture latency and the per-frame segments. Unknown keys are ignored; anything may be missing.
public struct ProfileReport: Decodable, Sendable, Equatable {
    public struct Stat: Decodable, Sendable, Equatable {
        public var n: Int?
        public var median_ms: Double?
        public var p95_ms: Double?
        public var mean_ms: Double?
        public var reliable: Bool?
        public var anchor: String?
    }

    public struct Rates: Decodable, Sendable, Equatable {
        public var model_in_fps: Double?
        public var eye_pairs_per_s: Double?
        public var composed_fps: Double?
        public var app_fps: Double?
    }

    public struct Latency: Decodable, Sendable, Equatable {
        public var host: Stat?
        public var to_mark: Stat?
        public var missed: Int?
        public var valid: Bool?
    }

    public struct Config: Decodable, Sendable, Equatable {
        public var link: String?
        public var accel: String?
        public var smp: Int?
        public var mem_mb: Int?
        public var started: String?
        public var tag: String?
        public var gpu_route: String?
        public var boot_to_ready_s: Double?
        public var seconds: Int?
    }

    public var window_s: Double?
    public var rates: Rates?
    public var latency: Latency?
    public var segments: [String: Stat]?
    public var config: Config?

    public static func decode(_ data: Data) throws -> ProfileReport {
        try JSONDecoder().decode(ProfileReport.self, from: data)
    }

    public static func load(dir: URL) throws -> ProfileReport {
        try decode(Data(contentsOf: dir.appendingPathComponent("report.json")))
    }

    /// Short labels for segtiming.py's segment keys (its LABELS table has the long ones; a test checks every
    /// key here exists there).
    public static let labels: [(key: String, label: String)] = [
        ("app_submit", "应用提交"),
        ("app_gpu_after_submit", "应用提交后 GPU 完成"),
        ("monado_compose", "Monado 合成"),
        ("monado_gpu", "Monado GPU 执行"),
        ("monado_mark_to_done", "帧号日志 → GPU 完成"),
        ("ap_output", "AP 输出"),
        ("mark_to_model", "帧号日志 → 模型收到"),
        ("model_tap_copy", "取帧拷贝"),
        ("model_tap_mark", "认帧"),
        ("model_unfold", "Vivian 解码"),
        ("model_alpha_unfold", "Alpha 半幅展开"),
        ("model_camera", "相机重投影"),
        ("model_blend", "Alpha 混合"),
        ("model_screen", "屏端校正"),
        ("model_eye_mark", "眼帧号带"),
        ("model_stash", "旧帧副本"),
        ("model_inject_copy", "回放副本"),
        ("model_preview", "预览缩放"),
        ("model_hash", "sha256"),
        ("model_files", "证据表 / PPM 落盘"),
        ("model_thumb", "计时缩略图"),
        ("model_other", "模型其他"),
        ("model_total", "模型合计"),
    ]

    public struct Segment: Sendable, Equatable {
        public var key: String
        public var label: String
        public var stat: Stat
    }

    /// The slowest segments by median, as report.md lists them: not the model's sum, and not mark_to_model when
    /// the AP output already starts at the frame mark (then both rows are the same numbers).
    public func topSegments(_ count: Int = 5) -> [Segment] {
        let seg = segments ?? [:]
        let markAnchor = seg["ap_output"]?.anchor == "frame_mark"
        var out: [Segment] = []
        for (k, label) in ProfileReport.labels {
            guard let s = seg[k], (s.n ?? 0) > 0, s.median_ms != nil, k != "model_total" else { continue }
            if k == "mark_to_model" && markAnchor { continue }
            out.append(Segment(key: k, label: label, stat: s))
        }
        out.sort { ($0.stat.median_ms ?? 0) > ($1.stat.median_ms ?? 0) }
        return Array(out.prefix(count))
    }

    /// The host-clock input to picture latency, if this run measured it validly.
    public var hostLatency: Stat? {
        guard latency?.valid != false, let h = latency?.host, (h.n ?? 0) > 0 else { return nil }
        return h
    }
}

/// Where profile runs go: WORK/simulator/out/interactive/profile/<stamp>-<link>[-tag]/.
public enum ProfileRuns {
    /// launch.py's start line: "分段计时：链路 …；结果目录 <dir>".
    public static func dir(fromLogLine line: String) -> URL? {
        guard let r = line.range(of: "结果目录 ") else { return nil }
        let p = line[r.upperBound...].trimmingCharacters(in: .whitespaces)
        return p.hasPrefix("/") ? URL(fileURLWithPath: p) : nil
    }

    /// The newest run directory with a report.json, for `link` (nil: any), modified at or after `since`.
    public static func newest(in profileDir: URL, link: String? = nil, since: Date? = nil) -> URL? {
        let fm = FileManager.default
        guard let names = try? fm.contentsOfDirectory(atPath: profileDir.path) else { return nil }
        let runs = names.filter { n in
            let parts = n.split(separator: "-")
            return parts.count >= 3 && (link == nil || parts[2] == link!)
        }.sorted(by: >)
        for n in runs {
            let d = profileDir.appendingPathComponent(n)
            let rep = d.appendingPathComponent("report.json")
            guard let a = try? fm.attributesOfItem(atPath: rep.path) else { continue }
            if let since, let m = a[.modificationDate] as? Date, m < since.addingTimeInterval(-1) { continue }
            return d
        }
        return nil
    }
}

/// 「测一次性能」: `tools/workspace.py psl simulator profile --link L` as a separate job (it takes the run lock
/// like every launch.py command). Stopping sends SIGINT first: profile's cleanup then powers the guest down.
public final class ProfileJob: @unchecked Sendable {
    public let link: SimLink
    public let profileDir: URL
    private let process: LauncherProcess
    private let lock = NSLock()
    private var _resultDir: URL?

    public static func spec(repo: RepoLocation, link: SimLink, python: String = LauncherProcess.defaultPython,
                            base: [String: String] = ProcessInfo.processInfo.environment) -> LauncherProcess.Spec {
        LauncherProcess.Spec(executable: python,
                             arguments: [repo.workspaceScript.path, "psl", "simulator", "profile", "--link", link.rawValue],
                             environment: LauncherProcess.environment(base: base), cwd: repo.root.path)
    }

    public init(spec: LauncherProcess.Spec, link: SimLink, profileDir: URL,
                onLine: @escaping @Sendable (OutStream, String) -> Void = { _, _ in },
                onExit: @escaping @Sendable (Int32) -> Void = { _ in }) {
        self.link = link
        self.profileDir = profileDir
        let box = WeakBox()
        process = LauncherProcess(spec: spec, onLine: { stream, line in
            if let d = ProfileRuns.dir(fromLogLine: line) { box.job?.setResult(d) }
            onLine(stream, line)
        }, onExit: onExit)
        box.job = self
    }

    private final class WeakBox: @unchecked Sendable { weak var job: ProfileJob? }

    private func setResult(_ d: URL) { lock.withLock { _resultDir = d } }

    public var pid: Int32 { process.pid }
    public var startedAt: Date? { process.startedAt }
    public var exitCode: Int32? { process.exitCode }
    public var outputTail: [String] { process.outputTail }

    public func start() throws {
        // profile reads nothing from stdin; close it so nothing waits on it
        try process.start()
        process.closeStdin()
    }

    @discardableResult
    public func waitExit(timeout: TimeInterval) -> Bool { process.waitExit(timeout: timeout) }

    /// The run directory: from the job's own log line, else the newest one for this link since the start.
    public var resultDir: URL? {
        if let d = lock.withLock({ _resultDir }) { return d }
        return ProfileRuns.newest(in: profileDir, link: link.rawValue, since: process.startedAt)
    }

    public func report() -> (URL, ProfileReport)? {
        guard let d = resultDir, let r = try? ProfileReport.load(dir: d) else { return nil }
        return (d, r)
    }

    /// SIGINT (profile powers the guest down in its cleanup), then SIGTERM, then SIGKILL. Blocking.
    public func stop(interruptWait: TimeInterval = 90, termWait: TimeInterval = 10, note: (String) -> Void = { _ in }) {
        guard process.exitCode == nil else { return }
        note("向测量任务发 SIGINT")
        process.send(signal: SIGINT)
        if process.waitExit(timeout: interruptWait) { return }
        note("向测量任务发 SIGTERM")
        process.send(signal: SIGTERM)
        if process.waitExit(timeout: termWait) { return }
        note("向测量任务发 SIGKILL")
        process.send(signal: SIGKILL)
        process.waitExit(timeout: 5)
    }
}
