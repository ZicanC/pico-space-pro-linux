import Foundation

/// The embedded picture's core path end to end, without a window: FramePoller and InputEncoder over one
/// ToolsChannel, exactly as the app's 画面 tab and capture use them. `pslsim embed` runs it against a real
/// session and `pslsim selftest --fake` against the stand-in.
///
/// Steps: frames arrive at the session's size; (full mode) the frames follow a ctl view switch; F1 by key code
/// flips the input mode; 30 small motions are coalesced and turn the head, and the picture changes; a held W is
/// released by releaseAll (exactly one up) and walks the head; ⌃⌥ held and released by releaseAll; R returns.
/// Optionally (`abSeconds`) the model and Monado rates are sampled from live.json without and with the poller.
/// A session in the debugging mode has steps of its own (DebugDrive.swift).
public final class EmbedDrive: @unchecked Sendable {
    public struct ABResult: Codable, Sendable {
        public var seconds: Double
        public var off: [String: Double]
        public var on: [String: Double]
        public var change_pct: [String: Double]
    }

    public struct Result: Codable, Sendable {
        public var ok: Bool
        public var checks: [Selftest.Check]
        public var stats: FrameStats
        public var input_batches: Int
        public var input_events: Int
        public var idle_distinct_frames: Int?
        /// Share of pixels that changed: over one idle second, across each view switch, across the head turn.
        public var idle_changed: Double?
        public var view_changed: [String: Double]?
        public var turn_changed: Double?
        public var ab: ABResult?
        public var seconds: Double
    }

    let doc: SessionDoc
    private let handle: SessionHandle
    private let tag: String
    private let log: @Sendable (String) -> Void
    private(set) var checks: [Selftest.Check] = []

    public init(doc: SessionDoc, handle: SessionHandle, tag: String = "", log: @escaping @Sendable (String) -> Void = { _ in }) {
        self.doc = doc
        self.handle = handle
        self.tag = tag
        self.log = log
    }

    @discardableResult
    func check(_ name: String, _ ok: Bool, _ detail: String = "") -> Bool {
        let n = tag.isEmpty ? name : "[\(tag)] \(name)"
        checks.append(Selftest.Check(name: n, ok: ok, detail: detail))
        log("\(ok ? "通过" : "失败")  \(n)\(detail.isEmpty ? "" : "：" + detail)")
        return ok
    }

    /// Frames as they arrive (digest and time), shared with the poller thread.
    final class FrameLog: @unchecked Sendable {
        private let lock = NSLock()
        private var items: [(t: TimeInterval, digest: UInt64, w: Int, h: Int, variance: Double)] = []
        private var latest: PPMImage?
        func add(_ img: PPMImage) {
            let v = img.lumaVariance(samples: 1024)
            let d = img.digest
            lock.withLock {
                items.append((ProcessInfo.processInfo.systemUptime, d, img.width, img.height, v))
                latest = img
            }
        }
        var image: PPMImage? { lock.withLock { latest } }
        var count: Int { lock.withLock { items.count } }
        var last: (t: TimeInterval, digest: UInt64, w: Int, h: Int, variance: Double)? { lock.withLock { items.last } }
        func since(_ t: TimeInterval) -> [UInt64] { lock.withLock { items.filter { $0.t >= t }.map(\.digest) } }
        /// Waits for a frame taken after `t` whose digest differs from `digest`.
        func waitChange(from digest: UInt64?, after t: TimeInterval, timeout: TimeInterval) -> Bool {
            let end = Date().addingTimeInterval(timeout)
            while Date() < end {
                if since(t).contains(where: { $0 != digest }) { return true }
                Thread.sleep(forTimeInterval: 0.05)
            }
            return false
        }
        func waitCount(_ n: Int, timeout: TimeInterval) -> Bool {
            let end = Date().addingTimeInterval(timeout)
            while count < n && Date() < end { Thread.sleep(forTimeInterval: 0.05) }
            return count >= n
        }
    }

    private func sampleRates(_ seconds: TimeInterval) -> [String: Double] {
        var n = 0
        return sampleRates(seconds, count: &n)
    }

    private func sampleRates(_ seconds: TimeInterval, count: inout Int) -> [String: Double] {
        var acc: [String: [Double]] = [:]
        var lastT: Double?
        let end = Date().addingTimeInterval(seconds)
        while Date() < end {
            if let l = handle.live(), l.t != lastT {
                lastT = l.t
                count += 1
                for (k, v) in [("pairs_fps", l.model?.pairs_fps), ("model_in_fps", l.model?.in_fps),
                               ("composed_fps", l.composed_fps), ("submit_fps", l.desktop.submit_fps)] {
                    if let v { acc[k, default: []].append(v) }
                }
            }
            Thread.sleep(forTimeInterval: 0.5)
        }
        return acc.mapValues { ($0.reduce(0, +) / Double($0.count) * 100).rounded() / 100 }
    }

