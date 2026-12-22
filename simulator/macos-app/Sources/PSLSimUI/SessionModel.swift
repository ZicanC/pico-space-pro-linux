import AppKit
import Foundation
import Observation
import PSLSimCore

/// One sample of the 性能 sparklines.
public struct PerfSample: Identifiable, Sendable {
    public let id: Int
    public let t: Date
    public let submit: Double?
    public let composed: Double?
    public let pairs: Double?
    public let latency: Double?
}

/// The app's state: options, the launcher child, the session files and what the views show.
/// The launcher stays the only owner of QEMU; this model only spawns it, reads its files and talks to ctl.sock,
/// and (through one ToolsChannel) to qmp-tools.sock for key taps, the embedded picture and the captured input.
@MainActor
@Observable
public final class SessionModel {
    // configuration
    public var options: LaunchOptions { didSet { saveOptions() } }
    public var useFake: Bool { didSet { defaults.set(useFake, forKey: Self.fakeKey); rewatch() } }
    public private(set) var repo: RepoLocation?

    // what the files say
    public private(set) var session: SessionDoc?
    public private(set) var live: LiveDoc?
    public private(set) var stale = false
    public private(set) var history: [PerfSample] = []

    // the launcher child (nil when reattached to a session started elsewhere, or idle)
    public private(set) var launching = false
    public private(set) var ownsLauncher = false
    public private(set) var reattached = false
    public private(set) var stopping = false
    public private(set) var spawnedAt: Date?
    public private(set) var launcherPid: Int32?

    // messages
    public private(set) var logs: [LogLine] = []
    public private(set) var failureText: String?       // the launcher exited without this run's session.json
    public private(set) var failureLines: [String] = []
    public var message: String?                          // the last action's result (view, key, start)

    // view state kept here, not in @State: the Command Line Tools have no SwiftUI macro plugin
    public var tab: MainTab = .status
    public var logFilter: LogLine.Kind?
    public var logShowStatus = false
    public var customSize = ""
    /// 自定义 picked in the size menu (the typed text may still be a preset value).
    public var customSizeSelected = false

    // the embedded picture (「内嵌画面」: --display none) and the capture
    public private(set) var frameImage: CGImage?
    public private(set) var frameStats: FrameStats?
    public private(set) var captured = false
    /// Where an event is in the embedded picture (the 画面 tab's view sets it); the debugging mode points with it.
    @ObservationIgnored var picturePlace: CaptureController.Place?
    /// The 画面 tab is on screen: the poller runs only then (a screendump stalls the guest briefly).
    public var screenVisible = false { didSet { if screenVisible != oldValue { updateEmbedded() } } }

    // 「测一次性能」
    public var profileLink: SimLink = .bypass
    public private(set) var profileRunning = false
    public private(set) var profileStopping = false
    public private(set) var profileLines: [String] = []
    public private(set) var profileDir: URL?
    public private(set) var profileReport: ProfileReport?
    public private(set) var profileFailure: String?
    public private(set) var profileIsLast = false        // the shown report is from before this app started
    /// Another launch.py job (any mode) holds the run lock.
    public private(set) var lockHeld = false

    private var launcher: LauncherProcess?
    private var watcher: SessionWatcher?
    private var channel: ToolsChannel?
    private var channelPath: String?
    private var poller: FramePoller?
    private(set) var capture: CaptureController?
    private var profileJob: ProfileJob?
    private var stopTask: Task<Void, Never>?
    private var lockTimer: Timer?
    private var nextLogId = 0
    private var nextSampleId = 0
    private let previewOnly: Bool
    private let defaults: UserDefaults
    private let fakeOut: URL

    static let optionsKey = "PSLSimOptions"
    static let fakeKey = "PSLSimUseFake"
    static let historySeconds: TimeInterval = 120
    static let maxLogLines = 4000

