import Foundation

/// `pslsim selftest --real`: the app's core path against real QEMU (M5.12 step 8). Every scenario spawns the real
/// launcher through LauncherProcess (as the app does), reads session.json / live.json, talks to ctl.sock and
/// qmp-tools.sock, and stops through the app's stop escalation.
///
/// Scenarios:
/// - basic: ready; ctl ping; a second launcher exits 4 (lock); (full) view ap/left/right/sbs reply and the
///   device=vivian frame changes, (fast) view is refused; F1 flips the input mode; a 150-count move turns the head
///   more than 10°; R returns; 20 screendumps at the size, not flat; every number the 性能 tab shows is present;
///   (full) pairs_fps > 0 and not stale; no errors; the embedded picture's core path (EmbedDrive); stop by ctl:
///   exit 0, phase stopped, a recording dir, the lock free, QEMU gone. Debugging mode: no F1, no head, no recording;
///   the dock and the control centre by pointer and keys instead (DebugDrive).
/// - stop-preparing: ctl stop while the phase is preparing: stopped, exit 0, QEMU never started.
/// - stop-booting: ctl stop while booting: stopped within 70 s, exit 0, QEMU gone.
/// - stdin-eof: once ready, only close the launcher's stdin (as when the app crashes): stopped, exit 0, QEMU gone.
/// - qemu-crash: once ready, SIGKILL to QEMU only: errors[] has qemu-exit, phase failed, exit 6, the lock free.
/// - no-tap (full Bypass): a panel error with the PanelWatch reason appears soon after ready.
public final class RealSelftest: @unchecked Sendable {
    public enum Scenario: String, CaseIterable, Sendable {
        case basic, stopPreparing = "stop-preparing", stopBooting = "stop-booting", stdinEOF = "stdin-eof"
        case qemuCrash = "qemu-crash", noTap = "no-tap"
    }

    public struct Config: Sendable {
        public var options: LaunchOptions
        public var spec: @Sendable (LaunchOptions) -> LauncherProcess.Spec
        public var busySpec: LauncherProcess.Spec
        public var handle: SessionHandle
        public var lockFile: URL
        public var embed: Bool
        public var saveDir: URL?

        public init(options: LaunchOptions, spec: @escaping @Sendable (LaunchOptions) -> LauncherProcess.Spec,
                    busySpec: LauncherProcess.Spec, handle: SessionHandle, lockFile: URL, embed: Bool = true,
                    saveDir: URL? = nil) {
            self.options = options; self.spec = spec; self.busySpec = busySpec; self.handle = handle
            self.lockFile = lockFile; self.embed = embed; self.saveDir = saveDir
        }
    }

    public struct PhaseMark: Codable, Sendable { public var phase: String; public var t: Double }
    public struct ScenarioResult: Codable, Sendable {
        public var scenario: String
        public var ok: Bool
        public var seconds: Double
        public var phases: [PhaseMark]
        public var ready_s: Double?
        public var exit_code: Int32?
        public var stop_s: Double?
        public var metrics: [LiveMetric]?
        public var embed: EmbedDrive.Result?
        public var notes: [String: String]
    }

    public struct Report: Codable, Sendable {
        public var ok: Bool
        public var mode: String
        public var link: String?
        public var display: String
        public var size: String
        public var checks: [Selftest.Check]
        public var scenarios: [ScenarioResult]
        public var seconds: Double
    }

    let cfg: Config
    let log: @Sendable (String) -> Void
    private var checks: [Selftest.Check] = []
    private var tag = ""

    public init(config: Config, log: @escaping @Sendable (String) -> Void = { _ in }) {
        self.cfg = config
        self.log = log
    }

    @discardableResult
    private func check(_ name: String, _ ok: Bool, _ detail: String = "") -> Bool {
        let n = "[\(tag)] \(name)"
        checks.append(Selftest.Check(name: n, ok: ok, detail: detail))
        log("\(ok ? "通过" : "失败")  \(n)\(detail.isEmpty ? "" : "：" + detail)")
        return ok
    }

