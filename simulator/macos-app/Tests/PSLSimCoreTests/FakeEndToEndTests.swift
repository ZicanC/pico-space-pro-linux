import Foundation
import Testing
@testable import PSLSimCore

/// launch.py start --gui --fake end to end, through the same code the app and pslsim use.
@Suite(.serialized) struct FakeEndToEndTests {
    @Test(.enabled(if: TestPaths.hasPython)) func selftestFake() throws {
        let rep = Selftest(launcher: TestPaths.launcher, python: TestPaths.python).run()
        for c in rep.checks where !c.ok { Issue.record("\(c.name)：\(c.detail)") }
        #expect(rep.ok)
        #expect(rep.checks.count >= 25)
    }

    /// The stop escalation's first step against the stand-in: ctl stop is enough, exit 0.
    @Test(.enabled(if: TestPaths.hasPython)) func ctlStopIsTheFirstStep() throws {
        let out = TestPaths.tempDir("fake-stop")
        defer { try? FileManager.default.removeItem(at: out) }
        let p = LauncherProcess(spec: LauncherProcess.fakeSpec(launcher: TestPaths.launcher, out: out, options: LaunchOptions(),
                                                               python: TestPaths.python))
        try p.start()
        let h = SessionHandle(dir: out, lockFile: nil)
        let d = h.wait(timeout: 20) { $0.phase == .booting || $0.phase == .ready }
        #expect(d != nil)
        let r = p.stop(ctlPath: d?.ctl, qemuPid: d?.qemu_pid, timeouts: StopTimeouts(ctl: 10, stdin: 2, term: 2, kill: 2))
        #expect(r.stage == .ctl && r.exitCode == 0)
        #expect(h.session()?.phase == .stopped)
    }

    /// Closing stdin (as an app crash does) stops the stand-in with exit 0.
    @Test(.enabled(if: TestPaths.hasPython)) func stdinEOFStops() throws {
        let out = TestPaths.tempDir("fake-eof")
        defer { try? FileManager.default.removeItem(at: out) }
        let p = LauncherProcess(spec: LauncherProcess.fakeSpec(launcher: TestPaths.launcher, out: out, options: LaunchOptions(),
                                                               python: TestPaths.python))
        try p.start()
        let h = SessionHandle(dir: out, lockFile: nil)
        #expect(h.wait(timeout: 20) { $0.phase == .ready } != nil)
        p.closeStdin()
        #expect(p.waitExit(timeout: 10) && p.exitCode == 0)
        #expect(h.session()?.phase == .stopped)
    }

    /// --shell and --classic of the command line tool take no value: what comes after them counts, and nothing has to.
    /// --fake stays in front: a switch that swallows it would start the real simulator.
    @Test(.enabled(if: TestPaths.hasPython), arguments: ["shell", "classic"], [true, false])
    func rulesAreSwitches(_ rules: String, _ last: Bool) throws {
        let out = TestPaths.tempDir("fake-tool")
        defer { try? FileManager.default.removeItem(at: out) }
        let p = Process()
        p.executableURL = TestPaths.tool
        p.arguments = ["start", "--fake", "--out", out.path, "--launcher", TestPaths.launcher.path, "--python", TestPaths.python]
            + (last ? ["--mode", "full", "--\(rules)"] : ["--\(rules)", "--mode", "full"])
        p.environment = ProcessInfo.processInfo.environment.merging(["PSL_SIMFAKE_FAIL": "die"]) { $1 }   // it ends by itself
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        try p.run()
        p.waitUntilExit()
        let d = SessionHandle(dir: out, lockFile: nil).session()
        #expect(d?.isFull == true)
        #expect(d?.desktop == rules)
        #expect(d?.setup == false)
    }

    /// The same for --setup, and the launcher takes it.
    @Test(.enabled(if: TestPaths.hasPython), arguments: [true, false]) func setupIsASwitch(_ last: Bool) throws {
        let out = TestPaths.tempDir("fake-setup")
        defer { try? FileManager.default.removeItem(at: out) }
        let p = Process()
        p.executableURL = TestPaths.tool
        p.arguments = ["start", "--fake", "--out", out.path, "--launcher", TestPaths.launcher.path, "--python", TestPaths.python]
            + (last ? ["--mode", "debug", "--setup"] : ["--setup", "--mode", "debug"])
        p.environment = ProcessInfo.processInfo.environment.merging(["PSL_SIMFAKE_FAIL": "die"]) { $1 }   // it ends by itself
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        try p.run()
        p.waitUntilExit()
        let d = SessionHandle(dir: out, lockFile: nil).session()
        #expect(d?.isDebug == true && d?.desktop == "shell")
        #expect(d?.setup == true)
    }

    /// PSL_SIMFAKE_FAIL plays failures: the errors[] kinds and exit codes the app shows.
    @Test(.enabled(if: TestPaths.hasPython), arguments: [("die", 1, SessionError.Kind.die), ("qemu-exit", 6, .qemuExit)])
    func failures(_ fail: String, _ code: Int32, _ kind: SessionError.Kind) throws {
        let out = TestPaths.tempDir("fake-\(fail)")
        defer { try? FileManager.default.removeItem(at: out) }
        var spec = LauncherProcess.fakeSpec(launcher: TestPaths.launcher, out: out, options: LaunchOptions(), python: TestPaths.python)
        spec.environment["PSL_SIMFAKE_FAIL"] = fail
        let p = LauncherProcess(spec: spec)
        try p.start()
        #expect(p.waitExit(timeout: 20) && p.exitCode == code)
        let d = SessionHandle(dir: out, lockFile: nil).session()
        #expect(d?.phase == .failed && d?.exit_code == Int(code))
        #expect(d?.errors.first?.kind == kind)
    }
}