    public init(repo: RepoLocation? = RepoLocator.locate(), defaults: UserDefaults = .standard, fakeDir: URL? = nil) {
        previewOnly = false
        self.repo = repo
        self.defaults = defaults
        fakeOut = fakeDir ?? Self.defaultFakeDir
        if let d = defaults.data(forKey: Self.optionsKey), let o = try? JSONDecoder().decode(LaunchOptions.self, from: d) {
            options = o
        } else {
            options = LaunchOptions()
        }
        useFake = defaults.bool(forKey: Self.fakeKey)
        capture = makeCapture(hardware: true)
        // The first touch of the build folder under 文稿 / 桌面 / 下载 blocks until the user answers macOS's privacy
        // prompt (asked again after every rebuild: the ad hoc signature changes). Touch it off the main thread first,
        // so the window shows meanwhile and says what it waits for; read the session, profile and lock after that.
        if let out = repo?.interactiveOut, Self.mayNeedConsent(out) {
            message = S.waitingForConsent
            Task.detached { [weak self] in
                try? FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
                let fd = Darwin.open(out.path, O_EVTONLY)
                if fd >= 0 { Darwin.close(fd) }
                await MainActor.run { [weak self] in
                    guard let self else { return }
                    if self.message == S.waitingForConsent { self.message = nil }
                    self.folderReady()
                }
            }
        } else {
            folderReady()
        }
    }

    /// A model with fixed contents and no files or processes (the views' render tests).
    public init(preview session: SessionDoc?, live: LiveDoc?, logs: [String] = [], options: LaunchOptions = LaunchOptions(),
                failure: (String, [String])? = nil) {
        previewOnly = true
        repo = nil
        defaults = UserDefaults(suiteName: "PSLSimPreview") ?? .standard
        fakeOut = Self.defaultFakeDir
        self.options = options
        useFake = false
        self.session = session
        self.live = live
        for l in logs { appendLog(.stdout, l) }
        if let live { record(live) }
        if let failure { failureText = failure.0; failureLines = failure.1 }
        capture = makeCapture(hardware: false)
    }

    /// The preview model with a frame and a profile report (the render tests).
    public func setPreview(frame: PPMImage?, stats: FrameStats?, captured: Bool = false, profile: ProfileReport? = nil,
                           profileDir: URL? = nil) {
        guard previewOnly else { return }
        frameImage = frame?.cgImage
        frameStats = stats
        self.captured = captured
        profileReport = profile
        self.profileDir = profileDir
    }

    // MARK: derived state

    /// The session the views show as current: this launcher's, or a live one we reattached to.
    public var current: SessionDoc? {
        guard let s = session else { return nil }
        if ownsLauncher, let pid = launcherPid, let at = spawnedAt { return SessionHandle.matches(s, pid: pid, spawnedAt: at) ? s : nil }
        if previewOnly { return s }
        return s.phase.running && !stale ? s : nil
    }

    public var running: Bool { launching || ownsLauncher || (current?.phase.running ?? false) }
    public var phase: Phase? { current?.phase }
    public var ready: Bool { phase == .ready }
    public var isFull: Bool { current?.isFull ?? (options.mode == .full) }
    public var isDebug: Bool { current?.isDebug ?? (options.mode == .debug) }
    /// The current session's errors, or the last session's when nothing runs (the 错误 tab says which).
    public var errors: [SessionError] { current?.errors ?? session?.errors ?? [] }
    public var currentLive: LiveDoc? { current == nil ? nil : live }

    public var phaseText: String {
        if let p = phase { return S.phase(p) }
        if launching || ownsLauncher { return S.launching }
        return S.idle
    }

    public var sessionDir: URL? {
        if useFake { return fakeOut }
        return repo?.interactiveOut
    }

    static var defaultFakeDir: URL { FileManager.default.temporaryDirectory.appendingPathComponent("pslsim-app-fake") }

    // MARK: files

    private func rewatch() {
        guard !previewOnly, !running else { return }
        watcher?.stop()
        watcher = nil
        session = nil
        live = nil
        guard let dir = sessionDir else { return }
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        startWatching(dir)
    }

    /// Folders macOS guards with a privacy prompt (TCC): the first file access there can block.
    nonisolated static func mayNeedConsent(_ url: URL) -> Bool {
        let home = FileManager.default.homeDirectoryForCurrentUser.standardizedFileURL.path
        let p = url.standardizedFileURL.path
        return ["Documents", "Desktop", "Downloads"].contains { p == home + "/" + $0 || p.hasPrefix(home + "/" + $0 + "/") }
    }

