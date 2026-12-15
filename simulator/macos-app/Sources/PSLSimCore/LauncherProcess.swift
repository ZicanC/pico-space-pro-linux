import Foundation

public enum OutStream: String, Sendable { case stdout, stderr }

/// How long each step of the stop escalation waits for the launcher to exit.
public struct StopTimeouts: Sendable {
    public var ctl: TimeInterval        // after ctl `stop`: the guest powers down (launch.py waits up to 60 s)
    public var stdin: TimeInterval      // after closing stdin (EOF means stop)
    public var term: TimeInterval       // after SIGTERM
    public var kill: TimeInterval       // after SIGKILL
    public var qemu: TimeInterval       // after SIGTERM to a QEMU the launcher left behind

    public init(ctl: TimeInterval = 75, stdin: TimeInterval = 15, term: TimeInterval = 10, kill: TimeInterval = 5,
                qemu: TimeInterval = 5) {
        self.ctl = ctl; self.stdin = stdin; self.term = term; self.kill = kill; self.qemu = qemu
    }
}

public enum StopStage: String, Sendable, Comparable {
    case none, ctl, stdin, term, kill
    static let order: [StopStage] = [.none, .ctl, .stdin, .term, .kill]
    public static func < (a: StopStage, b: StopStage) -> Bool { order.firstIndex(of: a)! < order.firstIndex(of: b)! }
}

public struct StopResult: Sendable {
    /// The last step that was needed (the launcher exited after it).
    public var stage: StopStage
    public var exited: Bool
    public var exitCode: Int32?
    /// A QEMU the launcher left behind was ended (only after SIGTERM/SIGKILL of the launcher, and only if
    /// `ps -o comm=` still names qemu-system-aarch64).
    public var qemuKilled: Bool
    public var steps: [String]
}

/// The launcher child (`workspace.py psl simulator start --gui …`, or launch.py --fake): spawn with a stdin pipe
/// that stays open (EOF means stop), a line stream of stdout/stderr, and the stop escalation
/// ctl stop → close stdin → SIGTERM → SIGKILL (then a leftover QEMU).
public final class LauncherProcess: @unchecked Sendable {
    public struct Spec: Sendable, Equatable {
        public var executable: String
        public var arguments: [String]
        public var environment: [String: String]
        public var cwd: String?

        public init(executable: String, arguments: [String], environment: [String: String], cwd: String? = nil) {
            self.executable = executable; self.arguments = arguments; self.environment = environment; self.cwd = cwd
        }

        public var commandLine: String { ([executable] + arguments).joined(separator: " ") }
    }

    public static let defaultPython = "/usr/bin/python3"
    public static let qemuName = "qemu-system-aarch64"

    /// A Finder-launched app has PATH=/usr/bin:/bin:/usr/sbin:/sbin: fast mode needs Homebrew's QEMU and the
    /// QEMU rebuild needs ninja and pkg-config, so Homebrew goes first. Python output unbuffered.
    public static func environment(base: [String: String] = ProcessInfo.processInfo.environment) -> [String: String] {
        var env = base
        let path = env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"
        var parts = path.split(separator: ":").map(String.init)
        for p in ["/usr/local/bin", "/opt/homebrew/bin"] where !parts.contains(p) { parts.insert(p, at: 0) }
        env["PATH"] = parts.joined(separator: ":")
        env["PYTHONUNBUFFERED"] = "1"
        return env
    }

    /// The real launcher through the workspace (it syncs the checkout into WORK, then execs psl and launch.py:
    /// the child's pid is the launcher's).
    public static func guiSpec(repo: RepoLocation, options: LaunchOptions, python: String = defaultPython,
                               base: [String: String] = ProcessInfo.processInfo.environment) -> Spec {
        Spec(executable: python, arguments: [repo.workspaceScript.path, "psl", "simulator"] + options.startArgs(),
             environment: environment(base: base), cwd: repo.root.path)
    }

    /// The real launcher run straight from the build copy's launch.py, without the workspace sync (regress runs
    /// in WORK after its own sync; `pslsim selftest --real --launcher PATH`). Same session files and lock.
    public static func directSpec(launcher: URL, options: LaunchOptions, python: String = defaultPython,
                                  base: [String: String] = ProcessInfo.processInfo.environment) -> Spec {
        Spec(executable: python, arguments: ["-B", launcher.path] + options.startArgs(),
             environment: environment(base: base),
             cwd: launcher.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().path)
    }

