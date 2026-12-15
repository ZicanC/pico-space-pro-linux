import Foundation
import Testing
@testable import PSLSimCore

final class Lines: @unchecked Sendable {
    private let l = NSLock()
    private var v: [String] = []
    func add(_ s: String) { l.withLock { v.append(s) } }
    var all: [String] { l.withLock { v } }
}

/// Spawning, the line stream and the stop escalation ctl → stdin → SIGTERM → SIGKILL (→ a leftover QEMU).
@Suite(.serialized) struct LauncherProcessTests {
    let quick = StopTimeouts(ctl: 1, stdin: 0.5, term: 0.5, kill: 2, qemu: 1)

    func sh(_ script: String) -> LauncherProcess.Spec {
        LauncherProcess.Spec(executable: "/bin/sh", arguments: ["-c", script], environment: LauncherProcess.environment(base: [:]))
    }

    @Test func linesAndExitCode() throws {
        let got = Lines()
        let p = LauncherProcess(spec: sh("printf 'a\\nb\\r[状态] x\\rc'; echo oops >&2; exit 3"), onLine: { _, l in got.add(l) })
        try p.start()
        #expect(p.waitExit(timeout: 5))
        #expect(p.exitCode == 3)
        #expect(Set(got.all) == Set(["a", "b", "[状态] x", "c", "oops"]))
        #expect(p.stderrTail == ["oops"])
    }

    @Test func environment() {
        let env = LauncherProcess.environment(base: ["PATH": "/usr/bin:/bin"])
        #expect(env["PATH"] == "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
        #expect(env["PYTHONUNBUFFERED"] == "1")
        #expect(LauncherProcess.environment(base: ["PATH": "/opt/homebrew/bin:/x"])["PATH"] == "/usr/local/bin:/opt/homebrew/bin:/x")
    }

    @Test func stopsAtStdinWhenEOFIsEnough() throws {
        let p = LauncherProcess(spec: sh("cat >/dev/null; exit 0"))
        try p.start()
        let r = p.stop(ctlPath: nil, qemuPid: nil, timeouts: quick)
        #expect(r.stage == .stdin && r.exited && r.exitCode == 0 && !r.qemuKilled)
    }

    @Test func termWhenStdinIsIgnored() throws {
        let p = LauncherProcess(spec: sh("exec /bin/sleep 600"))
        try p.start()
        let r = p.stop(ctlPath: "/tmp/psl-no-ctl-\(getpid()).sock", qemuPid: nil, timeouts: quick)
        #expect(r.stage == .term && r.exited && r.exitCode == 128 + SIGTERM)
        #expect(r.steps.first?.hasPrefix("ctl stop 发不出去") == true)
    }

    @Test func killReachedWhenTermIsIgnored() throws {
        let p = LauncherProcess(spec: sh("trap '' TERM INT; exec /bin/sleep 600"))
        try p.start()
        Thread.sleep(forTimeInterval: 0.2)
        let r = p.stop(ctlPath: nil, qemuPid: nil, timeouts: quick)
        #expect(r.stage == .kill && r.exited && r.exitCode == 128 + SIGKILL)
    }

    /// After SIGKILL of the launcher, a QEMU it left behind is ended, but only while `ps` still names it
    /// qemu-system-aarch64; any other process with that pid is left alone.
    @Test func leftoverQemuOnlyIfNamedQemu() throws {
        let dir = TestPaths.tempDir("qemu")
        defer { try? FileManager.default.removeItem(at: dir) }
        let fakeQemu = dir.appendingPathComponent(LauncherProcess.qemuName)
        try FileManager.default.createSymbolicLink(at: fakeQemu, withDestinationURL: URL(fileURLWithPath: "/bin/sleep"))
        let q = Process()
        q.executableURL = fakeQemu
        q.arguments = ["600"]
        try q.run()
        let other = Process()
        other.executableURL = URL(fileURLWithPath: "/bin/sleep")
        other.arguments = ["600"]
        try other.run()
        defer { other.terminate(); q.terminate() }
        Thread.sleep(forTimeInterval: 0.2)
        #expect(LauncherProcess.isQemu(pid: q.processIdentifier))
        #expect(!LauncherProcess.isQemu(pid: other.processIdentifier))

        let p1 = LauncherProcess(spec: sh("trap '' TERM INT; exec /bin/sleep 600"))
        try p1.start()
        Thread.sleep(forTimeInterval: 0.2)
        let r1 = p1.stop(ctlPath: nil, qemuPid: other.processIdentifier, timeouts: quick)
        #expect(r1.stage == .kill && !r1.qemuKilled)
        #expect(other.isRunning)

        let p2 = LauncherProcess(spec: sh("trap '' TERM INT; exec /bin/sleep 600"))
        try p2.start()
        Thread.sleep(forTimeInterval: 0.2)
        let r2 = p2.stop(ctlPath: nil, qemuPid: q.processIdentifier, timeouts: quick)
        #expect(r2.stage == .kill && r2.qemuKilled)
        q.waitUntilExit()
        #expect(!q.isRunning)

        // a clean exit at the ctl or stdin step never touches qemu_pid
        let p3 = LauncherProcess(spec: sh("cat >/dev/null"))
        try p3.start()
        let r3 = p3.stop(ctlPath: nil, qemuPid: other.processIdentifier, timeouts: quick)
        #expect(r3.stage == .stdin && !r3.qemuKilled && other.isRunning)
    }

    @Test func specs() throws {
        let repo = RepoLocation(root: URL(fileURLWithPath: "/R"), work: URL(fileURLWithPath: "/B/work"), source: "t")
        var o = LaunchOptions()
        o.mode = .full
        let g = LauncherProcess.guiSpec(repo: repo, options: o, base: ["PATH": "/usr/bin"])
        #expect(g.executable == "/usr/bin/python3")
        #expect(Array(g.arguments.prefix(5)) == ["/R/tools/workspace.py", "psl", "simulator", "start", "--gui"])
        #expect(g.environment["PYTHONUNBUFFERED"] == "1" && g.cwd == "/R")
        let f = LauncherProcess.fakeSpec(launcher: URL(fileURLWithPath: "/W/launch.py"), out: URL(fileURLWithPath: "/o"), options: o)
        #expect(Array(f.arguments.prefix(7)) == ["-B", "/W/launch.py", "start", "--gui", "--fake", "--out", "/o"])
    }
}
