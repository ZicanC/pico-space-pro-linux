// pslsim: the headless CLI over PSLSimCore (M5.12). Used by the tests, by regress and by hand.
//
//   pslsim start [--fake --out DIR] [--mode fast|full|debug] [--link L] [--no-tap] [--size WxH] [--smp N] [--mem MB]
//                [--accel hvf|tcg] [--display cocoa|none] [--ready-timeout S] [--shell|--classic] [--setup]
//                runs in the foreground until the launcher exits; Ctrl+C runs the stop escalation
//   pslsim status [--wait ready [--pid N]] [--timeout S]   session.json + live.json (+ stale) as JSON
//   pslsim view ap|left|right|sbs                    ctl view, then waits for live.json model.view
//   pslsim key QCODE [--hold S]                      a key tap over qmp-tools.sock
//   pslsim rel DX [DY]                               a mouse move over qmp-tools.sock
//   pslsim frame FILE.ppm                            a screendump (full: the model's preview), checked
//   pslsim stop [--timeout S]                        ctl stop, waits for stopped/failed
//   pslsim embed [--ab S] [--save DIR] [--json FILE] the embedded picture's core path against the running session:
//                                                    frame poller + input encoder over one tools connection
//                                                    (--ab S: model/Monado rates S seconds without, then with polling)
//   pslsim measure [--poll] [--seconds S] [--json F] model/Monado rates from live.json over S seconds, with or
//                                                    without the embedded picture's poller (the overhead A/B)
//   pslsim profile --link L [--json FILE]            「测一次性能」: psl simulator profile as a separate job, then
//                                                    the report as the app shows it
//   pslsim report DIR... [--json FILE]               decode profile report.json files as the app does
//   pslsim selftest --fake [--json FILE]             the stand-in end to end (no QEMU)
//   pslsim selftest --real [--mode M --link L --display none|cocoa --size WxH --shell|--classic] [--scenario basic,stop-preparing,
//                stop-booting,stdin-eof,qemu-crash,no-tap|all] [--launcher PATH] [--no-embed] [--save DIR] [--json F]
//                                                    the same core path against real QEMU (RealSelftest)
// Common: --repo ROOT (checkout), --out DIR (a --fake session's directory), --session FILE, --python PATH,
// --launcher PATH (launch.py for --fake).
import Foundation
import PSLSimCore

setvbuf(stdout, nil, _IOLBF, 0)

func err(_ s: String) { FileHandle.standardError.write(Data((s + "\n").utf8)) }

func die(_ s: String, _ code: Int32 = 1) -> Never {
    err("pslsim: 错误: " + s)
    exit(code)
}

func printJSON<T: Encodable>(_ v: T) {
    let e = JSONEncoder()
    e.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
    if let d = try? e.encode(v) { print(String(decoding: d, as: UTF8.self)) }
}

struct Args {
    var positional: [String] = []
    var opts: [String: String] = [:]
    var flags: Set<String> = []
    static let flagNames: Set<String> = ["--fake", "--real", "--no-tap", "--keep", "--no-embed", "--poll", "--shell", "--classic", "--setup"]

    init(_ argv: ArraySlice<String>) {
        var it = argv.makeIterator()
        while let a = it.next() {
            if a.hasPrefix("--") {
                if let eq = a.firstIndex(of: "=") {
                    opts[String(a[..<eq])] = String(a[a.index(after: eq)...])
                } else if Args.flagNames.contains(a) {
                    flags.insert(a)
                } else if let v = it.next() {
                    opts[a] = v
                } else {
                    die("\(a) 后面缺少值", 2)
                }
            } else {
                positional.append(a)
            }
        }
    }

    func int(_ k: String) -> Int? {
        guard let v = opts[k] else { return nil }
        guard let i = Int(v) else { die("\(k) 要一个整数：\(v)", 2) }
        return i
    }

    func double(_ k: String, _ d: Double) -> Double {
        guard let v = opts[k] else { return d }
        guard let x = Double(v) else { die("\(k) 要一个数：\(v)", 2) }
        return x
    }
}

let argv = CommandLine.arguments
guard argv.count >= 2 else {
    err("用法: pslsim start|status|view|key|rel|frame|stop|embed|measure|profile|report|selftest …（见 simulator/macos-app/README.md）")
    exit(2)
}
let sub = argv[1]
let args = Args(argv.dropFirst(2))
let python = args.opts["--python"] ?? LauncherProcess.defaultPython