    /// A second launch.py job (`smoke`) for the lock check: it must exit 4 while a session holds the run lock.
    public static func busyProbeSpec(launcher: URL, python: String = defaultPython,
                                     base: [String: String] = ProcessInfo.processInfo.environment) -> Spec {
        Spec(executable: python, arguments: ["-B", launcher.path, "smoke"], environment: environment(base: base),
             cwd: launcher.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().path)
    }

    /// The --fake stand-in, run straight from a launch.py (no workspace sync, no lock).
    public static func fakeSpec(launcher: URL, out: URL, options: LaunchOptions, python: String = defaultPython,
                                base: [String: String] = ProcessInfo.processInfo.environment) -> Spec {
        Spec(executable: python, arguments: ["-B", launcher.path] + options.fakeArgs(out: out.path),
             environment: environment(base: base), cwd: nil)
    }

    public let spec: Spec
    private let lock = NSLock()
    private let process = Process()
    private let stdinPipe = Pipe()
    private let outPipe = Pipe()
    private let errPipe = Pipe()
    private let exited = DispatchSemaphore(value: 0)
    private let outDone = DispatchSemaphore(value: 0)
    private let errDone = DispatchSemaphore(value: 0)
    private var partial: [OutStream: Data] = [:]
    private var _stderrTail: [String] = []
    private var _outputTail: [String] = []
    private var _exitCode: Int32?
    private var _stdinOpen = true
    private let onLine: @Sendable (OutStream, String) -> Void
    private let onExit: @Sendable (Int32) -> Void
    public private(set) var startedAt: Date?

    public init(spec: Spec, onLine: @escaping @Sendable (OutStream, String) -> Void = { _, _ in },
                onExit: @escaping @Sendable (Int32) -> Void = { _ in }) {
        self.spec = spec
        self.onLine = onLine
        self.onExit = onExit
    }

    public var pid: Int32 { process.processIdentifier }
    public var isRunning: Bool { lock.withLock { _exitCode == nil } && startedAt != nil }
    public var exitCode: Int32? { lock.withLock { _exitCode } }
    public var stderrTail: [String] { lock.withLock { _stderrTail } }
    public var outputTail: [String] { lock.withLock { _outputTail } }

    public func start() throws {
        process.executableURL = URL(fileURLWithPath: spec.executable)
        process.arguments = spec.arguments
        process.environment = spec.environment
        if let cwd = spec.cwd { process.currentDirectoryURL = URL(fileURLWithPath: cwd) }
        process.standardInput = stdinPipe
        process.standardOutput = outPipe
        process.standardError = errPipe
        for (pipe, stream, done) in [(outPipe, OutStream.stdout, outDone), (errPipe, .stderr, errDone)] {
            pipe.fileHandleForReading.readabilityHandler = { [weak self] h in
                let d = h.availableData
                if d.isEmpty {
                    h.readabilityHandler = nil
                    self?.flush(stream)
                    done.signal()
                } else {
                    self?.feed(stream, d)
                }
            }
        }
        process.terminationHandler = { [weak self] p in
            guard let self else { return }
            // let the last lines arrive first (a build job that outlives a killed launcher keeps the pipes
            // open: do not wait for it forever)
            _ = self.outDone.wait(timeout: .now() + 1)
            _ = self.errDone.wait(timeout: .now() + 1)
            let code = p.terminationReason == .uncaughtSignal ? 128 + p.terminationStatus : p.terminationStatus
            self.lock.withLock { self._exitCode = code }
            self.exited.signal()
            self.onExit(code)
        }
        try process.run()
        startedAt = Date()
        // our copies of the child's ends are not needed (Process closes them); keep the stdin write end open
    }

    private func feed(_ stream: OutStream, _ d: Data) {
        var lines: [String] = []
        lock.withLock {
            var buf = (partial[stream] ?? Data()) + d
            while let i = buf.firstIndex(where: { $0 == 0x0A || $0 == 0x0D }) {
                let line = String(decoding: buf[buf.startIndex..<i], as: UTF8.self)
                buf = Data(buf[(i + 1)...])
                if !line.trimmingCharacters(in: .whitespaces).isEmpty { lines.append(line) }
            }
            partial[stream] = buf
            record(stream, lines)
        }
        for l in lines { onLine(stream, l) }
    }

    private func flush(_ stream: OutStream) {
        var line: String?
        lock.withLock {
            if let buf = partial[stream], !buf.isEmpty {
                let s = String(decoding: buf, as: UTF8.self)
                if !s.trimmingCharacters(in: .whitespaces).isEmpty { line = s; record(stream, [s]) }
            }
            partial[stream] = Data()
        }
        if let line { onLine(stream, line) }
    }

