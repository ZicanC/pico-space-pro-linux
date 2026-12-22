import Foundation
import Testing
@testable import PSLSimCore
@testable import PSLSimUI

/// The pieces of `pslsim selftest --real` that run without QEMU: the metric table the 性能 tab and the real check
/// share, the launcher specs, and a busy lock making a scenario fail at once (no launcher is spawned).
@Suite struct RealSelftestTests {
    @Test func metricTableMatchesTheFixtureAndTheUI() throws {
        let l = try SessionFiles.decodeLive(TestPaths.fixture("live.json"))
        let full = LiveMetrics.shown(l, full: true)
        #expect(full.map(\.key) == ["desktop.submit_fps", "composed_fps", "latency.bridge_to_compose_ms", "model.pairs_fps",
                                    "model.in_fps", "model.drops", "model.in_age_ms", "model.eye_age_ms"])
        #expect(full.allSatisfy { !$0.label.isEmpty })
        #expect(full.allSatisfy { $0.value != nil }, "\(LiveMetrics.describe(full))")
        let fast = LiveMetrics.shown(l, full: false, latency: false)
        #expect(fast.map(\.key) == ["desktop.submit_fps", "composed_fps"])
        #expect(LiveMetrics.shown(l, full: false, debug: true).map(\.key) == ["desktop.submit_fps"])
        // the UI's tile titles are these labels
        #expect(S.perfSubmit == MetricLabel.submit && S.perfComposed == MetricLabel.composed && S.perfPairs == MetricLabel.pairs)
        #expect(S.perfLatency == MetricLabel.latency && S.perfModelIn == MetricLabel.modelIn && S.perfDrops == MetricLabel.drops)
        #expect(S.fps == MetricLabel.fps && S.ms == MetricLabel.ms)
        var empty = l
        empty.composed_fps = nil
        empty.model = nil
        let missing = LiveMetrics.shown(empty, full: true).filter { $0.value == nil }.map(\.key)
        #expect(missing.contains("composed_fps") && missing.contains("model.pairs_fps"))
        #expect(LiveMetrics.describe(missing.isEmpty ? [] : LiveMetrics.shown(empty, full: true)).contains("—"))
    }

    @Test func directAndBusySpecs() {
        let launcher = URL(fileURLWithPath: "/W/work/simulator/interactive/launch.py")
        var o = LaunchOptions()
        o.mode = .full
        o.display = .none
        let d = LauncherProcess.directSpec(launcher: launcher, options: o, python: "/usr/bin/python3", base: ["PATH": "/usr/bin"])
        #expect(d.executable == "/usr/bin/python3")
        #expect(d.arguments == ["-B", launcher.path] + o.startArgs())
        #expect(d.arguments.contains("--gui") && !d.arguments.contains("--fake"))
        #expect(d.cwd == "/W/work")
        #expect(d.environment["PYTHONUNBUFFERED"] == "1")
        let b = LauncherProcess.busyProbeSpec(launcher: launcher, python: "/usr/bin/python3", base: [:])
        #expect(b.arguments == ["-B", launcher.path, "smoke"])
        #expect(b.cwd == "/W/work")
        #expect(RealSelftest.Scenario(rawValue: "stop-booting") == .stopBooting)
        #expect(RealSelftest.Scenario.allCases.map(\.rawValue) == ["basic", "stop-preparing", "stop-booting", "stdin-eof", "qemu-crash", "no-tap"])
    }

    /// The guest's answer to "view where": the place in the picture, 0 ... 1.
    @Test func placeFromTheGuestsAnswer() {
        let p = EmbedDrive.place("OK 960.0 300.5 80 80", width: 1920, height: 1202)
        #expect(p?.x == 0.5 && p?.y == 0.25)
        #expect(EmbedDrive.place("ERR hidden", width: 1920, height: 1200) == nil)
        #expect(EmbedDrive.place(nil, width: 1920, height: 1200) == nil)
    }

    @Test func busyLockFailsWithoutSpawning() throws {
        let dir = TestPaths.tempDir("rst")
        defer { try? FileManager.default.removeItem(at: dir) }
        let lock = dir.appendingPathComponent(".session.lock")
        FileManager.default.createFile(atPath: lock.path, contents: nil)
        let fd = open(lock.path, O_RDWR)
        #expect(flock(fd, LOCK_EX | LOCK_NB) == 0)
        defer { close(fd) }
        let marker = dir.appendingPathComponent("spawned")
        let spec = LauncherProcess.Spec(executable: "/usr/bin/touch", arguments: [marker.path], environment: [:])
        let cfg = RealSelftest.Config(options: LaunchOptions(), spec: { _ in spec }, busySpec: spec,
                                      handle: SessionHandle(dir: dir, lockFile: lock), lockFile: lock, embed: false)
        let rep = RealSelftest(config: cfg).run([.basic])
        #expect(!rep.ok)
        #expect(rep.checks.count == 1 && rep.checks[0].name.contains("运行锁空闲"))
        #expect(!FileManager.default.fileExists(atPath: marker.path))
    }
}
