import AppKit
import Foundation
@testable import PSLSimCore
@testable import PSLSimUI
import Testing

// MARK: synthetic host events

func keyEvent(_ type: NSEvent.EventType, _ code: UInt16, flags: UInt = 0, isRepeat: Bool = false) -> NSEvent {
    NSEvent.keyEvent(with: type, location: .zero, modifierFlags: NSEvent.ModifierFlags(rawValue: flags), timestamp: 0,
                     windowNumber: 0, context: nil, characters: "", charactersIgnoringModifiers: "", isARepeat: isRepeat,
                     keyCode: code)!
}

func mouseEvent(_ type: CGEventType, button: CGMouseButton = .left, dx: Int64 = 0, dy: Int64 = 0) -> NSEvent {
    let cg = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: .zero, mouseButton: button)!
    cg.setIntegerValueField(.mouseEventDeltaX, value: dx)
    cg.setIntegerValueField(.mouseEventDeltaY, value: dy)
    return NSEvent(cgEvent: cg)!
}

func wheelEvent(lines: Int32) -> NSEvent {
    NSEvent(cgEvent: CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 1, wheel1: lines, wheel2: 0, wheel3: 0)!)!
}

/// Flattened events of an inputs.jsonl written by the stand-in.
func fakeInputs(_ out: URL) -> [JSONValue] {
    let text = (try? String(contentsOf: out.appendingPathComponent("inputs.jsonl"), encoding: .utf8)) ?? ""
    return text.split(separator: "\n").flatMap { line -> [JSONValue] in
        (try? JSONValue.parse(Data(line.utf8)))?["events"]?.array ?? []
    }
}

/// "key:w:down", "btn:left:up", "rel:x:5"
func describe(_ e: JSONValue) -> String {
    let d = e["data"]
    switch e["type"]?.string {
    case "key": return "key:\(d?["key"]?["data"]?.string ?? "?"):\(d?["down"]?.bool == true ? "down" : "up")"
    case "btn": return "btn:\(d?["button"]?.string ?? "?"):\(d?["down"]?.bool == true ? "down" : "up")"
    case "rel": return "rel:\(d?["axis"]?.string ?? "?"):\(d?["value"]?.int ?? 0)"
    default: return "?"
    }
}

func describe(_ e: InputEvent) -> String { describe(e.json) }

@MainActor
@Suite(.serialized) struct CaptureControllerTests {
    final class Sink {
        var batches: [[InputEvent]] = []
        var changes: [Bool] = []
        var flat: [String] { batches.flatMap { $0.map(describe) } }
    }

    func controller(_ s: Sink, clock: (() -> TimeInterval)? = nil) -> CaptureController {
        let enc = clock.map { InputEncoder(clock: $0) } ?? InputEncoder()
        return CaptureController(hardware: false, encoder: enc, sink: { if !$0.isEmpty { s.batches.append($0) } },
                                 onChange: { s.changes.append($0) })
    }

    @Test func keysFlagsAndTheReleaseChord() {
        let s = Sink()
        let c = controller(s)
        #expect(c.handle(keyEvent(.keyDown, 0x0D)) != nil)          // not captured: the event passes through
        c.begin(window: nil, flags: 0)
        #expect(c.active && s.changes == [true])
        #expect(c.handle(keyEvent(.keyDown, 0x0D)) == nil)          // swallowed
        #expect(c.handle(keyEvent(.keyDown, 0x0D, isRepeat: true)) == nil)
        #expect(c.handle(keyEvent(.flagsChanged, 0x3B, flags: 0x0001 | KeyMap.controlFlag)) == nil)
        #expect(c.handle(keyEvent(.flagsChanged, 0x3A, flags: 0x0021 | KeyMap.controlFlag | KeyMap.optionFlag)) == nil)
        #expect(s.flat == ["key:w:down", "key:ctrl:down", "key:alt:down"])
        // ⌃⌥G: nothing for G itself; releaseAll for exactly w, ctrl, alt; the capture ends
        #expect(c.handle(keyEvent(.keyDown, 0x05, flags: 0x0021 | KeyMap.controlFlag | KeyMap.optionFlag)) == nil)
        #expect(s.batches.last?.map(describe) == ["key:w:up", "key:ctrl:up", "key:alt:up"])
        #expect(!c.active && c.lastRelease == .chord && s.changes == [true, false])
        // after the release the events go to the app again, and the guest gets nothing more
        let n = s.batches.count
        #expect(c.handle(keyEvent(.keyUp, 0x05)) != nil)
        #expect(s.batches.count == n)
        c.release(.focusLost)                                       // a second release path: a no-op
        #expect(s.changes == [true, false] && c.lastRelease == .chord)
    }

