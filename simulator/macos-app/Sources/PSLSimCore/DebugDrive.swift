import Foundation

/// The debugging mode's part of `EmbedDrive.run`: no input bridge and no model, the pointer is a position in the picture,
/// and the picture stands still while nobody does anything.
///
/// Steps: frames arrive at the session's size; 30 positions 1 ms apart are coalesced and the last one counts; a press on
/// the dock's button for the home page changes the picture, and again (the guest says where the button is; with the
/// stand-in: the picture follows the pointer); ⌃⌥C by key codes opens the control centre and closes it; releaseAll
/// releases what is held; nothing but the allowed commands went over the socket.
extension EmbedDrive {
    /// Runs a script in the guest through the share's cmd folder (guest/debug.sh); its output without the last line.
    private func guest(_ name: String, _ script: String, timeout: TimeInterval = 20) -> String? {
        guard let share = doc.share.map({ URL(fileURLWithPath: $0) }) else { return nil }
        let out = share.appendingPathComponent("results/cmd-\(name).out")
        let tmp = share.appendingPathComponent("cmd/\(name).tmp")
        let ctl = "ctl() { setpriv --reuid=1000 --regid=1000 --init-groups env HOME=/home/psl XDG_RUNTIME_DIR=/run/user/1000 psl-spacectl \"$@\"; }\n"
        do {
            try? FileManager.default.removeItem(at: out)
            try Data((ctl + script + "\n").utf8).write(to: tmp)
            try FileManager.default.moveItem(at: tmp, to: share.appendingPathComponent("cmd/\(name).sh"))
        } catch { return nil }
        let end = Date().addingTimeInterval(timeout)
        while Date() < end {
            if let t = try? String(contentsOf: out, encoding: .utf8), let r = t.range(of: "exit=", options: .backwards) {
                return String(t[..<r.lowerBound]).trimmingCharacters(in: .whitespacesAndNewlines)
            }
            Thread.sleep(forTimeInterval: 0.05)
        }
        return nil
    }

    /// "OK X Y WIDTH HEIGHT" in pixels of the picture → 0 ... 1.
    static func place(_ reply: String?, width: Int, height: Int) -> (x: Double, y: Double)? {
        let f = (reply ?? "").split(separator: " ")
        guard f.count >= 3, f[0] == "OK", let x = Double(f[1]), let y = Double(f[2]), width > 0, height > 0 else { return nil }
        return (x / Double(width), y / Double(height))
    }