func repo() -> RepoLocation {
    guard let r = RepoLocator.locate(explicit: args.opts["--repo"], userSetting: nil) else {
        die("找不到仓库（tools/workspace.py）。用 --repo 指定，或设 PSL_REPO")
    }
    return r
}

func handle() -> SessionHandle {
    if let f = args.opts["--session"] {
        let u = URL(fileURLWithPath: f)
        return SessionHandle(dir: u.deletingLastPathComponent(), lockFile: nil)
    }
    if let d = args.opts["--out"] { return SessionHandle(dir: URL(fileURLWithPath: d), lockFile: nil) }
    return SessionHandle(repo: repo())
}

func current() -> (SessionHandle, SessionDoc) {
    let h = handle()
    guard let d = h.session() else { die("没有 session.json：\(h.sessionURL.path)") }
    return (h, d)
}

func running() -> (SessionHandle, SessionDoc) {
    let (h, d) = current()
    if h.isStale(d) { die("session.json 是上次留下的（pid \(d.pid) 不在了或锁空闲）") }
    guard d.phase.running else { die("会话已经结束（\(d.phase.rawValue)，退出码 \(d.exit_code.map(String.init) ?? "?")）") }
    return (h, d)
}

func options() -> LaunchOptions {
    var o = LaunchOptions()
    if let m = args.opts["--mode"] { o.setMode(SimMode(rawValue: m) ?? { die("--mode 只能是 fast、full、debug", 2) }()) }
    if let l = args.opts["--link"] { o.link = SimLink(rawValue: l) ?? { die("--link 只能是 bypass、dpu、mr", 2) }() }
    if let a = args.opts["--accel"] { o.accel = SimAccel(rawValue: a) ?? { die("--accel 只能是 hvf、tcg", 2) }() }
    if let d = args.opts["--display"] { o.display = SimDisplay(rawValue: d) ?? { die("--display 只能是 cocoa、none", 2) }() }
    if args.flags.contains("--shell") && args.flags.contains("--classic") { die("--shell 和 --classic 只能写一个", 2) }
    if args.flags.contains("--shell") { o.desktop = .shell }
    if args.flags.contains("--classic") { o.desktop = .classic }
    o.setup = args.flags.contains("--setup")
    o.noTap = args.flags.contains("--no-tap")
    if let s = args.opts["--size"] { o.size = s }
    if let n = args.int("--smp") { o.smp = n }
    if let n = args.int("--mem") { o.mem = n }
    if let n = args.int("--ready-timeout") { o.readyTimeout = n }
    do {
        let v = try o.validated()
        if let note = try LaunchOptions.checkSize(mode: o.mode, size: o.size).note { err("pslsim: " + note) }
        return v
    } catch { die("\(error)") }
}

struct StatusOut: Encodable {
    var session: SessionDoc?
    var live: LiveDoc?
    var stale: Bool
    var session_file: String
}

final class StopFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var v = false
    func set() -> Bool { lock.withLock { let was = v; v = true; return !was } }
}