    /// The launcher's output, kept in a file per scenario when saveDir is set.
    final class LineLog: @unchecked Sendable {
        private let lock = NSLock()
        private let fh: FileHandle?
        init(_ url: URL?) {
            if let url {
                FileManager.default.createFile(atPath: url.path, contents: nil)
                fh = try? FileHandle(forWritingTo: url)
            } else { fh = nil }
        }
        func add(_ stream: OutStream, _ line: String) {
            lock.withLock { try? fh?.write(contentsOf: Data(((stream == .stderr ? "! " : "| ") + line + "\n").utf8)) }
        }
        func close() { lock.withLock { try? fh?.close() } }
    }

    public func run(_ scenarios: [Scenario]) -> Report {
        let t0 = Date()
        var results: [ScenarioResult] = []
        if let d = cfg.saveDir { try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true) }
        for s in scenarios {
            tag = "\(cfg.options.mode.rawValue)\(cfg.options.linkApplies ? " " + cfg.options.link.rawValue : "") \(cfg.options.display.rawValue) \(s.rawValue)"
            let before = checks.count
            let st = Date()
            var r = runScenario(s)
            r.ok = checks[before...].allSatisfy(\.ok) && checks.count > before
            r.seconds = (Date().timeIntervalSince(st) * 10).rounded() / 10
            results.append(r)
            // the next scenario needs the lock: wait for this run's launcher to let go
            let end = Date().addingTimeInterval(20)
            while !SessionFiles.lockFree(cfg.lockFile) && Date() < end { Thread.sleep(forTimeInterval: 0.2) }
        }
        let o = cfg.options
        return Report(ok: !checks.isEmpty && checks.allSatisfy(\.ok), mode: o.mode.rawValue, link: o.linkApplies ? o.link.rawValue : nil,
                      display: o.display.rawValue, size: o.size, checks: checks, scenarios: results,
                      seconds: (Date().timeIntervalSince(t0) * 10).rounded() / 10)
    }

    // MARK: helpers

    private struct Run {
        let proc: LauncherProcess
        let lines: LineLog
        let spawned: Date
        var phases: [PhaseMark] = []
    }

    private func spawn(_ o: LaunchOptions, _ name: String) -> Run? {
        let lines = LineLog(cfg.saveDir?.appendingPathComponent("\(o.mode.rawValue)-\(o.linkApplies ? o.link.rawValue + "-" : "")\(o.display.rawValue)-\(name).log"))
        let proc = LauncherProcess(spec: cfg.spec(o), onLine: { s, l in lines.add(s, l) })
        do { try proc.start() } catch {
            check("启动启动器", false, "\(error)")
            return nil
        }
        return Run(proc: proc, lines: lines, spawned: proc.startedAt ?? Date())
    }

    /// Polls this launcher's session.json (others are ignored) until `until` holds, the launcher exits or the
    /// timeout passes; records the phases seen.
    private func waitMine(_ run: inout Run, timeout: TimeInterval, poll: TimeInterval = 0.05,
                          until: (SessionDoc) -> Bool) -> SessionDoc? {
        let end = Date().addingTimeInterval(timeout)
        while Date() < end {
            if let d = cfg.handle.session(), SessionHandle.matches(d, pid: run.proc.pid, spawnedAt: run.spawned) {
                if run.phases.last?.phase != d.phase.rawValue {
                    run.phases.append(PhaseMark(phase: d.phase.rawValue, t: (Date().timeIntervalSince(run.spawned) * 10).rounded() / 10))
                }
                if until(d) { return d }
                if !d.phase.running { return d }
            }
            if run.proc.exitCode != nil {
                // the final session.json is written before the exit
                if let d = cfg.handle.session(), SessionHandle.matches(d, pid: run.proc.pid, spawnedAt: run.spawned) { return d }
                return nil
            }
            Thread.sleep(forTimeInterval: poll)
        }
        return nil
    }

    private func tail(_ run: Run) -> String { run.proc.outputTail.suffix(6).joined(separator: " | ") }

    /// After the launcher exited: QEMU gone (pid not alive, or no longer QEMU) within a few seconds.
    private func qemuGone(_ qpid: Int32?) -> Bool {
        guard let q = qpid, q > 0 else { return true }
        let end = Date().addingTimeInterval(5)
        while Date() < end {
            if !SessionFiles.pidAlive(q) || !LauncherProcess.isQemu(pid: q) { return true }
            Thread.sleep(forTimeInterval: 0.1)
        }
        return false
    }

    private func lockFreed() -> Bool {
        let end = Date().addingTimeInterval(5)
        while Date() < end {
            if SessionFiles.lockFree(cfg.lockFile) { return true }
            Thread.sleep(forTimeInterval: 0.1)
        }
        return false
    }

    private func readyTimeout(_ o: LaunchOptions) -> TimeInterval { TimeInterval(o.readyTimeout) + 180 }

    /// Ends a launcher left running by a failed check (the app's escalation, short waits).
    private func cleanup(_ run: Run) {
        if run.proc.exitCode == nil {
            let d = cfg.handle.session()
            let mine = d.map { SessionHandle.matches($0, pid: run.proc.pid, spawnedAt: run.spawned) } ?? false
            let r = run.proc.stop(ctlPath: mine ? d?.ctl : nil, qemuPid: mine ? d?.qemu_pid : nil,
                                  timeouts: StopTimeouts(ctl: 70, stdin: 10, term: 10, kill: 5))
            log("收尾：停止用到「\(r.stage.rawValue)」一步")
        }
        run.lines.close()
    }

    private func result(_ s: Scenario, _ run: Run?, ready: SessionDoc? = nil, stop: Double? = nil,
                        metrics: [LiveMetric]? = nil, embed: EmbedDrive.Result? = nil, notes: [String: String] = [:]) -> ScenarioResult {
        ScenarioResult(scenario: s.rawValue, ok: false, seconds: 0, phases: run?.phases ?? [], ready_s: ready?.ready_s,
                       exit_code: run?.proc.exitCode, stop_s: stop.map { ($0 * 10).rounded() / 10 }, metrics: metrics,
                       embed: embed, notes: notes)
    }

    private func runScenario(_ s: Scenario) -> ScenarioResult {
        var o = cfg.options
        if s == .noTap {
            o.mode = .full; o.link = .bypass; o.noTap = true
        }
        guard SessionFiles.lockFree(cfg.lockFile) else {
            check("运行锁空闲", false, "另一个任务拿着 \(cfg.lockFile.path)")
            return result(s, nil)
        }
        guard var run = spawn(o, s.rawValue) else { return result(s, nil) }
        defer { cleanup(run) }
        switch s {
        case .basic: return basic(o, &run)
        case .stopPreparing: return stopPreparing(o, &run)
        case .stopBooting: return stopBooting(o, &run)
        case .stdinEOF: return stdinEOF(o, &run)
        case .qemuCrash: return qemuCrash(o, &run)
        case .noTap: return noTap(o, &run)
        }
    }

    private func waitReady(_ o: LaunchOptions, _ run: inout Run) -> SessionDoc? {
        let d = waitMine(&run, timeout: readyTimeout(o)) { $0.phase == .ready }
        let ok = d?.phase == .ready
        check("就绪", ok, ok ? String(format: "ready_s %.1f，阶段 %@", d?.ready_s ?? -1, run.phases.map(\.phase).joined(separator: "→"))
                             : "阶段 \(d?.phase.rawValue ?? "没有 session.json")；输出：\(tail(run))")
        return ok ? d : nil
    }

    /// The final state after the launcher exited (it writes session.json first).
    private func finalDoc(_ run: Run) -> SessionDoc? {
        guard let d = cfg.handle.session(), SessionHandle.matches(d, pid: run.proc.pid, spawnedAt: run.spawned) else { return nil }
        return d
    }

    // MARK: scenarios

    private func basic(_ o: LaunchOptions, _ run: inout Run) -> ScenarioResult {
        guard let ready = waitReady(o, &run) else { return result(.basic, run) }
        // fast mode has nothing to check or build: preparing lasts a few milliseconds and is usually not seen
        let seq = run.phases.map(\.phase)
        let order = ["preparing", "building-qemu", "booting", "ready"]
        let ranks = seq.compactMap { order.firstIndex(of: $0) }
        let wantSeq = ranks.count == seq.count && ranks == ranks.sorted() && seq.contains("booting") && seq.last == "ready"
            && (o.mode == .fast || seq.first == "preparing")
        check(o.mode == .fast ? "阶段依次是 booting → ready" : "阶段依次是 preparing → booting → ready", wantSeq,
              seq.joined(separator: "→"))
        var notes: [String: String] = [:]
        guard let ctl = SessionHandle.control(ready) else { check("ctl", false, "session.json 没有 ctl"); return result(.basic, run, ready: ready) }
        do {
            let r = try ctl.ping()
            check("ctl ping", r.ok && r.pid == run.proc.pid, r.raw)
        } catch { check("ctl ping", false, "\(error)") }

        // the lock: a second launcher job exits 4 and names this one; our session.json is untouched
        let busy = LauncherProcess(spec: cfg.busySpec)
        do {
            try busy.start()
            let exited = busy.waitExit(timeout: 90)
            if !exited { _ = busy.stop(ctlPath: nil, qemuPid: nil, timeouts: StopTimeouts(ctl: 0, stdin: 2, term: 10, kill: 5)) }
            let msg = busy.outputTail.joined(separator: " ")
            let still = cfg.handle.session().map { SessionHandle.matches($0, pid: run.proc.pid, spawnedAt: run.spawned) } ?? false
            check("第二个任务退出码 4，提示里有占用者的 pid", exited && busy.exitCode == 4 && msg.contains(String(run.proc.pid)) && still,
                  "退出码 \(busy.exitCode.map(String.init) ?? "未退出")；\(msg.suffix(160))")
        } catch { check("第二个任务", false, "\(error)") }

        // QMP on the tools socket, as the app's buttons and embedded picture use it
        let qmp: QMPClient
        do { qmp = try SessionHandle.qmp(ready) } catch {
            check("连上 qmp-tools.sock", false, "\(error)")
            return result(.basic, run, ready: ready)
        }
        let shot = (ready.run_dir ?? NSTemporaryDirectory()) + "/selftest-shot.ppm"
        func frame() throws -> PPMImage {
            try qmp.screendump(to: shot, device: SessionHandle.screendumpDevice(ready))
            return try PPMImage(contentsOf: URL(fileURLWithPath: shot))
        }
        func save(_ name: String, _ img: PPMImage?) {
            guard let d = cfg.saveDir, let img else { return }
            try? img.ppmData.write(to: d.appendingPathComponent("\(o.mode.rawValue)-\(o.linkApplies ? o.link.rawValue + "-" : "")\(o.display.rawValue)-\(name).ppm"))
        }

        if o.mode == .full {
            // how much changes on its own in one second; a view switch must change much more. Right after ready
            // the picture can still be settling (MR: the camera layer), so wait up to 15 s for a quiet second.
            var idle = 1.0
            var b: PPMImage?
            let settle0 = Date()
            for _ in 0..<15 {
                let a = try? frame()
                Thread.sleep(forTimeInterval: 1)
                b = try? frame()
                idle = min(idle, a.flatMap { x in b.map { x.changedFraction(vs: $0) } } ?? 1)
                if idle < 0.01 { break }
            }
            notes["idle_changed_pct"] = String(format: "%.2f", idle * 100)
            notes["settle_s"] = String(format: "%.0f", Date().timeIntervalSince(settle0))
            var last = b
            for v in [PreviewView.ap, .left, .right, .sbs] {
                do {
                    let r = try ctl.view(v)
                    let followed = cfg.handle.waitLive(timeout: 6, poll: 0.1) { $0.model?.view == v.rawValue } != nil
                    Thread.sleep(forTimeInterval: 0.5)
                    let img = try frame()
                    let f = last.map { $0.changedFraction(vs: img) } ?? 1
                    save("view-\(v.rawValue)", img)
                    last = img
                    notes["view_\(v.rawValue)_changed_pct"] = String(format: "%.1f", f * 100)
                    check("预览 \(v.rawValue)：回复、live.json 跟上、画面变了",
                          r.ok && r.reply == "ok view=\(v.rawValue)" && followed && f > max(0.01, 3 * idle),
                          String(format: "回复 %@，live.json 跟上 %@，变了的像素 %.1f%%（空闲 1 秒 %.2f%%）",
                                 r.reply ?? r.error ?? "?", followed ? "是" : "否", f * 100, idle * 100))
                } catch { check("预览 \(v.rawValue)", false, "\(error)") }
            }
        } else {
            do {
                let r = try ctl.view(.ap)
                check("不能切预览", !r.ok && r.code == "not_full", r.raw)
            } catch { check("不能切预览", false, "\(error)") }
        }

        // input reaches the guest
        if o.mode != .debug { do {
            let before = cfg.handle.live()?.input.mode
            try qmp.tap("f1")
            let flipped = cfg.handle.waitLive(timeout: 8) { $0.input.mode != nil && $0.input.mode != before }
            check("F1 切换 视角/应用（live.json input.mode）", flipped != nil, "\(before ?? "?") → \(flipped?.input.mode ?? "没变")")
            try qmp.tap("f1")
            let back = cfg.handle.waitLive(timeout: 8) { $0.input.mode == before } != nil
            check("再按 F1 回来", back, before ?? "?")
            let yaw0 = cfg.handle.live()?.input.yaw ?? 0
            try qmp.rel(dx: 150)
            let turned = cfg.handle.waitLive(timeout: 8) { abs(($0.input.yaw ?? yaw0) - yaw0) > 10 }
            check("鼠标 150 计数转头超过 10°", turned != nil, String(format: "%.1f° → %.1f°", yaw0, turned?.input.yaw ?? yaw0))
            try qmp.tap("r")
            let home = cfg.handle.waitLive(timeout: 8) { abs($0.input.yaw ?? 99) < 0.5 }
            check("R 回到起点", home != nil, String(format: "偏航 %.1f°", home?.input.yaw ?? cfg.handle.live()?.input.yaw ?? -1))
        } catch { check("输入", false, "\(error)") } }

        // 20 screendumps at the size, not flat
        let dims = (ready.size ?? o.size).split(separator: "x").compactMap { Int($0) }
        do {
            var good = 0
            var bad = ""
            var costs: [Double] = []
            for i in 0..<20 {
                let t = Date()
                let img = try frame()
                costs.append(Date().timeIntervalSince(t) * 1000)
                if i == 0 { save("frame", img) }
                if dims.count == 2 && img.width == dims[0] && img.height == dims[1] && img.lumaVariance() > 0 { good += 1 }
                else { bad = "\(img.width)x\(img.height) 方差 \(img.lumaVariance())" }
            }
            costs.sort()
            notes["screendump_ms_median"] = String(format: "%.1f", costs[costs.count / 2])
            check("20 张截图都是 \(ready.size ?? o.size) 且不是纯色", good == 20,
                  good == 20 ? String(format: "每张中位数 %.1f ms", costs[costs.count / 2]) : "\(good)/20，\(bad)")
        } catch { check("截图", false, "\(error)") }
        qmp.close()

        // every number the 性能 tab shows is there (live.json is rewritten every 2 s; the latency needs the input above)
        var metrics: [LiveMetric] = []
        let full = o.mode == .full, debug = o.mode == .debug
        let steady = cfg.handle.waitLive(timeout: 12, poll: 0.25) { l in
            LiveMetrics.shown(l, full: full, debug: debug).allSatisfy { $0.value != nil } && (debug || (l.composed_fps ?? 0) > 0)
        }
        if let l = steady ?? cfg.handle.live() {
            metrics = LiveMetrics.shown(l, full: full, debug: debug)
            let missing = metrics.filter { $0.value == nil }.map(\.key)
            check("性能页的数字都有值、有标签", missing.isEmpty && metrics.allSatisfy { !$0.label.isEmpty },
                  missing.isEmpty ? LiveMetrics.describe(metrics) : "缺 \(missing.joined(separator: "、"))；\(LiveMetrics.describe(metrics))")
            if debug {
                check("提交帧率 > 0，没有合成帧率", (l.desktop.submit_fps ?? 0) > 0 && l.composed_fps == nil, "\(l.desktop.submit_fps ?? -1)")
            } else {
                check("提交帧率 > 合成帧率 > 0", (l.desktop.submit_fps ?? 0) > (l.composed_fps ?? 0) && (l.composed_fps ?? 0) > 0,
                      "\(l.desktop.submit_fps ?? -1) / \(l.composed_fps ?? -1)")
            }
            if full {
                check("模型出图 > 0，预览没有停", (l.model?.pairs_fps ?? 0) > 0 && l.model?.stale == false,
                      "pairs_fps \(l.model?.pairs_fps ?? -1)，stale \(l.model?.stale.map { String($0) } ?? "?")")
            }
        } else { check("live.json", false, "读不到") }
        let errs = cfg.handle.session()?.errors ?? []
        check("errors[] 是空的", errs.isEmpty, errs.map { "\($0.kind.rawValue): \($0.text)" }.joined(separator: "；"))

        // the embedded picture's core path over one tools connection
        var emb: EmbedDrive.Result?
        if cfg.embed {
            let tagNow = tag
            let e = EmbedDrive(doc: ready, handle: cfg.handle, tag: tagNow + " 内嵌", log: log)
                .run(liveTimeout: 8, saveDir: cfg.saveDir?.appendingPathComponent("\(o.mode.rawValue)-\(o.linkApplies ? o.link.rawValue + "-" : "")\(o.display.rawValue)-embed"))
            checks += e.checks
            emb = e
        }

        // stop as the app's 停止 does
        let t = Date()
        let r = run.proc.stop(ctlPath: ready.ctl, qemuPid: ready.qemu_pid, note: { [log] in log("停止：" + $0) })
        let stopS = Date().timeIntervalSince(t)
        let fin = finalDoc(run)
        let rec = fin?.recording.map { FileManager.default.fileExists(atPath: $0) } ?? false
        check("停止：ctl 一步就够，退出码 0，phase stopped",
              r.stage == .ctl && r.exitCode == 0 && fin?.phase == .stopped && fin?.exit_code == 0,
              String(format: "用到「%@」，退出码 %@，phase %@，%.1f 秒", r.stage.rawValue, r.exitCode.map(String.init) ?? "?",
                     fin?.phase.rawValue ?? "?", stopS))
        if !debug { check("停止后有操作记录目录", rec, fin?.recording.map { ($0 as NSString).lastPathComponent } ?? "没有") }
        check("停止后运行锁空闲、QEMU 已退出", lockFreed() && qemuGone(ready.qemu_pid), "QEMU pid \(ready.qemu_pid ?? 0)")
        if let rec = fin?.recording { notes["recording"] = (rec as NSString).lastPathComponent }
        return result(.basic, run, ready: ready, stop: stopS, metrics: metrics, embed: emb, notes: notes)
    }

    private func stopPreparing(_ o: LaunchOptions, _ run: inout Run) -> ScenarioResult {
        guard let d = waitMine(&run, timeout: 120, poll: 0.01, until: { _ in true }) else {
            check("看到 session.json", false, "输出：\(tail(run))")
            return result(.stopPreparing, run)
        }
        let at = d.phase
        let t = Date()
        let r = run.proc.stop(ctlPath: d.ctl, qemuPid: nil, timeouts: StopTimeouts(ctl: 70, stdin: 10, term: 10, kill: 5))
        let stopS = Date().timeIntervalSince(t)
        let fin = finalDoc(run)
        check("在 preparing 阶段发出停止", at == .preparing, "发出时是 \(at.rawValue)")
        check("停止：退出码 0，phase stopped，QEMU 没有启动",
              r.exitCode == 0 && fin?.phase == .stopped && fin?.qemu_pid == nil,
              String(format: "用到「%@」，退出码 %@，phase %@，qemu_pid %@，%.1f 秒", r.stage.rawValue,
                     r.exitCode.map(String.init) ?? "?", fin?.phase.rawValue ?? "?", fin?.qemu_pid.map(String.init) ?? "无", stopS))
        check("运行锁空闲", lockFreed())
        return result(.stopPreparing, run, stop: stopS, notes: ["stopped_in": at.rawValue])
    }

    private func stopBooting(_ o: LaunchOptions, _ run: inout Run) -> ScenarioResult {
        guard let d = waitMine(&run, timeout: 240, poll: 0.05, until: { $0.phase == .booting && $0.qemu_pid != nil }),
              d.phase == .booting else {
            check("看到 booting", false, "阶段 \(run.phases.map(\.phase).joined(separator: "→"))；输出：\(tail(run))")
            return result(.stopBooting, run)
        }
        Thread.sleep(forTimeInterval: 2)              // QEMU is up, the guest is booting
        let still = cfg.handle.session()?.phase
        let t = Date()
        let r = run.proc.stop(ctlPath: d.ctl, qemuPid: d.qemu_pid, timeouts: StopTimeouts(ctl: 70, stdin: 10, term: 10, kill: 5))
        let stopS = Date().timeIntervalSince(t)
        let fin = finalDoc(run)
        check("在 booting 阶段发出停止", still == .booting, "发出时是 \(still?.rawValue ?? "?")")
        check("停止：70 秒内，退出码 0，phase stopped",
              r.exitCode == 0 && fin?.phase == .stopped && stopS < 70,
              String(format: "用到「%@」，退出码 %@，phase %@，%.1f 秒", r.stage.rawValue, r.exitCode.map(String.init) ?? "?",
                     fin?.phase.rawValue ?? "?", stopS))
        check("运行锁空闲、QEMU 已退出", lockFreed() && qemuGone(d.qemu_pid), "QEMU pid \(d.qemu_pid ?? 0)")
        return result(.stopBooting, run, stop: stopS)
    }

    private func stdinEOF(_ o: LaunchOptions, _ run: inout Run) -> ScenarioResult {
        guard let ready = waitReady(o, &run) else { return result(.stdinEOF, run) }
        let t = Date()
        run.proc.closeStdin()
        let exited = run.proc.waitExit(timeout: 75)
        let stopS = Date().timeIntervalSince(t)
        let fin = finalDoc(run)
        check("只关标准输入：退出码 0，phase stopped",
              exited && run.proc.exitCode == 0 && fin?.phase == .stopped,
              String(format: "退出码 %@，phase %@，%.1f 秒", run.proc.exitCode.map(String.init) ?? "未退出", fin?.phase.rawValue ?? "?", stopS))
        check("运行锁空闲、QEMU 已退出", lockFreed() && qemuGone(ready.qemu_pid), "QEMU pid \(ready.qemu_pid ?? 0)")
        return result(.stdinEOF, run, ready: ready, stop: stopS)
    }

    private func qemuCrash(_ o: LaunchOptions, _ run: inout Run) -> ScenarioResult {
        guard let ready = waitReady(o, &run) else { return result(.qemuCrash, run) }
        guard let q = ready.qemu_pid, LauncherProcess.isQemu(pid: q) else {
            check("session.json 的 qemu_pid 是 QEMU", false, "qemu_pid \(ready.qemu_pid ?? 0)")
            return result(.qemuCrash, run, ready: ready)
        }
        let t = Date()
        kill(q, SIGKILL)                              // QEMU only, not the launcher
        let exited = run.proc.waitExit(timeout: 40)
        let s = Date().timeIntervalSince(t)
        let fin = finalDoc(run)
        let err = fin?.errors.first { $0.kind == .qemuExit }
        check("QEMU 被杀：errors[] 有 qemu-exit，phase failed，退出码 6",
              exited && run.proc.exitCode == 6 && fin?.phase == .failed && err != nil,
              String(format: "退出码 %@，phase %@，%.1f 秒；%@", run.proc.exitCode.map(String.init) ?? "未退出",
                     fin?.phase.rawValue ?? "?", s, err?.text ?? "没有 qemu-exit"))
        check("qemu-exit 指向 qemu.out", err?.file.map { FileManager.default.fileExists(atPath: $0) } ?? false, err?.file ?? "无")
        check("运行锁空闲", lockFreed())
        return result(.qemuCrash, run, ready: ready, stop: s, notes: ["error": err?.text ?? ""])
    }

    private func noTap(_ o: LaunchOptions, _ run: inout Run) -> ScenarioResult {
        guard let ready = waitReady(o, &run) else { return result(.noTap, run) }
        let t = Date()
        let d = waitMine(&run, timeout: 30, poll: 0.25) { $0.errors.contains { $0.kind == .panel } }
        let panel = d?.errors.first { $0.kind == .panel }
        let after = Date().timeIntervalSince(t)
        check("模型断开：就绪后出现 panel 错误", panel != nil, panel.map { String(format: "%.1f 秒后：%@", after, $0.text) } ?? "30 秒内没有")
        let r = run.proc.stop(ctlPath: ready.ctl, qemuPid: ready.qemu_pid)
        check("停止：退出码 0", r.exitCode == 0, "用到「\(r.stage.rawValue)」")
        return result(.noTap, run, ready: ready, notes: ["panel": panel?.text ?? "", "after_ready_s": String(format: "%.1f", after)])
    }
}