    private func record(_ stream: OutStream, _ lines: [String]) {
        guard !lines.isEmpty else { return }
        _outputTail.append(contentsOf: lines)
        if _outputTail.count > 200 { _outputTail.removeFirst(_outputTail.count - 200) }
        if stream == .stderr {
            _stderrTail.append(contentsOf: lines)
            if _stderrTail.count > 60 { _stderrTail.removeFirst(_stderrTail.count - 60) }
        }
    }

    /// Writes a line to the launcher's stdin (a/l/r/s switch the preview there too).
    public func writeLine(_ s: String) {
        lock.withLock {
            guard _stdinOpen else { return }
            try? stdinPipe.fileHandleForWriting.write(contentsOf: Data((s + "\n").utf8))
        }
    }

    /// EOF on the launcher's stdin: it stops (the same as the app going away).
    public func closeStdin() {
        lock.withLock {
            guard _stdinOpen else { return }
            _stdinOpen = false
            try? stdinPipe.fileHandleForWriting.close()
        }
    }

    public func send(signal sig: Int32) {
        guard startedAt != nil, exitCode == nil else { return }
        kill(pid, sig)
    }

    /// Waits for the exit; true if it exited within the timeout.
    @discardableResult
    public func waitExit(timeout: TimeInterval) -> Bool {
        if exitCode != nil { return true }
        if exited.wait(timeout: .now() + timeout) == .success {
            exited.signal()          // later waiters see it too
            return true
        }
        return exitCode != nil
    }

    /// `ps -o comm=` for a pid (empty when it is gone).
    public static func command(of pid: Int32) -> String {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/ps")
        p.arguments = ["-o", "comm=", "-p", String(pid)]
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return "" }
        let d = out.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return String(decoding: d, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    public static func isQemu(pid: Int32) -> Bool {
        guard pid > 0 else { return false }
        let c = command(of: pid)
        return (c as NSString).lastPathComponent == qemuName
    }

    /// Ends a QEMU the launcher left behind: SIGTERM, then SIGKILL; only while `ps` names it QEMU.
    public static func endLeftoverQemu(_ qpid: Int32, wait: TimeInterval) -> Bool {
        guard isQemu(pid: qpid) else { return false }
        kill(qpid, SIGTERM)
        let end = Date().addingTimeInterval(wait)
        while Date() < end {
            if !SessionFiles.pidAlive(qpid) || !isQemu(pid: qpid) { return true }
            Thread.sleep(forTimeInterval: 0.1)
        }
        if isQemu(pid: qpid) { kill(qpid, SIGKILL) }
        return true
    }

    /// The stop escalation. Blocking: call it off the main thread.
    public func stop(ctlPath: String?, qemuPid: Int32?, timeouts: StopTimeouts = StopTimeouts(),
                     note: @Sendable (String) -> Void = { _ in }) -> StopResult {
        var steps: [String] = []
        func step(_ s: String) { steps.append(s); note(s) }
        var stage = StopStage.none
        if exitCode == nil, let ctlPath {
            stage = .ctl
            do {
                let r = try ControlClient(path: ctlPath, timeout: 5).stop()
                step("ctl stop：\(r.ok ? "已接受" : (r.error ?? "被拒绝"))")
            } catch {
                step("ctl stop 发不出去：\(error)")
            }
            waitExit(timeout: timeouts.ctl)
        }
        if exitCode == nil {
            stage = .stdin
            step("关闭启动器的标准输入")
            closeStdin()
            waitExit(timeout: timeouts.stdin)
        }
        if exitCode == nil {
            stage = .term
            step("向启动器发 SIGTERM")
            send(signal: SIGTERM)
            waitExit(timeout: timeouts.term)
        }
        if exitCode == nil {
            stage = .kill
            step("向启动器发 SIGKILL")
            send(signal: SIGKILL)
            waitExit(timeout: timeouts.kill)
        }
        var qemuKilled = false
        if stage >= .term, let q = qemuPid, q > 0 {
            qemuKilled = LauncherProcess.endLeftoverQemu(q, wait: timeouts.qemu)
            if qemuKilled { step("结束了留下的 QEMU（pid \(q)）") }
        }
        closeStdin()
        return StopResult(stage: stage, exited: exitCode != nil, exitCode: exitCode, qemuKilled: qemuKilled, steps: steps)
    }
}
