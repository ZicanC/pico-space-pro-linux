import Foundation
import Testing
@testable import PSLSimCore

/// The shared contract fixtures (devtools/tests/fixtures/sim-gui) decode, and stale sessions are recognised.
@Suite struct ContractTests {
    @Test func sessionFixtureDecodes() throws {
        let d = try SessionFiles.decodeSession(TestPaths.fixture("session.json"))
        #expect(d.schema == "psl-sim-session/1")
        #expect(d.phase == .ready)
        #expect(d.isFull && d.link == "bypass" && d.qemu_pid == 41388)
        #expect(d.milestones.count == 3 && d.milestones.last?.text.hasPrefix("ready") == true)
        #expect(d.errors.count == 1 && d.errors[0].kind == .panel && d.errors[0].file == nil)
        #expect(d.ctl?.hasSuffix("ctl.sock") == true && d.qmp_tools?.hasSuffix("qmp-tools.sock") == true)
        #expect(d.exit_code == nil && d.recording == nil && d.ready_s == 16.4)
    }

    @Test func liveFixtureDecodes() throws {
        let l = try SessionFiles.decodeLive(TestPaths.fixture("live.json"))
        #expect(l.phase == .ready)
        #expect(l.input.mode == "view" && l.input.head?.count == 3 && l.input.yaw == -18)
        #expect(l.desktop.submit_fps == 71.6 && l.composed_fps == 4.2)
        #expect(l.latency.clock == "guest" && l.latency.n == 4 && l.latency.median_ms == 246.5)
        #expect(l.model?.view == "sbs" && l.model?.stale == false && l.model?.frame_no == 103)
        #expect(l.windows.first?.id == "browser" && l.windows.first?.pinned == false)
        #expect(l.no_output == nil)
    }

    @Test func ctlFixtureRepliesDecode() throws {
        let text = String(decoding: try TestPaths.fixture("ctl.jsonl"), as: UTF8.self)
        let live = String(decoding: try TestPaths.fixture("live.json"), as: UTF8.self)
        var n = 0
        for line in text.split(separator: "\n") where !line.isEmpty {
            let obj = try JSONSerialization.jsonObject(with: Data(line.utf8)) as! [String: Any]
            var rep = obj["reply"] as! [String: Any]
            if rep["live"] as? String == "$live.json" {
                rep["live"] = try JSONSerialization.jsonObject(with: Data(live.utf8))
            }
            let data = try JSONSerialization.data(withJSONObject: rep)
            let r = try JSONDecoder().decode(ControlReply.self, from: data)
            #expect(r.ok == (rep["ok"] as! Bool), "\(obj["name"]!)")
            if !r.ok { #expect(r.code != nil && r.error != nil) }
            if obj["name"] as? String == "status" { #expect(r.live?.phase == .ready) }
            if obj["name"] as? String == "view" { #expect(r.reply == "ok view=left" && r.view == "left") }
            n += 1
        }
        #expect(n >= 9)
    }

    @Test func unknownErrorKindStillDecodes() throws {
        var obj = try JSONSerialization.jsonObject(with: TestPaths.fixture("session.json")) as! [String: Any]
        obj["errors"] = [["t": 1.0, "kind": "something-new", "text": "x", "file": NSNull()]]
        let d = try SessionFiles.decodeSession(JSONSerialization.data(withJSONObject: obj))
        #expect(d.errors[0].kind == .other)
        obj["errors"] = [["t": 1.0, "kind": "desktop-build", "text": "x", "file": NSNull()]]
        obj["mode"] = "debug"
        let b = try SessionFiles.decodeSession(JSONSerialization.data(withJSONObject: obj))
        #expect(b.errors[0].kind == .desktopBuild && b.isDebug && !b.isFull && SessionHandle.screendumpDevice(b) == nil)
        #expect(SessionHandle.pollScheduler(b).budget > SessionHandle.pollScheduler(d).budget)
    }

    @Test func wrongSchemaIsRejected() throws {
        var obj = try JSONSerialization.jsonObject(with: TestPaths.fixture("session.json")) as! [String: Any]
        obj["schema"] = "psl-sim-session/2"
        #expect(throws: (any Error).self) { try SessionFiles.decodeSession(JSONSerialization.data(withJSONObject: obj)) }
    }

    @Test func staleSessionDetection() throws {
        var d = try SessionFiles.decodeSession(TestPaths.fixture("session.json"))
        let dir = TestPaths.tempDir("lock")
        defer { try? FileManager.default.removeItem(at: dir) }
        let lock = dir.appendingPathComponent(".session.lock")
        // running phase, pid dead: stale
        #expect(SessionFiles.isStale(d, lockPath: lock, alive: { _ in false }))
        // running phase, pid alive, nobody holds the lock (or no lock file): stale (a reused pid)
        #expect(SessionFiles.isStale(d, lockPath: lock, alive: { _ in true }))
        FileManager.default.createFile(atPath: lock.path, contents: Data())
        #expect(SessionFiles.isStale(d, lockPath: lock, alive: { _ in true }))
        // the lock held: live
        let fd = open(lock.path, O_RDWR)
        #expect(flock(fd, LOCK_EX | LOCK_NB) == 0)
        #expect(!SessionFiles.isStale(d, lockPath: lock, alive: { _ in true }))
        flock(fd, LOCK_UN)
        close(fd)
        // finished sessions are never stale; a fake has no lock
        d.phase = .stopped
        #expect(!SessionFiles.isStale(d, lockPath: lock, alive: { _ in false }))
        d.phase = .ready
        d.fake = true
        #expect(!SessionFiles.isStale(d, lockPath: nil, alive: { _ in true }))
        // our own pid is alive
        #expect(SessionFiles.pidAlive(getpid()))
    }

    @Test func sessionMatchesItsLauncher() throws {
        let d = try SessionFiles.decodeSession(TestPaths.fixture("session.json"))
        let at = Date(timeIntervalSince1970: d.started - 0.5)
        #expect(SessionHandle.matches(d, pid: d.pid, spawnedAt: at))
        #expect(!SessionHandle.matches(d, pid: d.pid + 1, spawnedAt: at))
        #expect(!SessionHandle.matches(d, pid: d.pid, spawnedAt: at.addingTimeInterval(10)))     // an older file
    }

    @Test func watcherSeesAtomicReplace() async throws {
        let dir = TestPaths.tempDir("watch")
        defer { try? FileManager.default.removeItem(at: dir) }
        let box = Box()
        let w = SessionWatcher(dir: dir, queue: DispatchQueue(label: "w")) { s, _ in box.set(s?.phase) }
        w.start()
        defer { w.stop() }
        var obj = try JSONSerialization.jsonObject(with: TestPaths.fixture("session.json")) as! [String: Any]
        obj["phase"] = "booting"
        let tmp = dir.appendingPathComponent(".s.tmp")
        try JSONSerialization.data(withJSONObject: obj).write(to: tmp)
        _ = try FileManager.default.replaceItemAt(dir.appendingPathComponent("session.json"), withItemAt: tmp)
        for _ in 0..<40 where box.get() != .booting { try await Task.sleep(nanoseconds: 50_000_000) }
        #expect(box.get() == .booting)
    }
}

final class Box: @unchecked Sendable {
    private let l = NSLock()
    private var v: Phase?
    func set(_ p: Phase?) { l.withLock { v = p } }
    func get() -> Phase? { l.withLock { v } }
}
