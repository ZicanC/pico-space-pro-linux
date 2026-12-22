import Foundation

/// `pslsim selftest --fake`: drives `launch.py start --gui --fake` end to end through the same clients the app
/// uses (LauncherProcess, ControlClient, QMPClient, PPM, the session files, and the embedded picture's
/// FramePoller + InputEncoder + ToolsChannel through EmbedDrive). No QEMU.
public final class Selftest: @unchecked Sendable {
    public struct Check: Sendable, Codable {
        public var name: String
        public var ok: Bool
        public var detail: String
    }

    public struct Report: Sendable, Codable {
        public var ok: Bool
        public var checks: [Check]
        public var seconds: Double
        public var out: String
    }

    let launcher: URL
    let python: String
    let log: @Sendable (String) -> Void
    private(set) var checks: [Check] = []

    public init(launcher: URL, python: String = LauncherProcess.defaultPython, log: @escaping @Sendable (String) -> Void = { _ in }) {
        self.launcher = launcher
        self.python = python
        self.log = log
    }

    @discardableResult
    func check(_ name: String, _ ok: Bool, _ detail: String = "") -> Bool {
        checks.append(Check(name: name, ok: ok, detail: detail))
        log("\(ok ? "通过" : "失败")  \(name)\(detail.isEmpty ? "" : "：" + detail)")
        return ok
    }

    public func run(keepOut: Bool = false) -> Report {
        let t0 = Date()
        let out = FileManager.default.temporaryDirectory.appendingPathComponent("pslsim-selftest-\(getpid())-\(Int(t0.timeIntervalSince1970 * 1000) % 1_000_000)")
        try? FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
        var full = LaunchOptions()
        full.mode = .full
        full.size = "640x360"
        runOne(full, out: out.appendingPathComponent("full"))
        var fast = LaunchOptions()
        fast.size = "640x360"
        runOne(fast, out: out.appendingPathComponent("fast"))
        var debug = LaunchOptions()
        debug.setMode(.debug)
        debug.size = "640x640"
        runOne(debug, out: out.appendingPathComponent("debug"))
        if !keepOut && checks.allSatisfy(\.ok) { try? FileManager.default.removeItem(at: out) }
        return Report(ok: checks.allSatisfy(\.ok) && !checks.isEmpty, checks: checks,
                      seconds: (Date().timeIntervalSince(t0) * 10).rounded() / 10, out: out.path)
    }