    /// The first touch of a folder under 文稿 waits for macOS's privacy prompt; only those folders go off the main thread.
    @Test func consentFoldersAreDetected() {
        let home = FileManager.default.homeDirectoryForCurrentUser
        #expect(SessionModel.mayNeedConsent(home.appendingPathComponent("Documents/x/work/simulator/out/interactive")))
        #expect(SessionModel.mayNeedConsent(home.appendingPathComponent("Desktop")))
        #expect(!SessionModel.mayNeedConsent(home.appendingPathComponent("DocumentsOld/x")))
        #expect(!SessionModel.mayNeedConsent(FileManager.default.temporaryDirectory.appendingPathComponent("pslsim-app-fake")))
    }

    /// A capture decouples the mouse system-wide; it must not start while the app is in the background, where no
    /// resign-active or resign-key notification would end it (found by a computer-use click on 捕获键鼠, 12-17).
    @Test func captureNeedsTheAppInFrontAndItsWindowKey() {
        #expect(CaptureController.mayBegin(appActive: true, windowKey: true))
        #expect(CaptureController.mayBegin(appActive: true, windowKey: nil))
        #expect(!CaptureController.mayBegin(appActive: false, windowKey: true))
        #expect(!CaptureController.mayBegin(appActive: false, windowKey: nil))
        #expect(!CaptureController.mayBegin(appActive: true, windowKey: false))
    }

    @Test func everyReleasePathRunsReleaseAll() {
        for reason in [CaptureController.Reason.appInactive, .focusLost, .windowClosed, .sessionLeftReady, .stopped, .button] {
            let s = Sink()
            let c = controller(s)
            c.begin(window: nil, flags: 0)
            _ = c.handle(keyEvent(.keyDown, 0x01))                  // s
            _ = c.handle(mouseEvent(.rightMouseDown, button: .right))
            c.release(reason)
            #expect(s.batches.last?.map(describe) == ["btn:right:up", "key:s:up"], "\(reason)")
            #expect(!c.active && c.lastRelease == reason)
        }
    }

    @Test func mouseButtonsWheelAndMotion() async throws {
        let s = Sink()
        let c = controller(s)
        c.begin(window: nil, flags: 0)
        _ = c.handle(mouseEvent(.leftMouseUp))                      // the capturing click's up: dropped
        #expect(s.batches.isEmpty)
        _ = c.handle(mouseEvent(.leftMouseDown))
        _ = c.handle(mouseEvent(.otherMouseDown, button: .center))
        _ = c.handle(mouseEvent(.otherMouseUp, button: .center))
        _ = c.handle(wheelEvent(lines: 1))
        #expect(s.flat == ["btn:left:down", "btn:middle:down", "btn:middle:up", "btn:wheel-up:down", "btn:wheel-up:up"])
        s.batches = []
        for _ in 0..<3 { _ = c.handle(mouseEvent(.mouseMoved, dx: 5, dy: -2)) }
        _ = c.handle(mouseEvent(.leftMouseDragged, dx: 5, dy: 0))
        try await Task.sleep(nanoseconds: 60_000_000)               // the 8 ms flush runs on the main queue
        let rel = s.batches.flatMap { $0 }
        let sx = rel.reduce(0) { if case let .rel("x", v) = $1 { return $0 + v }; return $0 }
        let sy = rel.reduce(0) { if case let .rel("y", v) = $1 { return $0 + v }; return $0 }
        #expect(sx == 20 && sy == -6, "\(rel)")
        #expect(s.batches.count <= 2, "4 motions in < 8 ms: \(s.batches.count) batches")
        c.release(.button)
        #expect(s.batches.last?.map(describe) == ["btn:left:up"])
    }
}

/// The stand-in end to end: what the capture sends arrives in inputs.jsonl in order; the poller's frames follow
/// the view.
@MainActor
@Suite(.serialized) struct EmbeddedFakeTests {
    func startFake(_ tag: String, mode: SimMode = .full) throws -> (LauncherProcess, SessionHandle, SessionDoc, URL) {
        let out = TestPaths.tempDir(tag)
        var o = LaunchOptions()
        o.mode = mode
        o.size = "320x180"
        if mode == .fast { o.size = "320x320" }
        let p = LauncherProcess(spec: LauncherProcess.fakeSpec(launcher: TestPaths.launcher, out: out, options: o, python: TestPaths.python))
        try p.start()
        let h = SessionHandle(dir: out, lockFile: nil)
        guard let d = h.wait(timeout: 20, until: { $0.phase == .ready }) else {
            _ = p.stop(ctlPath: nil, qemuPid: nil, timeouts: StopTimeouts(ctl: 1, stdin: 3, term: 2, kill: 2))
            throw SocketError.timeout("替身就绪")
        }
        return (p, h, d, out)
    }