    func runDebug(saveDir: URL?) -> Result {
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
        let channel = ToolsChannel(path: path, keepWire: true)
        let frames = FrameLog()
        let poller = FramePoller(channel: channel, device: SessionHandle.screendumpDevice(doc), scheduler: SessionHandle.pollScheduler(doc)) { img, _ in
            frames.add(img)
        }
        defer {
            poller.stop()
            channel.close()
        }
        do { try poller.start() } catch {
            check("截图线程", false, "\(error)")
            return Result(ok: false, checks: checks, stats: FrameStats(), input_batches: 0, input_events: 0, seconds: 0)
        }
        let dims = (doc.size ?? "").split(separator: "x").compactMap { Int($0) }
        let got = frames.waitCount(3, timeout: 15), last = frames.last
        check("内嵌画面有帧，尺寸对，不是纯色",
              got && dims.count == 2 && last?.w == dims[0] && last?.h == dims[1] && (last?.variance ?? 0) > 0,
              "\(frames.count) 帧，\(last.map { "\($0.w)x\($0.h)" } ?? "?")（要 \(doc.size ?? "?")），错误 \(poller.stats.errors) \(poller.stats.lastError ?? "")")
        guard got, dims.count == 2 else {
            return Result(ok: false, checks: checks, stats: poller.stats, input_batches: 0, input_events: 0, seconds: 0)
        }

        /// Does something and waits until more than `share` of the picture is different; the share that is.
        func change(_ name: String, atLeast share: Double, timeout: TimeInterval = 5, _ act: () -> Void) -> Double {
            let before = frames.image
            act()
            let end = Date().addingTimeInterval(timeout)
            var f = 0.0
            while Date() < end {
                Thread.sleep(forTimeInterval: 0.1)
                f = before.flatMap { a in frames.image.map { a.changedFraction(vs: $0) } } ?? 0
                if f >= share { break }
            }
            Thread.sleep(forTimeInterval: 0.3)
            save(name, frames.image)
            return before.flatMap { a in frames.image.map { a.changedFraction(vs: $0) } } ?? f
        }

        let enc = InputEncoder()
        enc.begin(flags: 0)
        func send(_ ev: [InputEvent]) { channel.send(ev) }

        // 30 positions, 1 ms apart: fewer batches, and the last one is where the pointer is
        channel.drain()
        let b0 = channel.sentBatches, w0 = channel.wire.count
        for i in 1...30 {
            send(enc.position(x: 0.5, y: 0.02 + Double(i) * 0.001))
            Thread.sleep(forTimeInterval: 0.001)
            send(enc.tick())
        }
        send(enc.flush())
        channel.drain()
        let batches = channel.sentBatches - b0
        var at: [String: Int] = [:]
        for line in channel.wire[w0...] {
            for e in (try? JSONValue.parse(Data(line.utf8)))?["arguments"]?["events"]?.array ?? [] where e["type"]?.string == "abs" {
                if let a = e["data"]?["axis"]?.string { at[a] = e["data"]?["value"]?.int }
            }
        }
        check("鼠标位置合并发送，最后一个算数", batches > 0 && batches < 30 && at == ["x": 16384, "y": 1638], "30 个位置 → \(batches) 条，最后 \(at)")

        func click(_ p: (x: Double, y: Double)) {
            send(enc.position(x: p.x, y: p.y))
            send(enc.button("left", down: true))
            send(enc.button("left", down: false))
        }
        if doc.fake == true {
            let f = change("pointer", atLeast: 0.005) { click((x: 0.8, y: 0.7)) }
            check("画面跟着鼠标", f > 0.005, String(format: "变了的像素 %.1f%%", f * 100))
        } else {
            for (i, what) in ["关上", "打开"].enumerated() {
                let r = guest("embed\(i)", "ctl view where dock library")
                guard let p = Self.place(r, width: dims[0], height: dims[1]) else {
                    check("程序坞的主页按钮在画面里", false, r ?? "客体没有回答")
                    break
                }
                let f = change("home-\(i)", atLeast: 0.004) { click(p) }      // icons and names only: the page has no plate
                check("点程序坞的主页按钮，主页\(what)", f > 0.004, String(format: "变了的像素 %.1f%%", f * 100))
            }
            for (i, what) in ["打开", "关上"].enumerated() {
                let f = change("control-\(i)", atLeast: 0.02) {
                    send(enc.flagsChanged(0x0001 | KeyMap.controlFlag))
                    send(enc.flagsChanged(0x0001 | 0x0020 | KeyMap.controlFlag | KeyMap.optionFlag))
                    send(enc.keyCode(0x08, down: true)); send(enc.keyCode(0x08, down: false))
                    send(enc.flagsChanged(0))
                }
                check("⌃⌥C \(what)控制中心", f > 0.02, String(format: "变了的像素 %.1f%%", f * 100))
            }
        }

        // what is held when the capture ends is released, and nothing else
        send(enc.position(x: 0.5, y: 0.02))
        send(enc.button("left", down: true))
        send(enc.keyCode(0x0D, down: true))
        let rel = enc.releaseAll()
        check("releaseAll 放开鼠标键和 W", rel == [.button(name: "left", down: false), .key(qcode: "w", down: false)], "\(rel)")
        send(rel)
        channel.drain()
        check("输入没有出错", channel.errors == 0, channel.lastError ?? "")

        let st = poller.stats
        check("截图开销在预算内（实测 ≤ 55%）", (st.duty ?? 1) <= 0.55,
              String(format: "每张 %.1f ms（P95 %.1f），周期 %.0f ms，实测 %.1f 帧/秒，实测占用 %.1f%%", st.meanCostMs ?? -1, st.p95CostMs ?? -1,
                     st.periodMs ?? -1, st.fps ?? -1, (st.duty ?? 0) * 100))
        check("工具 QMP 只发过允许的命令", channel.wire.allSatisfy {
            $0.contains("\"input-send-event\"") || $0.contains("\"screendump\"") || $0.contains("\"qmp_capabilities\"")
        }, "\(channel.wire.count) 条")
        return Result(ok: checks.allSatisfy(\.ok), checks: checks, stats: st, input_batches: channel.sentBatches,
                      input_events: channel.sentEvents, seconds: (Date().timeIntervalSince(t0) * 10).rounded() / 10)
    }
}
