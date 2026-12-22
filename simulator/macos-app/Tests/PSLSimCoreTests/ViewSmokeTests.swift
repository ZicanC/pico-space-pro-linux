import AppKit
import Foundation
import PSLSimCore
@testable import PSLSimUI
import SwiftUI
import Testing

/// Every main view renders against a fake model to a non-empty image (ImageRenderer; "renders without crashing",
/// not a pixel snapshot), and the app's model runs end to end against --fake.
@MainActor
@Suite(.serialized) struct ViewSmokeTests {
    func fixtureModel(full: Bool = true, failure: Bool = false) throws -> SessionModel {
        var s = try SessionFiles.decodeSession(TestPaths.fixture("session.json"))
        let l = try SessionFiles.decodeLive(TestPaths.fixture("live.json"))
        if !full { s.mode = "fast"; s.link = nil }
        s.errors += [SessionError(t: 2, kind: .qemuExit, text: "QEMU 自己退出了（退出码 1）", file: "/tmp/qemu.out"),
                     SessionError(t: 3, kind: .guestTimeout, text: "客体等「windows」超时", file: "/tmp/diag-windows.txt")]
        var o = LaunchOptions()
        o.mode = full ? .full : .fast
        return SessionModel(preview: s, live: l, logs: ["[12:00:00] 错误: x", "[12:00:01] 客体 +  1.0s  reached vivian", "[状态] 模式 view"],
                            options: o, failure: failure ? (S.syncRefused, ["构建副本有独立修改，已停止，请先比对 /W/x"]) : nil)
    }

    func render<V: View>(_ v: V, _ name: String) {
        let r = ImageRenderer(content: v.frame(width: 900, height: 600))
        r.scale = 1
        let img = r.cgImage
        #expect(img != nil, "\(name)")
        #expect((img?.width ?? 0) > 0 && (img?.height ?? 0) > 0, "\(name)")
    }

    @Test func everyViewRenders() throws {
        for (full, failure) in [(true, false), (false, true)] {
            let m = try fixtureModel(full: full, failure: failure)
            render(StatusView(model: m), "StatusView")
            render(PerformanceView(model: m), "PerformanceView")
            render(DesktopPanel(model: m), "DesktopPanel")
            render(ErrorsView(model: m), "ErrorsView")
            render(LogView(model: m), "LogView")
            render(PreviewControls(model: m), "PreviewControls")
            render(ConfigSidebar(model: m), "ConfigSidebar")
            render(ContentView(model: m), "ContentView")
        }
        var s = try SessionFiles.decodeSession(TestPaths.fixture("session.json"))
        s.mode = "debug"
        s.link = nil
        s.errors = [SessionError(t: 9, kind: .desktopBuild, text: "改过的源码没有构建成", file: nil)]
        var o = LaunchOptions()
        o.setMode(.debug)
        let d = SessionModel(preview: s, live: try SessionFiles.decodeLive(TestPaths.fixture("live.json")), options: o)
        #expect(d.isDebug)
        render(ContentView(model: d), "ContentView (debug)")
        render(DesktopPanel(model: d), "DesktopPanel (debug)")
        render(ConfigSidebar(model: d), "ConfigSidebar (debug)")
        render(StatusView(model: d), "StatusView (debug)")
        render(PerformanceView(model: d), "PerformanceView (debug)")
        render(ErrorsView(model: d), "ErrorsView (debug)")
        let empty = SessionModel(preview: nil, live: nil)
        render(ContentView(model: empty), "ContentView (idle)")
        render(PerformanceView(model: empty), "PerformanceView (idle)")
    }

    @Test func embeddedAndProfileRender() throws {
        // 画面 in a QEMU-window session (a hint), then an embedded session with a frame, captured
        let m = try fixtureModel()
        render(EmbeddedScreen(model: m), "EmbeddedScreen (cocoa)")
        var s = try SessionFiles.decodeSession(TestPaths.fixture("session.json"))
        s.display = "none"
        let e = SessionModel(preview: s, live: try SessionFiles.decodeLive(TestPaths.fixture("live.json")))
        let w = 64, h = 36
        let px = (0..<(w * h)).flatMap { i -> [UInt8] in [UInt8(i % 256), UInt8((i / w) * 7 % 256), 90] }
        let frame = try PPMImage(data: Data("P6\n\(w) \(h)\n255\n".utf8) + Data(px))
        var st = FrameStats()
        st.frames = 12; st.lastCostMs = 9.1; st.meanCostMs = 8.7; st.periodMs = 100; st.duty = 0.087; st.fps = 9.9
        st.width = w; st.height = h
        let rep = try ProfileReport.decode(TestPaths.fixture("profile-report.json"))
        e.setPreview(frame: frame, stats: st, captured: true, profile: rep, profileDir: URL(fileURLWithPath: "/tmp/p"))
        #expect(e.embedded && e.embeddedUnavailable == nil && e.frameImage?.width == w && e.captured)
        render(EmbeddedScreen(model: e), "EmbeddedScreen (embedded)")
        render(ContentView(model: e), "ContentView (embedded)")
        render(PerformanceView(model: e), "PerformanceView (profile report)")
        render(ProfileReportView(report: rep, dir: nil, isLast: true, open: { _ in }), "ProfileReportView")
        render(ProfileReportView(report: try ProfileReport.decode(Data("{}".utf8)), dir: nil, isLast: false, open: { _ in }),
               "ProfileReportView (empty)")
    }

    @Test func previewModelState() throws {
        let m = try fixtureModel()
        #expect(m.current != nil && m.ready && m.isFull)
        #expect(m.errors.count == 3)
        #expect(m.logs.map(\.kind) == [.error, .guest, .status])
        #expect(m.history.count == 1)
        #expect(m.phaseText == S.phase(.ready))
    }

    /// The model's own start → ready → view → F1 → stop path against the stand-in.
    @Test(.enabled(if: TestPaths.hasPython)) func appModelAgainstFake() async throws {
        let suite = "pslsim-tests-\(getpid())"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let fakeDir = TestPaths.tempDir("app-fake")
        defer { try? FileManager.default.removeItem(at: fakeDir) }
        let repo = RepoLocation(root: TestPaths.tree, work: TestPaths.tree, source: "test")
        let m = SessionModel(repo: repo, defaults: defaults, fakeDir: fakeDir)
        m.useFake = true
        m.options.mode = .full
        m.options.size = "640x360"
        m.start()
        #expect(m.running)
        func until(_ s: Double, _ cond: () -> Bool) async throws -> Bool {
            let end = Date().addingTimeInterval(s)
            while !cond() && Date() < end { try await Task.sleep(nanoseconds: 50_000_000) }
            return cond()
        }
        #expect(try await until(20) { m.ready })
        #expect(m.current?.fake == true)
        m.setView(.left)
        #expect(try await until(5) { m.currentLive?.model?.view == "left" })
        let before = m.currentLive?.input.mode
        m.tap("f1")
        #expect(try await until(5) { m.currentLive?.input.mode != before })
        m.tap("f1")
        #expect(try await until(5) { m.currentLive?.input.mode == before })
        #expect(m.currentLive?.input.points == "controller")
        m.tap("f2")
        #expect(try await until(5) { m.currentLive?.input.points == "hand" })
        #expect(m.current?.desktop == m.options.desktop.rawValue)
        m.stop()
        #expect(try await until(20) { !m.running })
        #expect(m.session?.phase == .stopped && m.session?.exit_code == 0)
        #expect(m.failureText == nil)
        #expect(m.logs.contains { $0.text.contains("启动器退出，退出码 0") })
    }
}