    func finish(_ p: LauncherProcess, _ out: URL) {
        p.closeStdin()
        _ = p.waitExit(timeout: 10)
        try? FileManager.default.removeItem(at: out)
    }

    @Test(.enabled(if: TestPaths.hasPython)) func captureToInputsJsonl() async throws {
        let (p, h, d, out) = try startFake("cap")
        defer { finish(p, out) }
        let ch = ToolsChannel(path: d.qmp_tools!, keepWire: true)
        defer { ch.close() }
        let c = CaptureController(hardware: false, sink: { ch.send($0) })
        c.begin(window: nil, flags: 0)
        _ = c.handle(keyEvent(.keyDown, 0x7A))                              // F1
        _ = c.handle(keyEvent(.keyUp, 0x7A))
        for _ in 0..<3 { _ = c.handle(mouseEvent(.mouseMoved, dx: 50, dy: 0)) }
        try await Task.sleep(nanoseconds: 50_000_000)
        _ = c.handle(mouseEvent(.leftMouseDown))
        _ = c.handle(keyEvent(.keyDown, 0x0D))                              // W
        _ = c.handle(keyEvent(.keyDown, 0x0D, isRepeat: true))
        _ = c.handle(keyEvent(.flagsChanged, 0x38, flags: 0x0002 | KeyMap.shiftFlag))
        let chord = 0x0002 | 0x0001 | 0x0020 | KeyMap.shiftFlag | KeyMap.controlFlag | KeyMap.optionFlag
        _ = c.handle(keyEvent(.flagsChanged, 0x3B, flags: 0x0003 | KeyMap.shiftFlag | KeyMap.controlFlag))
        _ = c.handle(keyEvent(.flagsChanged, 0x3A, flags: chord))
        _ = c.handle(keyEvent(.keyDown, 0x05, flags: chord))                // ⌃⌥G
        #expect(!c.active)
        ch.drain()
        let evs = fakeInputs(out).map(describe)
        let rel = evs.filter { $0.hasPrefix("rel:") }
        #expect(rel.reduce(0) { $0 + (Int($1.split(separator: ":")[2]) ?? 0) } == 150, "\(rel)")
        #expect(evs.filter { !$0.hasPrefix("rel:") } == [
            "key:f1:down", "key:f1:up", "btn:left:down", "key:w:down", "key:shift:down", "key:ctrl:down", "key:alt:down",
            // releaseAll: buttons, then keys in the order they went down
            "btn:left:up", "key:w:up", "key:shift:up", "key:ctrl:up", "key:alt:up",
        ])
        // the stand-in's bridge saw F1 (mode app); nothing but input-send-event went over the channel
        #expect(h.waitLive(timeout: 3) { $0.input.mode == "app" } != nil)
        #expect(ch.wire.allSatisfy { $0.contains("\"input-send-event\"") || $0.contains("\"qmp_capabilities\"") })
        #expect(ch.errors == 0)
    }

    final class Latest: @unchecked Sendable {
        private let lock = NSLock()
        private var img: PPMImage?
        private var n = 0
        func set(_ i: PPMImage) { lock.withLock { img = i; n += 1 } }
        var value: (PPMImage?, Int) { lock.withLock { (img, n) } }
        func wait(_ timeout: TimeInterval, _ cond: (PPMImage) -> Bool) -> PPMImage? {
            let end = Date().addingTimeInterval(timeout)
            while Date() < end {
                if let i = value.0, cond(i) { return i }
                Thread.sleep(forTimeInterval: 0.02)
            }
            return nil
        }
    }

    /// simfake VIEW_RGB / FAST_RGB: the background colour at the bottom-right corner.
    static let viewRGB: [PreviewView: (UInt8, UInt8, UInt8)] = [.ap: (24, 44, 96), .left: (112, 32, 32), .right: (32, 104, 44), .sbs: (72, 72, 72)]

    @Test(.enabled(if: TestPaths.hasPython)) func framesFollowTheView() throws {
        let (p, _, d, out) = try startFake("frames")
        defer { finish(p, out) }
        let ch = ToolsChannel(path: d.qmp_tools!, keepWire: true)
        defer { ch.close() }
        let latest = Latest()
        let poller = FramePoller(channel: ch, device: SessionHandle.screendumpDevice(d)) { img, _ in latest.set(img) }
        try poller.start()
        let dir = try #require(poller.dir)
        let mode = (try FileManager.default.attributesOfItem(atPath: dir.path)[.posixPermissions] as? Int) ?? 0
        #expect(mode == 0o700)
        let ctl = try #require(SessionHandle.control(d))
        for v in [PreviewView.left, .right, .ap, .sbs] {
            let r = try ctl.view(v)
            #expect(r.ok)
            let want = Self.viewRGB[v]!
            let img = latest.wait(3) { $0.pixel($0.width - 1, $0.height - 1) == want }
            #expect(img != nil, "画面没有跟上 \(v.rawValue)")
            #expect(img?.width == 320 && img?.height == 180)
        }
        // both files were used, the period is the 100 ms floor (a dump of the stand-in costs ~1 ms)
        Thread.sleep(forTimeInterval: 0.3)
        #expect(FileManager.default.fileExists(atPath: dir.appendingPathComponent("frame-0.ppm").path))
        #expect(FileManager.default.fileExists(atPath: dir.appendingPathComponent("frame-1.ppm").path))
        let st = poller.stats
        #expect(st.frames >= 5 && st.errors == 0 && abs((st.periodMs ?? 0) - 100) < 1 && (st.duty ?? 1) < 0.1)
        #expect(ch.wire.filter { $0.contains("\"screendump\"") }.allSatisfy { $0.contains("\"device\": \"vivian\"") })
        poller.stop()
        let end = Date().addingTimeInterval(3)
        while FileManager.default.fileExists(atPath: dir.path) && Date() < end { Thread.sleep(forTimeInterval: 0.05) }
        #expect(!FileManager.default.fileExists(atPath: dir.path), "停下后截图目录应已删除")
    }

    @Test(.enabled(if: TestPaths.hasPython)) func fastModeDumpsConsoleZero() throws {
        let (p, _, d, out) = try startFake("fast", mode: .fast)
        defer { finish(p, out) }
        let ch = ToolsChannel(path: d.qmp_tools!, keepWire: true)
        defer { ch.close() }
        let latest = Latest()
        #expect(SessionHandle.screendumpDevice(d) == nil)
        let poller = FramePoller(channel: ch, device: nil) { img, _ in latest.set(img) }
        try poller.start()
        defer { poller.stop() }
        let img = latest.wait(3) { _ in true }
        let px = img.map { $0.pixel(319, 319) }
        #expect(px?.0 == 40 && px?.1 == 60 && px?.2 == 84 && img?.width == 320)
        #expect(!ch.wire.contains { $0.contains("\"device\"") })
    }

    /// The app model: display none, the 画面 tab visible → frames; leaving ready releases the capture.
    @Test(.enabled(if: TestPaths.hasPython)) func appModelEmbedded() async throws {
        let suite = "pslsim-tests-emb-\(getpid())"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let fakeDir = TestPaths.tempDir("app-emb")
        defer { try? FileManager.default.removeItem(at: fakeDir) }
        let m = SessionModel(repo: RepoLocation(root: TestPaths.tree, work: TestPaths.tree, source: "test"), defaults: defaults, fakeDir: fakeDir)
        m.useFake = true
        m.options.mode = .full
        m.options.size = "320x180"
        m.options.display = .none
        m.start()
        #expect(m.tab == .screen)
        func until(_ s: Double, _ cond: () -> Bool) async throws -> Bool {
            let end = Date().addingTimeInterval(s)
            while !cond() && Date() < end { try await Task.sleep(nanoseconds: 50_000_000) }
            return cond()
        }
        #expect(try await until(20) { m.ready })
        #expect(m.embedded && m.embeddedUnavailable == nil)
        #expect(m.frameImage == nil)                      // the tab is not on screen yet: no polling
        m.screenVisible = true
        #expect(try await until(5) { m.frameImage != nil && (m.frameStats?.frames ?? 0) >= 2 })
        #expect(m.frameImage?.width == 320)
        #expect(m.canCapture)
        m.screenVisible = false
        let n = m.frameStats?.frames ?? 0
        try await Task.sleep(nanoseconds: 400_000_000)
        #expect((m.frameStats?.frames ?? 0) <= n + 1)     // stopped (one dump may have been in flight)
        m.stop()
        #expect(try await until(20) { !m.running })
        #expect(m.frameImage == nil && !m.captured)
    }
}

