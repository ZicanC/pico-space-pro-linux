import Foundation
import Testing
@testable import PSLSimCore

/// ToolsChannel under a wedged or flaky QEMU, LineSocket's reads, the modifier fallback, the poll schedule
/// after an outlier.
@Suite struct ChannelTests {
    static let greeting = #"{"QMP": {"version": {"qemu": {"micro": 0, "minor": 1, "major": 11}}, "capabilities": []}}"#

    final class Flag: @unchecked Sendable {
        private let l = NSLock()
        private var v: [String] = []
        func add(_ s: String) { l.withLock { v.append(s) } }
        var all: [String] { l.withLock { v } }
    }

    /// close() runs on the main actor (停止, the session leaving ready): it must not wait for a screendump that
    /// QEMU never answers.
    @Test func closeReturnsAtOnceWhileAScreendumpHangs() throws {
        let d = TestPaths.tempDir("ch1")
        let srv = try LineServer(path: d.appendingPathComponent("q.sock").path) { send, line in
            guard let line else { send(ChannelTests.greeting); return }
            if line.contains("screendump") { return }          // never answers
            send(#"{"return": {}}"#)
        }
        defer { srv.stop() }
        let ch = ToolsChannel(path: srv.path, timeout: 10)
        let done = Flag()
        let t = Thread {
            do { _ = try ch.screendump(to: d.appendingPathComponent("x.ppm").path, device: nil) } catch { done.add("\(error)") }
            done.add("returned")
        }
        t.start()
        Thread.sleep(forTimeInterval: 0.3)
        let t0 = Date()
        ch.close()
        #expect(Date().timeIntervalSince(t0) < 0.2, "close() blocked")
        // the dump in flight fails soon (the socket was shut down), not after the 10 s timeout
        let end = Date().addingTimeInterval(2)
        while !done.all.contains("returned") && Date() < end { Thread.sleep(forTimeInterval: 0.02) }
        #expect(done.all.contains("returned"))
        // nothing new connects after close
        ch.send([.key(qcode: "a", down: true)])
        ch.drain()
        #expect(!srv.lines.contains { $0.contains("\"a\"") })
    }

    /// While QEMU is busy with a screendump, positions wait: of all of them only the last is sent.
    @Test func waitingPositionsAreMerged() throws {
        let d = TestPaths.tempDir("ch-pos")
        let srv = try LineServer(path: d.appendingPathComponent("q.sock").path) { send, line in
            guard let line else { send(ChannelTests.greeting); return }
            if line.contains("screendump") { Thread.sleep(forTimeInterval: 0.3) }
            send(#"{"return": {}}"#)
        }
        defer { srv.stop() }
        let ch = ToolsChannel(path: srv.path, keepWire: true)
        defer { ch.close() }
        let t = Thread { _ = try? ch.screendump(to: d.appendingPathComponent("x.ppm").path, device: nil) }
        t.start()
        Thread.sleep(forTimeInterval: 0.1)
        for i in 1...20 { ch.send([.abs(axis: "x", value: i), .abs(axis: "y", value: 100 + i)]) }
        ch.send([.button(name: "left", down: true)])
        ch.send([.abs(axis: "x", value: 500)])
        ch.drain()
        let sent = ch.wire.filter { $0.contains("input-send-event") }
        #expect(sent.count == 3 && ch.merged == 19, "\(sent)")
        #expect(sent.first?.contains(#""axis": "x", "value": 20}"#) == true && sent.first?.contains(#""axis": "y", "value": 120}"#) == true)
        #expect(sent.last?.contains(#""value": 500}"#) == true && sent.last?.contains(#""axis": "y""#) == false)
        #expect(ToolsChannel.onlyReleases([.abs(axis: "x", value: 1), .button(name: "left", down: false)]))
    }

    /// The ups of a release are sent again once after a failure; a batch with a down in it is not.
    @Test func releaseBatchIsRetriedOnceAndDownsAreNot() throws {
        let d = TestPaths.tempDir("ch2")
        final class Count: @unchecked Sendable { var n = 0; let l = NSLock() }
        let c = Count()
        let srv = try LineServer(path: d.appendingPathComponent("q.sock").path) { send, line in
            guard let line else { send(ChannelTests.greeting); return }
            if line.contains("input-send-event") {
                let k = c.l.withLock { c.n += 1; return c.n }
                if k == 2 || k == 4 { send(#"{"error": {"class": "GenericError", "desc": "transient"}}"#); return }
            }
            send(#"{"return": {}}"#)
        }
        defer { srv.stop() }
        let ch = ToolsChannel(path: srv.path, timeout: 5)
        let enc = InputEncoder()
        enc.begin(flags: 0)
        let results = Flag()
        ch.send(enc.keyCode(0x0D, down: true))                                  // 1: w down
        ch.send(enc.releaseAll()) { e in results.add(e == nil ? "ok" : "\(e!)") } // 2 fails, 3: the retry
        ch.send(enc.keyCode(0x00, down: true)) { e in results.add(e == nil ? "ok" : "fail") } // 4 fails: no retry
        ch.drain()
        let ups = srv.lines.filter { $0.contains("\"down\": false") && $0.contains("\"w\"") }
        #expect(ups.count == 2, "\(srv.lines)")
        #expect(results.all == ["ok", "fail"])
        #expect(ch.retries == 1 && ch.errors == 2)
        #expect(srv.lines.filter { $0.contains("\"down\": true") && $0.contains("\"a\"") }.count == 1)
        ch.close()
    }

    /// While a screendump stalls, motion is merged instead of queued per event, and keys keep their place.
    @Test func motionIsMergedBehindAStallAndKeepsItsOrder() throws {
        let d = TestPaths.tempDir("ch3")
        let srv = try LineServer(path: d.appendingPathComponent("q.sock").path) { send, line in
            guard let line else { send(ChannelTests.greeting); return }
            if line.contains("screendump") { Thread.sleep(forTimeInterval: 0.8) }
            send(#"{"return": {}}"#)
        }
        defer { srv.stop() }
        let ch = ToolsChannel(path: srv.path, timeout: 10, keepWire: true)
        ch.send([.key(qcode: "f12", down: false)])          // connect first
        ch.drain()
        let t = Thread { _ = try? ch.screendump(to: d.appendingPathComponent("x.ppm").path, device: nil) }
        t.start()
        Thread.sleep(forTimeInterval: 0.1)
        for _ in 0..<40 { ch.send([.rel(axis: "x", value: 2)]) }
        ch.send([.key(qcode: "w", down: true)])
        for _ in 0..<10 { ch.send([.rel(axis: "x", value: 1), .rel(axis: "y", value: -1)]) }
        ch.drain()
        let inputs = ch.wire.filter { $0.contains("input-send-event") }.dropFirst()
        #expect(inputs.count == 3, "\(inputs)")
        let lines = Array(inputs)
        #expect(lines.count == 3 && lines[0].contains("\"value\": 80") && lines[1].contains("\"w\"")
                && lines[2].contains("\"value\": 10") && lines[2].contains("\"value\": -10"), "\(lines)")
        #expect(ch.merged == 39 + 9)
        ch.close()
    }

    /// QEMU gone: the first event waits for one connect, the rest fail at once (no 3 s connect per event).
    @Test func failedConnectBacksOff() throws {
        let d = TestPaths.tempDir("ch4")
        defer { try? FileManager.default.removeItem(at: d) }
        let ch = ToolsChannel(path: d.appendingPathComponent("none.sock").path, timeout: 2)
        let t0 = Date()
        for i in 0..<20 { ch.send([.key(qcode: "a", down: i % 2 == 0)]) }
        ch.drain()
        #expect(Date().timeIntervalSince(t0) < 5, "\(Date().timeIntervalSince(t0)) s")
        #expect(ch.errors >= 20)
        ch.close()
    }

    @Test func lineSocketReadsSplitAndLongLines() throws {
        let d = TestPaths.tempDir("ch5")
        let long = String(repeating: "x", count: 10_000)
        let srv = try LineServer(path: d.appendingPathComponent("l.sock").path) { send, line in
            guard line == nil else { return }
            send("a\nb\n")
            Thread.sleep(forTimeInterval: 0.05)
            send("c")
            send(long)
        }
        defer { srv.stop() }
        let s = try LineSocket(path: srv.path, connectTimeout: 2, ioTimeout: 2)
        var got: [String] = []
        for _ in 0..<5 { got.append(String(decoding: try s.readLine() ?? Data(), as: UTF8.self)) }
        #expect(got == ["a", "b", "", "c", long])
        s.close()
    }

    /// Events with no device-dependent bits (remapping or virtual keyboards, screen sharing).
    @Test func modifiersWithoutDeviceBitsUseTheKeyCode() {
        let e = InputEncoder()
        e.begin(flags: 0)
        #expect(e.flagsChanged(KeyMap.controlFlag, keyCode: 0x3B) == [.key(qcode: "ctrl", down: true)])
        #expect(e.flagsChanged(KeyMap.controlFlag | KeyMap.shiftFlag, keyCode: 0x38) == [.key(qcode: "shift", down: true)])
        #expect(e.flagsChanged(KeyMap.controlFlag | KeyMap.shiftFlag, keyCode: 0x3C) == [.key(qcode: "shift_r", down: true)])
        // right shift up while left is still down: the flag stays set, the key toggles
        #expect(e.flagsChanged(KeyMap.controlFlag | KeyMap.shiftFlag, keyCode: 0x3C) == [.key(qcode: "shift_r", down: false)])
        #expect(e.flagsChanged(KeyMap.controlFlag, keyCode: 0x38) == [.key(qcode: "shift", down: false)])
        #expect(e.flagsChanged(0, keyCode: 0x3B) == [.key(qcode: "ctrl", down: false)])
        #expect(e.heldKeys.isEmpty)
        // with device bits the per-bit diff still decides (the key code is not needed)
        #expect(e.flagsChanged(0x0001 | KeyMap.controlFlag, keyCode: 0x3B) == [.key(qcode: "ctrl", down: true)])
        #expect(e.flagsChanged(0, keyCode: 0x3B) == [.key(qcode: "ctrl", down: false)])
    }

    /// Failed dumps reach the model (the 画面 caption), not only the poller's own counters.
    @Test func screendumpErrorsAreReported() throws {
        let d = TestPaths.tempDir("ch6")
        let srv = try LineServer(path: d.appendingPathComponent("q.sock").path) { send, line in
            guard let line else { send(ChannelTests.greeting); return }
            if line.contains("screendump") { send(#"{"error": {"class": "GenericError", "desc": "no console"}}"#); return }
            send(#"{"return": {}}"#)
        }
        defer { srv.stop() }
        let ch = ToolsChannel(path: srv.path, timeout: 5)
        final class Last: @unchecked Sendable {
            let l = NSLock()
            var st: FrameStats?
            var frames = 0
        }
        let last = Last()
        let p = FramePoller(channel: ch, device: nil, onError: { st in last.l.withLock { last.st = st } }) { _, _ in
            last.l.withLock { last.frames += 1 }
        }
        try p.start()
        let end = Date().addingTimeInterval(4)
        while last.l.withLock({ last.st == nil }) && Date() < end { Thread.sleep(forTimeInterval: 0.05) }
        p.stop()
        ch.close()
        let st = last.l.withLock { last.st }
        #expect(st?.errors ?? 0 >= 1)
        #expect(st?.lastError?.contains("no console") == true, "\(String(describing: st?.lastError))")
        #expect(last.l.withLock { last.frames } == 0)
    }

    /// Every dump is a file on the disk: while the picture stands still they come less and less often. As soon as it moves,
    /// or something goes to the guest, as often as before, and never more often than that.
    @Test func aStillPictureRests() throws {
        final class Picture: @unchecked Sendable {
            private let l = NSLock()
            private var n: UInt8 = 0
            private var moving = false
            func move() { l.withLock { moving = true } }
            func next() -> UInt8 { l.withLock { if moving { n &+= 1 }; return n } }
        }
        let picture = Picture()
        let d = TestPaths.tempDir("ch7")
        let srv = try LineServer(path: d.appendingPathComponent("q.sock").path) { send, line in
            guard let line else { send(ChannelTests.greeting); return }
            if let f = (try? JSONValue.parse(Data(line.utf8)))?["arguments"]?["filename"]?.string {
                try? (Data("P6\n1 1\n255\n".utf8) + Data([picture.next(), 0, 0])).write(to: URL(fileURLWithPath: f))
            }
            send(#"{"return": {}}"#)
        }
        defer { srv.stop() }
        let ch = ToolsChannel(path: srv.path, timeout: 5)
        let p = FramePoller(channel: ch, device: nil, scheduler: PollScheduler(minPeriod: 0.02, maxPeriod: 5, budget: 0.5, rests: true)) { _, _ in }
        try p.start()
        defer {
            p.stop()
            ch.close()
        }
        func frames(_ seconds: TimeInterval, _ act: () -> Void = {}) -> Int {
            let n = p.stats.frames
            act()
            Thread.sleep(forTimeInterval: seconds)
            return p.stats.frames - n
        }
        let still = frames(2)                                   // 100 at the period of a picture that moves
        #expect((5...40).contains(still) && (p.stats.periodMs ?? 0) > 200, "\(still), \(p.stats)")
        let n = p.stats.frames, end = Date().addingTimeInterval(5)
        while p.stats.frames == n && Date() < end { Thread.sleep(forTimeInterval: 0.001) }     // now the next one is half a second away
        let touched = frames(0.4) { ch.send([.abs(axis: "x", value: 1)]) }
        #expect(touched >= 3, "\(touched)")
        let often = frames(0) { for i in 0..<100 { ch.send([.abs(axis: "x", value: i)]); Thread.sleep(forTimeInterval: 0.005) } }
        #expect((10...60).contains(often), "\(often): input is no reason to break the schedule")
        let moving = frames(2) { picture.move() }
        #expect(moving >= 20 && p.stats.periodMs == 20, "\(moving), \(p.stats)")
    }

    @Test func oneSlowDumpDoesNotHoldThePeriodLong() {
        var s = PollScheduler()
        for _ in 0..<10 { s.record(cost: 0.005) }
        s.record(cost: 0.300)                                  // one outlier
        #expect(s.period > 1.0)
        var n = 0
        while s.period > 0.11 && n < 50 { s.record(cost: 0.005); n += 1 }
        #expect(n <= 6, "\(n) dumps to come back to 10 Hz")
    }
}