    /// Everything that reads the build folder at start-up.
    private func folderReady() {
        rewatch()
        loadLastProfile()
        refreshLock()
        lockTimer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.refreshLock() }
        }
    }

    private func startWatching(_ dir: URL) {
        let w = SessionWatcher(dir: dir) { [weak self] s, l in
            MainActor.assumeIsolated { self?.apply(s, l) }
        }
        watcher = w
        w.start()
        w.check()
        if let s = session, s.phase.running, !stale, !ownsLauncher {
            reattached = true
            message = S.reattached
        }
    }

    private func apply(_ s: SessionDoc?, _ l: LiveDoc?) {
        if let s { session = s }
        if let s, let dir = sessionDir {
            let lockFile = useFake ? nil : dir.appendingPathComponent(".session.lock")
            stale = SessionHandle(dir: dir, lockFile: lockFile).isStale(s)
        }
        if let l {
            live = l
            if current != nil { record(l) }
        }
        if reattached, let s, !s.phase.running || stale { reattached = false }
        updateEmbedded()
    }

    private func record(_ l: LiveDoc) {
        guard l.phase == .ready else { return }
        let now = Date()
        history.append(PerfSample(id: nextSampleId, t: now, submit: l.desktop.submit_fps, composed: l.composed_fps,
                                  pairs: l.model?.pairs_fps, latency: l.latency.bridge_to_compose_ms))
        nextSampleId += 1
        history.removeAll { now.timeIntervalSince($0.t) > Self.historySeconds }
    }

    private func saveOptions() {
        if let d = try? JSONEncoder().encode(options) { defaults.set(d, forKey: Self.optionsKey) }
    }

    public func setRepo(_ url: URL) {
        defaults.set(url.path, forKey: RepoLocator.userDefaultsKey)
        repo = RepoLocator.locate(explicit: url.path)
        message = repo == nil ? S.repoMissing : nil
        rewatch()
    }

    // MARK: log

    func appendLog(_ stream: OutStream, _ text: String) {
        logs.append(LogLine(id: nextLogId, stream: stream, kind: LogClassifier.classify(text, stream: stream), text: text))
        nextLogId += 1
        if logs.count > Self.maxLogLines { logs.removeFirst(logs.count - Self.maxLogLines) }
    }

    public func clearLog() { logs.removeAll() }

    // MARK: actions

    /// The mode picker: the size, vCPUs and memory follow where they still stand at the mode's default.
    public func setMode(_ m: SimMode) {
        options.setMode(m)
        customSize = ""
        customSizeSelected = false
    }

    public func start() {
        guard !running, !profileRunning else { return }
        let opt: LaunchOptions
        do { opt = try options.validated() } catch {
            message = "\(S.cannotStart)：\(error)"
            return
        }
        let spec: LauncherProcess.Spec
        if useFake {
            guard let launcher = repo?.workLauncher ?? Self.mainTreeLauncher() else { message = S.repoMissing; return }
            spec = LauncherProcess.fakeSpec(launcher: launcher, out: fakeOut, options: opt)
        } else {
            guard let repo else { message = S.repoMissing; return }
            spec = LauncherProcess.guiSpec(repo: repo, options: opt)
        }
        failureText = nil
        failureLines = []
        message = nil
        history = []
        stopping = false
        reattached = false
        if opt.display == .none { tab = .screen }
        appendLog(.stdout, "$ " + spec.commandLine)
        let p = LauncherProcess(spec: spec, onLine: { [weak self] stream, line in
            Task { @MainActor in self?.appendLog(stream, line) }
        }, onExit: { [weak self] code in
            Task { @MainActor in self?.launcherExited(code) }
        })
        do {
            try p.start()
        } catch {
            message = "\(S.cannotStart)：\(error)"
            return
        }
        launcher = p
        launcherPid = p.pid
        spawnedAt = p.startedAt
        launching = true
        ownsLauncher = true
    }

    static func mainTreeLauncher() -> URL? {
        RepoLocator.locate().map { $0.root.appendingPathComponent("simulator/interactive/launch.py") }
    }

    private func launcherExited(_ code: Int32) {
        watcher?.check()
        let p = launcher
        let mine = session.map { s in
            launcherPid.map { SessionHandle.matches(s, pid: $0, spawnedAt: spawnedAt ?? .distantPast) } ?? false
        } ?? false
        appendLog(.stdout, S.launcherExited(code))
        if !mine, let p {
            let lines = p.outputTail.filter { !$0.hasPrefix("$ ") }.suffix(12)
            if code == 4 {
                failureText = S.lockBusy
            } else if lines.contains(where: LogClassifier.isSyncRefusal) {
                failureText = S.syncRefused
            } else {
                failureText = S.launcherFailed
            }
            failureLines = Array(lines)
        }
        launching = false
        ownsLauncher = false
        stopping = false
        launcher = nil
        updateEmbedded()
        refreshLock()
    }

    public func stop() {
        guard running, !stopping else { return }
        stopping = true
        capture?.release(.stopped)
        stopEmbedded()
        let doc = current
        // the model lives as long as the app: the tasks below hold it strongly
        if let p = launcher {
            let ctl = doc?.ctl, qpid = doc?.qemu_pid
            stopTask = Task.detached {
                let r = p.stop(ctlPath: ctl, qemuPid: qpid, note: { s in
                    Task { @MainActor in self.appendLog(.stdout, S.stopPrefix + s) }
                })
                await MainActor.run {
                    self.appendLog(.stdout, S.stopPrefix + S.stopStageUsed(r.stage))
                }
            }
            return
        }
        // reattached: ctl stop, then SIGTERM to the launcher if it is still there after the powerdown window
        guard let doc, let ctl = SessionHandle.control(doc) else { stopping = false; return }
        let pid = doc.pid
        stopTask = Task.detached {
            let reply = try? ctl.stop()
            let end = Date().addingTimeInterval(90)
            while SessionFiles.pidAlive(pid) && Date() < end { try? await Task.sleep(nanoseconds: 250_000_000) }
            if SessionFiles.pidAlive(pid) { kill(pid, SIGTERM) }
            await MainActor.run {
                self.appendLog(.stdout, S.stopPrefix + (reply?.raw ?? S.ctlStopUnsent))
                self.stopping = false
                self.reattached = false
            }
        }
    }

    /// Stops and waits (app quit). Calls `done` on the main actor. Waits for the stop task itself (its
    /// escalation ends with SIGKILL and the leftover-QEMU check), not for a fixed time, so the app never exits
    /// before QEMU is gone; then a short grace for the launcher's exit callback.
    public func stopForQuit(done: @escaping @MainActor () -> Void) {
        guard running || profileRunning else { done(); return }
        capture?.release(.stopped)
        if running { stop() }
        if profileRunning { stopProfile() }
        let task = stopTask
        Task { @MainActor in
            await task?.value
            // the profile job's own escalation (SIGINT, SIGTERM, SIGKILL) is bounded; the callbacks follow it
            let end = Date().addingTimeInterval(Self.quitGraceSeconds)
            while (running || profileRunning) && Date() < end { try? await Task.sleep(nanoseconds: 250_000_000) }
            done()
        }
    }

    /// After the stop task: the launcher's exit callback, and a profile job's stop (ProfileJob.stop: SIGINT
    /// 90 s, SIGTERM 10 s, SIGKILL 5 s).
    static let quitGraceSeconds: TimeInterval = 120

    /// Quitting must wait for a session or a profile job.
    public var busy: Bool { running || profileRunning }

    public func setView(_ v: PreviewView) {
        guard let doc = current, doc.isFull, doc.phase == .ready, let ctl = SessionHandle.control(doc) else { return }
        Task.detached {
            let text: String
            do {
                let r = try ctl.view(v)
                text = r.ok ? S.viewDone(v, r.reply ?? "") : "\(S.viewFailed)：\(r.error ?? r.raw)"
            } catch {
                text = "\(S.viewFailed)：\(error)"
            }
            await MainActor.run { [weak self] in
                self?.message = text
                self?.watcher?.check()
            }
        }
    }

    /// A key tap through qmp-tools.sock (F1 视角/应用, R 回到起点), on the app's one tools connection.
    public func tap(_ qcode: String) {
        guard let ch = toolsChannel() else { return }
        let report: @Sendable (Error?) -> Void = { [weak self] e in
            guard let e else { return }
            Task { @MainActor in self?.message = "\(S.keyFailed)：\(e)" }
        }
        ch.send([.key(qcode: qcode, down: true)], done: report)
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.05) {
            ch.send([.key(qcode: qcode, down: false)], done: report)
        }
    }

    /// ⌃⌥ and a key: what the debugging mode calls instead of a hand or the headset's buttons (guest/debug.sh).
    public func chord(_ qcode: String) {
        guard let ch = toolsChannel() else { return }
        let report: @Sendable (Error?) -> Void = { [weak self] e in
            guard let e else { return }
            Task { @MainActor in self?.message = "\(S.keyFailed)：\(e)" }
        }
        let keys = ["ctrl", "alt", qcode]
        ch.send(keys.map { .key(qcode: $0, down: true) }, done: report)
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.05) {
            ch.send(keys.reversed().map { .key(qcode: $0, down: false) }, done: report)
        }
    }

    // MARK: embedded picture and capture

    /// Why the 画面 tab has no picture (nil: it can show one).
    public var embeddedUnavailable: String? {
        guard let d = current else { return options.display == .none ? S.screenIdleEmbedded : S.screenIdle }
        if d.display != SimDisplay.none.rawValue { return S.screenInQemuWindow }
        if d.phase != .ready { return S.screenNotReady }
        return nil
    }

    public var embedded: Bool { current?.display == SimDisplay.none.rawValue }
    public var canCapture: Bool { embedded && ready && frameImage != nil && !captured }
    /// Whether 释放键鼠 has something to do. Not in the debugging mode: there every press beside the picture has released
    /// before the button's action runs, one on the button too, and the action would capture again.
    public var canRelease: Bool { captured && !isDebug }

    private func makeCapture(hardware: Bool) -> CaptureController {
        CaptureController(hardware: hardware, sink: { [weak self] ev in
            self?.sendCaptured(ev)
        }, onChange: { [weak self] on in
            self?.captured = on
        })
    }

    /// Captured input to the guest. A release batch that still failed after the channel's retry may leave a
    /// key held in the guest: say so.
    private func sendCaptured(_ ev: [InputEvent]) {
        guard let ch = channel else { return }
        guard ToolsChannel.onlyReleases(ev) else {
            ch.send(ev)
            return
        }
        ch.send(ev, done: { [weak self] (e: Error?) in
            guard let e else { return }
            let text = "\(S.releaseFailed)：\(e)"
            Task { @MainActor in self?.message = text }
        })
    }

    /// The tools connection for the current ready session (one per session; QEMU serves one client).
    private func toolsChannel() -> ToolsChannel? {
        guard let d = current, d.phase == .ready, let p = d.qmp_tools else { return nil }
        if channelPath != p {
            channel?.close()
            channel = ToolsChannel(path: p)
            channelPath = p
        }
        return channel
    }

    /// Starts or stops the poller and releases the capture as the session and the 画面 tab change.
    private func updateEmbedded() {
        guard !previewOnly else { return }
        if !ready {
            capture?.release(.sessionLeftReady)
            stopEmbedded()
            return
        }
        let want = embedded && screenVisible
        if want && poller == nil, let ch = toolsChannel(), let d = current {
            let p = FramePoller(channel: ch, device: SessionHandle.screendumpDevice(d), scheduler: SessionHandle.pollScheduler(d),
                                onError: { [weak self] st in
                Task { @MainActor in self?.showFrameError(st) }
            }) { [weak self] img, st in
                Task { @MainActor in self?.showFrame(img, st) }
            }
            do {
                try p.start()
                poller = p
            } catch {
                message = "\(S.screenFailed)：\(error)"
            }
        } else if !want, let p = poller {
            p.stop()
            poller = nil
        }
    }

    private func showFrame(_ img: PPMImage, _ st: FrameStats) {
        guard poller != nil else { return }
        frameImage = img.cgImage
        frameStats = st
    }

    /// A failed screendump: the counts and the reason reach the caption (the last good frame stays, marked).
    private func showFrameError(_ st: FrameStats) {
        guard poller != nil else { return }
        frameStats = st
    }

    private func stopEmbedded() {
        poller?.stop()
        poller = nil
        channel?.close()
        channel = nil
        channelPath = nil
        frameImage = nil
        frameStats = nil
    }

    /// Click on the picture or 捕获键鼠. The capture starts only while this app is in front with its window key
    /// (CaptureController.mayBegin). A real click brings the app to the front first; a click that reaches the app
    /// in the background (automation) captures nothing and says so, rather than stealing the user's focus.
    public func beginCapture(window: NSWindow?) {
        guard embedded, ready, toolsChannel() != nil, let c = capture, !c.active else { return }
        let place: CaptureController.Place? = isDebug ? { [weak self] e in self?.picturePlace?(e) } : nil
        if !c.begin(window: window ?? NSApp.keyWindow, flags: Self.hostFlags(), place: place) { message = S.captureNeedsFront }
    }

    private static func hostFlags() -> UInt { UInt(CGEventSource.flagsState(.combinedSessionState).rawValue) }

    public func releaseCapture() { capture?.release(.button) }

    // MARK: 测一次性能

    public var profileRoot: URL? { repo?.interactiveOut.appendingPathComponent("profile") }

    public var canProfile: Bool { repo != nil && !useFake && !running && !profileRunning && !lockHeld }

    /// Why 「测一次性能」 is disabled (nil: it is enabled).
    public var profileDisabledReason: String? {
        if profileRunning { return nil }
        if repo == nil { return S.repoMissing }
        if useFake { return S.profileNoFake }
        if running { return S.profileSessionRunning }
        if lockHeld { return S.lockBusy }
        return nil
    }

    func refreshLock() {
        guard !previewOnly, let r = repo else { lockHeld = false; return }
        lockHeld = FileManager.default.fileExists(atPath: r.lockFile.path) && !SessionFiles.lockFree(r.lockFile)
    }

    private func loadLastProfile() {
        guard let root = profileRoot, let d = ProfileRuns.newest(in: root), let r = try? ProfileReport.load(dir: d) else { return }
        profileDir = d
        profileReport = r
        profileIsLast = true
    }

    public func runProfile() {
        guard canProfile, let repo, let root = profileRoot else { return }
        let link = profileLink
        let spec = ProfileJob.spec(repo: repo, link: link)
        profileLines = ["$ " + spec.commandLine]
        profileFailure = nil
        profileStopping = false
        let job = ProfileJob(spec: spec, link: link, profileDir: root, onLine: { [weak self] _, line in
            Task { @MainActor in self?.profileLine(line) }
        }, onExit: { [weak self] code in
            Task { @MainActor in self?.profileExited(code) }
        })
        do { try job.start() } catch {
            profileFailure = "\(S.cannotStart)：\(error)"
            return
        }
        profileJob = job
        profileRunning = true
        lockHeld = true
    }

    private func profileLine(_ line: String) {
        profileLines.append(line)
        if profileLines.count > 400 { profileLines.removeFirst(profileLines.count - 400) }
        appendLog(.stdout, S.profileLogPrefix + line)
    }

    private func profileExited(_ code: Int32) {
        let job = profileJob
        profileJob = nil
        profileRunning = false
        profileStopping = false
        profileLine(S.profileExited(code))
        if code == 0, let (d, r) = job?.report() {
            profileDir = d
            profileReport = r
            profileIsLast = false
        } else {
            profileFailure = code == 4 ? S.lockBusy : (code == 0 ? S.profileNoReport : S.profileFailedCode(code))
        }
        refreshLock()
    }

    public func stopProfile() {
        guard let job = profileJob, !profileStopping else { return }
        profileStopping = true
        Task.detached {
            job.stop(note: { s in Task { @MainActor in self.profileLine(s) } })
        }
    }

    /// Brings QEMU's own window to the front (the 「QEMU 窗口」 display).
    public func activateQemu() {
        guard let q = current?.qemu_pid, let app = NSRunningApplication(processIdentifier: q) else { return }
        app.activate(options: [.activateAllWindows])
    }

    public var canActivateQemu: Bool {
        guard let d = current, d.display == "cocoa", let q = d.qemu_pid else { return false }
        return NSRunningApplication(processIdentifier: q) != nil
    }

    public func open(_ path: String?) {
        guard let path else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: path))
    }
}