@Suite struct ProfileReportTests {
    @Test func fixtureDecodes() throws {
        let r = try ProfileReport.decode(TestPaths.fixture("profile-report.json"))
        #expect(r.rates?.composed_fps == 8.348 && r.rates?.eye_pairs_per_s == 8.352 && r.rates?.app_fps == 69.065)
        #expect(r.config?.link == "bypass" && r.window_s != nil)
        let h = try #require(r.hostLatency)
        #expect(h.median_ms == 154.365 && h.p95_ms == 251.54 && h.n == 10)
        #expect(r.topSegments(5).map(\.key) == ["monado_compose", "monado_mark_to_done", "monado_gpu", "ap_output", "model_tap_copy"])
        #expect(r.segments?["ap_output"]?.reliable == false)
        #expect(!r.topSegments(50).contains { $0.key == "model_total" })
    }

    @Test func invalidLatencyAndMarkAnchor() throws {
        let j = """
        {"latency": {"host": {"n": 3, "median_ms": 20, "p95_ms": 30}, "valid": false},
         "segments": {"ap_output": {"n": 5, "median_ms": 9, "anchor": "frame_mark"}, "mark_to_model": {"n": 5, "median_ms": 9},
                      "model_total": {"n": 5, "median_ms": 99}, "app_submit": {"n": 0, "median_ms": 50}}}
        """
        let r = try ProfileReport.decode(Data(j.utf8))
        #expect(r.hostLatency == nil)
        #expect(r.topSegments().map(\.key) == ["ap_output"])
        #expect(try ProfileReport.decode(Data("{}".utf8)).topSegments().isEmpty)
    }