    /// One overhead sample (`pslsim measure`): the model and Monado rates from live.json over `seconds`, with the
    /// embedded picture's poller running (`poll`) or not. Every distinct live.json counts once.
    public struct Measurement: Codable, Sendable {
        public var seconds: Double
        public var poll: Bool
        public var samples: Int
        public var mean: [String: Double]
        public var stats: FrameStats?
    }

    public static func measure(doc: SessionDoc, handle: SessionHandle, seconds: TimeInterval, poll: Bool) throws -> Measurement {
        var channel: ToolsChannel?
        var poller: FramePoller?
        if poll {
            guard let path = doc.qmp_tools else { throw SocketError.connect("qmp-tools.sock", ENOENT) }
            let ch = ToolsChannel(path: path)
            let p = FramePoller(channel: ch, device: SessionHandle.screendumpDevice(doc), scheduler: SessionHandle.pollScheduler(doc)) { _, _ in }
            try p.start()
            channel = ch
            poller = p
            Thread.sleep(forTimeInterval: 2)          // let the rates see the poller before sampling
        }
        defer {
            poller?.stop()
            channel?.close()
        }
        let drive = EmbedDrive(doc: doc, handle: handle)
        var n = 0
        let mean = drive.sampleRates(seconds, count: &n)
        return Measurement(seconds: seconds, poll: poll, samples: n, mean: mean, stats: poller?.stats)
    }