    private func runOne(_ opt: LaunchOptions, out: URL) {
        let m = opt.mode.rawValue
        try? FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
        let spec = LauncherProcess.fakeSpec(launcher: launcher, out: out, options: opt, python: python)
        let proc = LauncherProcess(spec: spec)
        let handle = SessionHandle(dir: out, lockFile: nil)
        do { try proc.start() } catch {
            check("[\(m)] 启动替身", false, "\(error)")
            return
        }
        defer {
            if proc.exitCode == nil { _ = proc.stop(ctlPath: nil, qemuPid: nil, timeouts: StopTimeouts(ctl: 1, stdin: 3, term: 2, kill: 2)) }
        }
        let spawned = proc.startedAt ?? Date()
        guard let ready = handle.wait(timeout: 20, until: { $0.phase == .ready || !$0.phase.running }) else {
            check("[\(m)] 就绪", false, "20 秒内没有就绪；输出：\(proc.outputTail.suffix(5).joined(separator: " | "))")
            return
        }
        guard check("[\(m)] 就绪", ready.phase == .ready && SessionHandle.matches(ready, pid: proc.pid, spawnedAt: spawned),
                    "phase \(ready.phase.rawValue)，pid \(ready.pid)/\(proc.pid)") else { return }
        guard let ctl = SessionHandle.control(ready) else { check("[\(m)] ctl", false, "session.json 没有 ctl"); return }
        do {
            let r = try ctl.ping()
            check("[\(m)] ctl ping", r.ok && r.pid == proc.pid, r.raw)
        } catch { check("[\(m)] ctl ping", false, "\(error)") }

        let qmp: QMPClient
        do { qmp = try SessionHandle.qmp(ready) } catch {
            check("[\(m)] 连上 qmp-tools.sock", false, "\(error)")
            return
        }
        defer { qmp.close() }
        let size = ready.size ?? opt.size
        let dims = size.split(separator: "x").compactMap { Int($0) }
        let shot = out.appendingPathComponent("shot.ppm").path
        func frame() throws -> PPMImage {
            try qmp.screendump(to: shot, device: SessionHandle.screendumpDevice(ready))
            return try PPMImage(contentsOf: URL(fileURLWithPath: shot))
        }

        if opt.mode == .full {
            var last: PPMImage? = try? frame()
            check("[\(m)] QMP 跳过异步事件", qmp.skippedEvents >= 1, "跳过 \(qmp.skippedEvents) 个")
            for v in [PreviewView.ap, .left, .right, .sbs] {
                do {
                    let r = try ctl.view(v)
                    let followed = handle.waitLive(timeout: 3) { $0.model?.view == v.rawValue } != nil
                    let img = try frame()
                    let differs = last.map { $0.rgb != img.rgb } ?? true
                    last = img
                    check("[\(m)] 预览 \(v.rawValue)", r.ok && r.reply == "ok view=\(v.rawValue)" && followed && differs,
                          "回复 \(r.reply ?? r.error ?? "?")，live.json 跟上 \(followed)，画面变了 \(differs)")
                } catch { check("[\(m)] 预览 \(v.rawValue)", false, "\(error)") }
            }
            do {
                let r = try ctl.send(rawLine: "{\"op\": \"view\", \"view\": \"top\"}")
                check("[\(m)] 不认识的视图被拒绝", !r.ok && r.code == "bad_request", r.raw)
            } catch { check("[\(m)] 不认识的视图被拒绝", false, "\(error)") }
        } else {
            do {
                let r = try ctl.view(.ap)
                check("[\(m)] 不能切预览", !r.ok && r.code == "not_full", r.raw)
            } catch { check("[\(m)] 不能切预览", false, "\(error)") }
            do {
                try qmp.screendump(to: shot, device: "vivian")
                check("[\(m)] 没有 vivian 控制台", false, "screendump 居然成功了")
            } catch {
                check("[\(m)] 没有 vivian 控制台", "\(error)".contains("DeviceNotFound"), "\(error)")
            }
        }

        // F1 flips view/app; rel turns the head; R goes back to the start (debugging mode: no input bridge)
        if opt.mode != .debug { do {
            let before = handle.live()?.input.mode
            try qmp.tap("f1")
            let flipped = handle.waitLive(timeout: 3) { $0.input.mode != nil && $0.input.mode != before }
            check("[\(m)] F1 切换 视角/应用", flipped != nil, "\(before ?? "?") → \(flipped?.input.mode ?? "没变")")
            try qmp.tap("f1")
            _ = handle.waitLive(timeout: 3) { $0.input.mode == before }
            let yaw0 = handle.live()?.input.yaw ?? 0
            try qmp.rel(dx: 150)
            let turned = handle.waitLive(timeout: 3) { abs(($0.input.yaw ?? yaw0) - yaw0) > 10 }
            check("[\(m)] 鼠标 150 计数转头超过 10°", turned != nil,
                  String(format: "%.1f° → %.1f°", yaw0, turned?.input.yaw ?? yaw0))
            try qmp.tap("r")
            let back = handle.waitLive(timeout: 3) { abs($0.input.yaw ?? 99) < 0.01 }
            check("[\(m)] R 回到起点", back != nil, "")
        } catch { check("[\(m)] 输入", false, "\(error)") } }

        // 20 frames at the requested size, not flat
        do {
            var okCount = 0
            var detail = ""
            for _ in 0..<20 {
                let img = try frame()
                if dims.count == 2 && img.width == dims[0] && img.height == dims[1] && img.lumaVariance() > 0 { okCount += 1 }
                else { detail = "\(img.width)x\(img.height) 方差 \(img.lumaVariance())" }
            }
            check("[\(m)] 20 张截图都是 \(size) 且不是纯色", okCount == 20, detail.isEmpty ? "20/20" : "\(okCount)/20，\(detail)")
        } catch { check("[\(m)] 截图", false, "\(error)") }

        let live = handle.live()
        if let live, opt.mode == .debug {
            check("[\(m)] 有提交帧率，没有合成帧率", (live.desktop.submit_fps ?? 0) > 0 && live.composed_fps == nil,
                  "\(live.desktop.submit_fps ?? -1) / \(live.composed_fps.map { String($0) } ?? "没有")")
        } else if let live {
            let ok = (live.desktop.submit_fps ?? 0) > (live.composed_fps ?? 0) && (live.composed_fps ?? 0) > 0
            check("[\(m)] 提交帧率 > 合成帧率 > 0", ok, "\(live.desktop.submit_fps ?? -1) / \(live.composed_fps ?? -1)")
        } else { check("[\(m)] live.json", false, "读不到") }

        let qom = qmp.sent.filter { $0.contains("\"qom-") }
        let forbidden = (try? String(contentsOf: out.appendingPathComponent("forbidden.jsonl"), encoding: .utf8)) ?? "?"
        check("[\(m)] 没有发过 qom-*", qom.isEmpty && forbidden.isEmpty, "发出 \(qmp.sent.count) 条；forbidden.jsonl \(forbidden.isEmpty ? "空" : forbidden)")
        if opt.mode != .debug {
        let inputs = ((try? String(contentsOf: out.appendingPathComponent("inputs.jsonl"), encoding: .utf8)) ?? "")
            .split(separator: "\n").count
        check("[\(m)] 替身收到输入", inputs >= 7, "inputs.jsonl \(inputs) 行")
        }
        qmp.close()

        // the embedded picture's core path (poller + encoder over one tools connection), as the 画面 tab uses it
        let emb = EmbedDrive(doc: ready, handle: handle, tag: "\(m) 内嵌", log: log).run(liveTimeout: 3)
        checks += emb.checks

        // ctl stop: phase stopped, exit 0, the socket gone
        do {
            let r = try ctl.stop()
            check("[\(m)] ctl stop 被接受", r.ok, r.raw)
        } catch { check("[\(m)] ctl stop 被接受", false, "\(error)") }
        let exited = proc.waitExit(timeout: 10)
        let fin = handle.session()
        check("[\(m)] 停止：退出码 0、phase stopped、ctl.sock 已删除",
              exited && proc.exitCode == 0 && fin?.phase == .stopped && fin?.exit_code == 0
                && !FileManager.default.fileExists(atPath: ready.ctl ?? "/nonexistent-ctl"),
              "退出码 \(proc.exitCode.map(String.init) ?? "未退出")，phase \(fin?.phase.rawValue ?? "?")")
    }
}