    @Test(.enabled(if: TestPaths.hasPython)) func labelsExistInSegtiming() throws {
        let (code, out) = try runPython("import sys; sys.path.insert(0, sys.argv[1]); import segtiming\nfor k, _, _ in segtiming.LABELS: print(k)")
        #expect(code == 0)
        let keys = Set(out.split(separator: "\n").map(String.init))
        for (k, _) in ProfileReport.labels { #expect(keys.contains(k), "segtiming.LABELS 没有 \(k)") }
        #expect(keys.count == ProfileReport.labels.count)
    }

    @Test func findingTheRunDirectory() throws {
        // launch.py cmd_profile's start line
        let line = "[12:00:00] 分段计时：链路 bypass，hvf，4 vCPU，4096 MB；结果目录 /w/simulator/out/interactive/profile/20261215-120000-bypass"
        #expect(ProfileRuns.dir(fromLogLine: line)?.path == "/w/simulator/out/interactive/profile/20261215-120000-bypass")
        #expect(ProfileRuns.dir(fromLogLine: "[12:00:00] 预热 20 秒") == nil)
        let root = TestPaths.tempDir("prof")
        defer { try? FileManager.default.removeItem(at: root) }
        let fm = FileManager.default
        for n in ["20261215-100000-bypass", "20261215-110000-dpu-x", "20261215-120000-bypass-tag", "20261215-130000-bypass"] {
            try fm.createDirectory(at: root.appendingPathComponent(n), withIntermediateDirectories: true)
        }
        for n in ["20261215-100000-bypass", "20261215-110000-dpu-x", "20261215-120000-bypass-tag"] {   // 13:00 has no report
            try Data("{}".utf8).write(to: root.appendingPathComponent(n).appendingPathComponent("report.json"))
        }
        #expect(ProfileRuns.newest(in: root)?.lastPathComponent == "20261215-120000-bypass-tag")
        #expect(ProfileRuns.newest(in: root, link: "dpu")?.lastPathComponent == "20261215-110000-dpu-x")
        #expect(ProfileRuns.newest(in: root, link: "mr") == nil)
        #expect(ProfileRuns.newest(in: root, link: "bypass", since: Date().addingTimeInterval(3600)) == nil)
    }

    @Test func jobArgv() {
        let repo = RepoLocation(root: URL(fileURLWithPath: "/r"), work: URL(fileURLWithPath: "/w"), source: "t")
        let s = ProfileJob.spec(repo: repo, link: .dpu, base: ["PATH": "/usr/bin"])
        #expect(s.executable == "/usr/bin/python3")
        #expect(s.arguments == ["/r/tools/workspace.py", "psl", "simulator", "profile", "--link", "dpu"])
        #expect(s.environment["PATH"]?.hasPrefix("/opt/homebrew/bin:") == true && s.cwd == "/r")
    }
}