    /// `saveDir`: keep the frames the checks compared (idle, per view, before and after the turn) as PPM files.
    public func run(abSeconds: TimeInterval = 0, liveTimeout: TimeInterval = 8, saveDir: URL? = nil) -> Result {
        if doc.isDebug { return runDebug(saveDir: saveDir) }
        func save(_ name: String, _ img: PPMImage?) {
            guard let saveDir, let img else { return }
            try? FileManager.default.createDirectory(at: saveDir, withIntermediateDirectories: true)
            try? img.ppmData.write(to: saveDir.appendingPathComponent(name + ".ppm"))
        }
        let t0 = Date()
        guard let path = doc.qmp_tools else {
            check("qmp-tools.sock", false, "session.json 没有 qmp_tools")
            return Result(ok: false, checks: checks, stats: FrameStats(), input_batches: 0, input_events: 0, seconds: 0)
        }
        var ab: ABResult?
        var off: [String: Double] = [:]
        if abSeconds > 0 {
            log("对照：先不截图采样 \(Int(abSeconds)) 秒")
            off = sampleRates(abSeconds)
        }

        let channel = ToolsChannel(path: path, keepWire: true)
        let frames = FrameLog()
        let poller = FramePoller(channel: channel, device: SessionHandle.screendumpDevice(doc)) { img, _ in frames.add(img) }
        defer {
            poller.stop()
            channel.close()
        }
        do { try poller.start() } catch {
            check("截图线程", false, "\(error)")
            return Result(ok: false, checks: checks, stats: FrameStats(), input_batches: 0, input_events: 0, seconds: 0)
        }
        let dirMode = poller.dir.flatMap { try? FileManager.default.attributesOfItem(atPath: $0.path)[.posixPermissions] as? Int }
        check("截图目录只有自己能读写（0700）", dirMode == 0o700, String(format: "%o", dirMode ?? 0))

        // frames at the session's size, not flat
        let dims = (doc.size ?? "").split(separator: "x").compactMap { Int($0) }
        let gotFrames = frames.waitCount(3, timeout: 15)
        let last = frames.last
        check("内嵌画面有帧，尺寸对，不是纯色",
              gotFrames && dims.count == 2 && last?.w == dims[0] && last?.h == dims[1] && (last?.variance ?? 0) > 0,
              "\(frames.count) 帧，\(last.map { "\($0.w)x\($0.h)" } ?? "?")（要 \(doc.size ?? "?")），方差 \(String(format: "%.1f", last?.variance ?? 0))，错误 \(poller.stats.errors) \(poller.stats.lastError ?? "")")

        // how much the picture changes on its own (an animated desktop makes "it changed" weak evidence)
        let idleT = ProcessInfo.processInfo.systemUptime
        let idleA = frames.image
        Thread.sleep(forTimeInterval: 1.0)
        let idleB = frames.image
        let idleDistinct = Set(frames.since(idleT)).count
        let idleChanged = idleA.flatMap { a in idleB.map { a.changedFraction(vs: $0) } } ?? 0
        save("idle-a", idleA); save("idle-b", idleB)
        log(String(format: "空闲 1 秒：%d 种不同的帧，变了的像素 %.2f%%", idleDistinct, idleChanged * 100))
        // a real change: well above what changes on its own, and at least 1 % of the picture
        func moved(_ f: Double) -> Bool { f > max(0.01, 3 * idleChanged) }
        var viewChanged: [String: Double] = [:]

        // full mode: the frames follow a view switch over ctl
        if doc.isFull, let ctl = SessionHandle.control(doc) {
            let before = handle.live()?.model?.view.flatMap(PreviewView.init(rawValue:)) ?? .sbs
            for v in [PreviewView.left, before == .left ? .sbs : before] {
                let img0 = frames.image
                let d0 = frames.last?.digest
                let t = ProcessInfo.processInfo.systemUptime
                let r = try? ctl.view(v)
                _ = frames.waitChange(from: d0, after: t, timeout: 4)
                _ = handle.waitLive(timeout: liveTimeout, poll: 0.1) { $0.model?.view == v.rawValue }
                Thread.sleep(forTimeInterval: 0.4)            // a frame drawn after the switch
                let img1 = frames.image
                let f = img0.flatMap { a in img1.map { a.changedFraction(vs: $0) } } ?? 0
                viewChanged[v.rawValue] = f
                save("view-\(v.rawValue)", img1)
                check("切到「\(v.rawValue)」后内嵌画面跟着变", r?.ok == true && moved(f),
                      String(format: "回复 %@，变了的像素 %.1f%%（空闲 %.2f%%）", r?.reply ?? r?.error ?? "无", f * 100, idleChanged * 100))
            }
        }

        let enc = InputEncoder()
        enc.begin(flags: 0)
        func send(_ ev: [InputEvent]) { channel.send(ev) }

        // F1 by key code flips the input mode, and back
        let mode0 = handle.live()?.input.mode
        send(enc.keyCode(0x7A, down: true)); send(enc.keyCode(0x7A, down: false))
        let flipped = handle.waitLive(timeout: liveTimeout, poll: 0.1) { $0.input.mode != nil && $0.input.mode != mode0 }
        check("F1（键码 0x7A）切换输入模式", flipped != nil, "\(mode0 ?? "?") → \(flipped?.input.mode ?? "没变")")
        send(enc.keyCode(0x7A, down: true)); send(enc.keyCode(0x7A, down: false))
        let restored = handle.waitLive(timeout: liveTimeout, poll: 0.1) { $0.input.mode == mode0 } != nil
        check("再按 F1 回到原来的模式", restored, mode0 ?? "?")

        // 30 motions of 5 points, 1 ms apart: coalesced into fewer batches, 150 counts in all
        channel.drain()
        let b0 = channel.sentBatches, w0 = channel.wire.count
        let yaw0 = handle.live()?.input.yaw ?? 0
        let beforeTurn = frames.image
        for _ in 0..<30 {
            send(enc.motion(dx: 5, dy: 0))
            Thread.sleep(forTimeInterval: 0.001)
            send(enc.tick())
        }
        send(enc.flush())
        channel.drain()
        let batches = channel.sentBatches - b0
        let sumX = channel.wire[w0...].reduce(0) { acc, line in
            guard let v = try? JSONValue.parse(Data(line.utf8)), let evs = v["arguments"]?["events"]?.array else { return acc }
            return acc + evs.reduce(0) { $0 + ($1["data"]?["axis"]?.string == "x" ? ($1["data"]?["value"]?.int ?? 0) : 0) }
        }
        check("鼠标移动合并发送（8 毫秒）", batches > 0 && batches < 30 && sumX == 150, "30 次移动 → \(batches) 条 input-send-event，x 合计 \(sumX)")
        let turned = handle.waitLive(timeout: liveTimeout, poll: 0.1) { abs(($0.input.yaw ?? yaw0) - yaw0) > 10 }
        check("150 计数转头超过 10°", turned != nil, String(format: "%.1f° → %.1f°", yaw0, turned?.input.yaw ?? yaw0))
        Thread.sleep(forTimeInterval: 0.6)                    // frames drawn after the turn reached the guest
        let afterTurn = frames.image
        let turnChanged = beforeTurn.flatMap { a in afterTurn.map { a.changedFraction(vs: $0) } } ?? 0
        save("turn-before", beforeTurn); save("turn-after", afterTurn)
        check("转头后内嵌画面变了", moved(turnChanged),
              String(format: "变了的像素 %.1f%%（空闲 1 秒 %.2f%%）", turnChanged * 100, idleChanged * 100))

        // hold W, then releaseAll: exactly one up (w); the head walks
        let head0 = handle.live()?.input.head ?? []
        send(enc.keyCode(0x0D, down: true))
        send(enc.keyCode(0x0D, down: true, isRepeat: true))         // auto-repeat: dropped
        Thread.sleep(forTimeInterval: 0.6)
        let rel = enc.releaseAll()
        check("releaseAll 只放开按着的 W", rel == [.key(qcode: "w", down: false)], "\(rel)")
        send(rel)
        let walked = handle.waitLive(timeout: liveTimeout, poll: 0.1) { l in
            guard let h = l.input.head, h.count == 3, head0.count == 3 else { return false }
            let d = zip(h, head0).map { (($0 ?? 0) - ($1 ?? 0)) }
            return (d.map { $0 * $0 }.reduce(0, +)).squareRoot() > 0.1
        }
        func fmtHead(_ h: [Double?]?) -> String { h.map { $0.map { String(format: "%.2f", $0 ?? 0) }.joined(separator: ",") } ?? "没动" }
        check("按住 W 走了一段", walked != nil, "\(fmtHead(head0)) → \(fmtHead(walked?.input.head))")

        // ⌃⌥ down by flagsChanged, then the release path: ups for both, nothing else
        send(enc.flagsChanged(0x0001 | KeyMap.controlFlag))
        send(enc.flagsChanged(0x0001 | 0x0020 | KeyMap.controlFlag | KeyMap.optionFlag))
        let rel2 = enc.releaseAll()
        check("⌃⌥ 按着时释放：送出两个抬起", rel2 == [.key(qcode: "ctrl", down: false), .key(qcode: "alt", down: false)], "\(rel2)")
        send(rel2)

        // R back to the start
        send(enc.keyCode(0x0F, down: true)); send(enc.keyCode(0x0F, down: false))
        let home = handle.waitLive(timeout: liveTimeout, poll: 0.1) { abs($0.input.yaw ?? 99) < 0.5 }
        check("R 回到起点", home != nil, String(format: "偏航 %.1f°", home?.input.yaw ?? handle.live()?.input.yaw ?? -1))
        channel.drain()

        if abSeconds > 0 {
            log("对照：开着截图采样 \(Int(abSeconds)) 秒")
            let on = sampleRates(abSeconds)
            var ch: [String: Double] = [:]
            for (k, v) in on { if let o = off[k], o > 0 { ch[k] = ((v - o) / o * 1000).rounded() / 10 } }
            ab = ABResult(seconds: abSeconds, off: off, on: on, change_pct: ch)
            log("对照：不截图 \(off)；截图 \(on)；变化 % \(ch)")
        }

        let st = poller.stats
        // measured (dump time over wall time in the last seconds), not the schedule's plan, which is the budget
        // by construction
        check("截图开销在预算内（实测 ≤ 10%）", (st.duty ?? 1) <= 0.105,
              String(format: "每张 %.1f ms（P95 %.1f），周期 %.0f ms，实测 %.1f 帧/秒，实测占用 %.1f%%（计划 %.1f%%）",
                     st.meanCostMs ?? -1, st.p95CostMs ?? -1, st.periodMs ?? -1, st.fps ?? -1, (st.duty ?? 0) * 100,
                     (st.plannedDuty ?? 0) * 100))
        let qom = channel.wire.filter { $0.contains("\"qom-") }
        check("工具 QMP 只发过允许的命令", qom.isEmpty && channel.wire.allSatisfy {
            $0.contains("\"input-send-event\"") || $0.contains("\"screendump\"") || $0.contains("\"qmp_capabilities\"")
        }, "\(channel.wire.count) 条")
        return Result(ok: checks.allSatisfy(\.ok), checks: checks, stats: st, input_batches: channel.sentBatches,
                      input_events: channel.sentEvents, idle_distinct_frames: idleDistinct, idle_changed: idleChanged,
                      view_changed: viewChanged.isEmpty ? nil : viewChanged, turn_changed: turnChanged, ab: ab,
                      seconds: (Date().timeIntervalSince(t0) * 10).rounded() / 10)
    }
}