switch sub {
case "start":
    let o = options()
    let fake = args.flags.contains("--fake")
    let spec: LauncherProcess.Spec
    let h: SessionHandle
    if fake {
        guard let out = args.opts["--out"] else { die("--fake 要和 --out 目录一起用", 2) }
        let launcher = args.opts["--launcher"].map { URL(fileURLWithPath: $0) } ?? repo().workLauncher
        spec = LauncherProcess.fakeSpec(launcher: launcher, out: URL(fileURLWithPath: out), options: o, python: python)
        h = SessionHandle(dir: URL(fileURLWithPath: out), lockFile: nil)
    } else {
        let r = repo()
        spec = LauncherProcess.guiSpec(repo: r, options: o, python: python)
        h = SessionHandle(repo: r)
    }
    err("pslsim: 启动 \(spec.commandLine)")
    let proc = LauncherProcess(spec: spec, onLine: { stream, line in
        err((stream == .stderr ? "启动器! " : "启动器| ") + line)
    })
    do { try proc.start() } catch { die("启动不了：\(error)") }
    print("{\"launcher_pid\": \(proc.pid)}")
    let flag = StopFlag()
    signal(SIGINT, SIG_IGN)
    signal(SIGTERM, SIG_IGN)
    var sources: [DispatchSourceSignal] = []
    for s in [SIGINT, SIGTERM] {
        let src = DispatchSource.makeSignalSource(signal: s, queue: .global())
        src.setEventHandler {
            guard flag.set() else { return }
            let doc = h.session()
            let mine = doc.map { SessionHandle.matches($0, pid: proc.pid, spawnedAt: proc.startedAt ?? Date()) } ?? false
            err("pslsim: 收到信号，停止")
            let r = proc.stop(ctlPath: mine ? doc?.ctl : nil, qemuPid: mine ? doc?.qemu_pid : nil,
                              note: { err("pslsim: " + $0) })
            err("pslsim: 停止用到「\(r.stage.rawValue)」一步")
        }
        src.resume()
        sources.append(src)
    }
    while !proc.waitExit(timeout: 1) {}
    let code = proc.exitCode ?? 1
    if let d = h.session(), !SessionHandle.matches(d, pid: proc.pid, spawnedAt: proc.startedAt ?? Date()) {
        err("pslsim: 启动器退出（\(code)），没有写本次的 session.json。最后的输出：")
        for l in proc.stderrTail.suffix(10) { err("  " + l) }
    }
    exit(code)

case "status":
    let h = handle()
    if let w = args.opts["--wait"] {
        guard let want = Phase(rawValue: w) else { die("--wait 的阶段不认识：\(w)", 2) }
        let t = args.double("--timeout", 900)
        // a session.json from an earlier run is not an answer: with --pid only that launcher's file counts;
        // without it, a file that had already finished (or was stale) before the wait began is skipped
        let pid = args.int("--pid").map(Int32.init)
        let since = Date().timeIntervalSince1970
        let d = h.wait(timeout: t, poll: 0.25) { doc in
            if let pid, doc.pid != pid { return false }
            let ended = !doc.phase.running || h.isStale(doc)
            if pid == nil && ended && (doc.updated ?? doc.started) < since { return false }
            return doc.phase == want || (ended && want.running)
        }
        guard let d else { die("等了 \(Int(t)) 秒还不是 \(w)") }
        if d.phase != want {
            printJSON(StatusOut(session: d, live: h.live(), stale: h.isStale(d), session_file: h.sessionURL.path))
            die("会话是 \(d.phase.rawValue)，不会再到 \(w) 了")
        }
    }
    let d = h.session()
    printJSON(StatusOut(session: d, live: h.live(), stale: d.map(h.isStale) ?? false, session_file: h.sessionURL.path))

case "view":
    guard let v = args.positional.first.flatMap(PreviewView.init(rawValue:)) else { die("用法: pslsim view ap|left|right|sbs", 2) }
    let (h, d) = running()
    guard let ctl = SessionHandle.control(d) else { die("session.json 没有 ctl") }
    do {
        let r = try ctl.view(v)
        print(r.raw)
        guard r.ok else { exit(1) }
        let followed = h.waitLive(timeout: 6, poll: 0.2) { $0.model?.view == v.rawValue } != nil
        if !followed { die("live.json 的 model.view 没有跟上") }
    } catch { die("\(error)") }

case "key", "rel":
    let (_, d) = running()
    do {
        let q = try SessionHandle.qmp(d)
        defer { q.close() }
        if sub == "key" {
            guard let k = args.positional.first else { die("用法: pslsim key QCODE（比如 f1、r、w）", 2) }
            try q.tap(k, hold: args.double("--hold", 0.05))
        } else {
            guard let dx = args.positional.first.flatMap({ Int($0) }) else { die("用法: pslsim rel DX [DY]", 2) }
            try q.rel(dx: dx, dy: args.positional.dropFirst().first.flatMap { Int($0) } ?? 0)
        }
        print("{\"ok\": true}")
    } catch { die("\(error)") }

case "frame":
    guard let f = args.positional.first else { die("用法: pslsim frame FILE.ppm", 2) }
    let (_, d) = running()
    do {
        let q = try SessionHandle.qmp(d)
        defer { q.close() }
        let path = URL(fileURLWithPath: f).standardizedFileURL.path
        try q.screendump(to: path, device: SessionHandle.screendumpDevice(d))
        let img = try PPMImage(contentsOf: URL(fileURLWithPath: path))
        print(String(format: "{\"file\": \"%@\", \"width\": %d, \"height\": %d, \"luma_variance\": %.2f, \"device\": \"%@\"}",
                     path, img.width, img.height, img.lumaVariance(), SessionHandle.screendumpDevice(d) ?? "console0"))
    } catch { die("\(error)") }

case "stop":
    let (h, d) = running()
    guard let ctl = SessionHandle.control(d) else { die("session.json 没有 ctl") }
    let t0 = Date()
    do {
        let r = try ctl.stop()
        err("pslsim: " + r.raw)
    } catch { die("ctl stop 发不出去：\(error)") }
    let t = args.double("--timeout", 90)
    guard let fin = h.wait(timeout: t, poll: 0.25, until: { !$0.phase.running }) else { die("等了 \(Int(t)) 秒还没停") }
    // the launcher writes the final session.json, then exits: give it a moment, then check the pid
    let end = Date().addingTimeInterval(10)
    while SessionFiles.pidAlive(fin.pid) && Date() < end { Thread.sleep(forTimeInterval: 0.1) }
    printJSON(StatusOut(session: fin, live: h.live(), stale: false, session_file: h.sessionURL.path))
    err(String(format: "pslsim: 用了 %.1f 秒；启动器%@", Date().timeIntervalSince(t0),
               SessionFiles.pidAlive(fin.pid) ? "还在" : "已退出"))
    exit(fin.phase == .stopped ? 0 : 1)

case "embed":
    let (h, d) = running()
    guard d.phase == .ready else { die("会话还没就绪（\(d.phase.rawValue)）") }
    let res = EmbedDrive(doc: d, handle: h, tag: d.mode, log: { err("pslsim: " + $0) })
        .run(abSeconds: args.double("--ab", 0), saveDir: args.opts["--save"].map { URL(fileURLWithPath: $0) })
    if let j = args.opts["--json"] {
        let e = JSONEncoder()
        e.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        try? e.encode(res).write(to: URL(fileURLWithPath: j))
    }
    err("pslsim: embed \(res.ok ? "通过" : "失败")：\(res.checks.filter(\.ok).count)/\(res.checks.count)，\(res.seconds) 秒")
    exit(res.ok ? 0 : 1)

case "measure":
    // overhead sample for the A/B: rates from live.json over --seconds S, with (--poll) or without the poller
    let (h, d) = running()
    guard d.phase == .ready else { die("会话还没就绪（\(d.phase.rawValue)）") }
    do {
        let m = try EmbedDrive.measure(doc: d, handle: h, seconds: args.double("--seconds", 40), poll: args.flags.contains("--poll"))
        let e = JSONEncoder()
        e.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        if let data = try? e.encode(m) {
            if let j = args.opts["--json"] { try? data.write(to: URL(fileURLWithPath: j)) }
            print(String(decoding: data, as: UTF8.self))
        }
    } catch { die("\(error)") }

case "profile", "report":
    struct Seg: Encodable { var key: String; var label: String; var median_ms: Double?; var p95_ms: Double?; var n: Int?; var reliable: Bool? }
    struct Summary: Encodable {
        var dir: String
        var link: String?
        var composed_fps: Double?
        var app_fps: Double?
        var model_in_fps: Double?
        var eye_pairs_per_s: Double?
        var host_median_ms: Double?
        var host_p95_ms: Double?
        var host_n: Int?
        var top: [Seg]
    }
    func summary(_ d: URL, _ r: ProfileReport) -> Summary {
        Summary(dir: d.path, link: r.config?.link, composed_fps: r.rates?.composed_fps, app_fps: r.rates?.app_fps,
                model_in_fps: r.rates?.model_in_fps, eye_pairs_per_s: r.rates?.eye_pairs_per_s,
                host_median_ms: r.hostLatency?.median_ms, host_p95_ms: r.hostLatency?.p95_ms, host_n: r.hostLatency?.n,
                top: r.topSegments(5).map { Seg(key: $0.key, label: $0.label, median_ms: $0.stat.median_ms, p95_ms: $0.stat.p95_ms, n: $0.stat.n,
                                                    reliable: $0.stat.reliable) })
    }
    func emit(_ s: [Summary]) {
        let e = JSONEncoder()
        e.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        if let d = try? e.encode(s) {
            if let j = args.opts["--json"] { try? d.write(to: URL(fileURLWithPath: j)) }
            print(String(decoding: d, as: UTF8.self))
        }
    }
    if sub == "report" {
        guard !args.positional.isEmpty else { die("用法: pslsim report DIR...", 2) }
        var out: [Summary] = []
        var bad = 0
        for p in args.positional {
            let d = URL(fileURLWithPath: p)
            do { out.append(summary(d, try ProfileReport.load(dir: d))) } catch {
                err("pslsim: \(p)：\(error)")
                bad += 1
            }
        }
        emit(out)
        exit(bad == 0 ? 0 : 1)
    }
    guard let l = args.opts["--link"].flatMap(SimLink.init(rawValue:)) else { die("用法: pslsim profile --link bypass|dpu|mr", 2) }
    let r = repo()
    if !SessionFiles.lockFree(r.lockFile) { die("模拟器正被另一个任务占用（运行锁 \(r.lockFile.path)）", 4) }
    let job = ProfileJob(spec: ProfileJob.spec(repo: r, link: l, python: python), link: l,
                         profileDir: r.interactiveOut.appendingPathComponent("profile"),
                         onLine: { stream, line in err((stream == .stderr ? "测量! " : "测量| ") + line) })
    do { try job.start() } catch { die("启动不了：\(error)") }
    let flag = StopFlag()
    signal(SIGINT, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: SIGINT, queue: .global())
    src.setEventHandler { if flag.set() { job.stop(note: { err("pslsim: " + $0) }) } }
    src.resume()
    while !job.waitExit(timeout: 1) {}
    let code = job.exitCode ?? 1
    guard code == 0 else { die("测量任务退出，退出码 \(code)", code) }
    guard let (d, rep) = job.report() else { die("测量结束了，但没找到报告") }
    emit([summary(d, rep)])

case "selftest" where args.flags.contains("--real"):
    // the app's core path against real QEMU; --launcher PATH runs that launch.py directly (no workspace sync)
    var o = options()
    if o.setup { die("自测要点程序坞上的按钮，不能从首次设置开始", 2) }
    if args.opts["--display"] == nil { o.display = .none }
    if args.opts["--ready-timeout"] == nil { o.readyTimeout = 300 }
    let r = repo()
    let direct = args.opts["--launcher"].map { URL(fileURLWithPath: $0).standardizedFileURL }
    let workLauncher = direct ?? r.workLauncher
    let names = (args.opts["--scenario"] ?? "basic").split(separator: ",").map(String.init)
    var scenarios: [RealSelftest.Scenario] = []
    for n in names {
        // all: no-tap only for full Bypass; stop-preparing not in fast mode (its preparing lasts milliseconds)
        if n == "all" {
            scenarios += RealSelftest.Scenario.allCases.filter {
                ($0 != .noTap || (o.mode == .full && o.link == .bypass)) && ($0 != .stopPreparing || o.mode != .fast)
            }
        }
        else if let s = RealSelftest.Scenario(rawValue: n) { scenarios.append(s) }
        else { die("不认识的场景：\(n)（\(RealSelftest.Scenario.allCases.map(\.rawValue).joined(separator: "、"))、all）", 2) }
    }
    if !SessionFiles.lockFree(r.lockFile) { die("模拟器正被另一个任务占用（运行锁 \(r.lockFile.path)）", 4) }
    let py = python
    let cfg = RealSelftest.Config(
        options: o,
        spec: { opts in direct.map { LauncherProcess.directSpec(launcher: $0, options: opts, python: py) }
                    ?? LauncherProcess.guiSpec(repo: r, options: opts, python: py) },
        busySpec: LauncherProcess.busyProbeSpec(launcher: workLauncher, python: py),
        handle: SessionHandle(repo: r), lockFile: r.lockFile, embed: !args.flags.contains("--no-embed"),
        saveDir: args.opts["--save"].map { URL(fileURLWithPath: $0) })
    err("pslsim: 真 QEMU 端到端（\(direct == nil ? "经 tools/workspace.py" : "直接运行 " + workLauncher.path)）：\(scenarios.map(\.rawValue).joined(separator: "、"))")
    let rep = RealSelftest(config: cfg, log: { err("pslsim: " + $0) }).run(scenarios)
    if let j = args.opts["--json"] {
        let e = JSONEncoder()
        e.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        try? e.encode(rep).write(to: URL(fileURLWithPath: j))
    }
    err("pslsim: selftest --real \(rep.ok ? "通过" : "失败")：\(rep.checks.filter(\.ok).count)/\(rep.checks.count)，\(rep.seconds) 秒")
    exit(rep.ok ? 0 : 1)

case "selftest":
    guard args.flags.contains("--fake") else { die("用法: pslsim selftest --fake | --real [--mode …] [--scenario …]", 2) }
    let launcher = args.opts["--launcher"].map { URL(fileURLWithPath: $0) } ?? repo().workLauncher
    let st = Selftest(launcher: launcher, python: python, log: { err("pslsim: " + $0) })
    let rep = st.run(keepOut: args.flags.contains("--keep"))
    if let j = args.opts["--json"] {
        let e = JSONEncoder()
        e.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        try? e.encode(rep).write(to: URL(fileURLWithPath: j))
    }
    err("pslsim: selftest \(rep.ok ? "通过" : "失败")：\(rep.checks.filter(\.ok).count)/\(rep.checks.count)，\(rep.seconds) 秒")
    exit(rep.ok ? 0 : 1)

default:
    die("不认识的子命令：\(sub)", 2)
}
