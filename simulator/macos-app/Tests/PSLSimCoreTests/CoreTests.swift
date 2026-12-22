import Foundation
import Testing
@testable import PSLSimCore

@Suite struct PPMTests {
    func p6(_ header: String, _ pixels: [UInt8]) -> Data { Data(header.utf8) + Data(pixels) }

    @Test func plainAndComments() throws {
        let img = try PPMImage(data: p6("P6\n2 1\n255\n", [255, 0, 0, 0, 0, 255]))
        #expect(img.width == 2 && img.height == 1)
        #expect(img.pixel(0, 0) == (255, 0, 0) && img.pixel(1, 0) == (0, 0, 255))
        let c = try PPMImage(data: p6("P6 # made by a test\n# another\n 2\t1 # w h\n255\n", [1, 2, 3, 4, 5, 6]))
        #expect(c.pixel(1, 0) == (4, 5, 6))
        #expect(c.cgImage?.width == 2)
        #expect(c.lumaVariance() > 0)
        #expect(try PPMImage(data: p6("P6\n2 2\n255\n", [UInt8](repeating: 9, count: 12))).lumaVariance() == 0)
    }

    @Test func oddSizesAndMaxval() throws {
        let w = 3, h = 5
        let px = (0..<(w * h * 3)).map { UInt8($0 % 256) }
        let img = try PPMImage(data: p6("P6\n\(w) \(h)\n255\n", px) + Data([0xAA, 0xBB]))    // trailing bytes ignored
        #expect(img.width == 3 && img.height == 5 && img.rgb.count == 45 && img.cgImage?.height == 5)
        let m = try PPMImage(data: p6("P6\n1 1\n15\n", [15, 0, 7]))
        #expect(m.pixel(0, 0) == (255, 0, 119))
    }

    @Test func rejected() {
        #expect(throws: PPMError.notP6) { try PPMImage(data: Data("P3\n1 1\n255\n0 0 0".utf8)) }
        #expect(throws: PPMError.truncated(want: 12, have: 11)) { try PPMImage(data: p6("P6\n2 2\n255\n", [UInt8](repeating: 0, count: 11))) }
        #expect(throws: PPMError.unsupportedMaxval(65535)) { try PPMImage(data: p6("P6\n1 1\n65535\n", [0, 0, 0, 0, 0, 0])) }
        #expect(throws: PPMError.self) { try PPMImage(data: Data("P6\n2\n".utf8)) }
        #expect(throws: PPMError.self) { try PPMImage(data: Data("P6\n0 1\n255\n".utf8)) }
        #expect(throws: PPMError.self) { try PPMImage(data: Data()) }
    }
}

@Suite struct ControlClientTests {
    @Test func roundTrip() throws {
        let path = TestPaths.tempDir("ctl").appendingPathComponent("ctl.sock").path
        let srv = try LineServer(path: path) { send, line in
            guard let line else { return }
            if line.contains("\"view\"") {
                send(#"{"ok": true, "op": "view", "view": "left", "reply": "ok view=left"}"#)
            } else if line.contains("\"ping\"") {
                send(#"{"ok": true, "op": "ping", "pid": 42, "phase": "booting"}"#)
            } else {
                send(#"{"ok": false, "op": null, "code": "bad_request", "error": "看不懂的请求：要一行 JSON，带 op"}"#)
            }
        }
        defer { srv.stop() }
        let c = ControlClient(path: path, timeout: 3)
        let p = try c.ping()
        #expect(p.ok && p.pid == 42 && p.phase == "booting")
        let v = try c.view(.left)
        #expect(v.ok && v.reply == "ok view=left")
        let b = try c.send(rawLine: "garbage")
        #expect(!b.ok && b.code == "bad_request" && b.op == nil)
        #expect(srv.lines == [#"{"op": "ping"}"#, #"{"op": "view", "view": "left"}"#, "garbage"])
    }

    @Test func noServer() {
        let c = ControlClient(path: "/tmp/psl-no-such-\(getpid()).sock", timeout: 1)
        #expect(throws: SocketError.self) { try c.ping() }
    }
}

@Suite struct LogClassifierTests {
    @Test func kinds() {
        #expect(LogClassifier.classify("[12:00:01] 错误: 找不到 QEMU", stream: .stdout) == .error)
        #expect(LogClassifier.classify("[12:00:01] 客体 +  3.2s  reached vivian at 3.1s", stream: .stdout) == .guest)
        #expect(LogClassifier.classify("[12:00:01] 客体 + 60.0s  timeout windows (600s)", stream: .stdout) == .warning)
        #expect(LogClassifier.classify("[状态] 模式 view 头 0,1.62,0.6", stream: .stdout) == .status)
        #expect(LogClassifier.classify("[预览] ok view=left", stream: .stdout) == .model)
        #expect(LogClassifier.classify("[面板] 面板无输出：x", stream: .stdout) == .warning)
        #expect(LogClassifier.classify("Traceback (most recent call last):", stream: .stderr) == .error)
        #expect(LogClassifier.classify("[12:00:01] 就绪：启动用时 15.0 秒", stream: .stdout) == .info)
        // the build of the desktop in the debugging mode: the compiler, the linker, what the launcher says after it
        for l in ["/desktop/src/psl-shell/panels.c:12:3: error: 'x' undeclared (first use in this function)",
                  "/desktop/src/psl-shell/panels.c:12:7: error: unused variable 'x' [-Werror=unused-variable]",
                  "/desktop/src/psl-shell/panels.c:3:10: fatal error: nosuch.h: No such file or directory",
                  "/usr/bin/ld: /desktop/src/psl-shell/panels.c:12:(.text+0x5): undefined reference to `g'",
                  "collect2: error: ld returned 1 exit status", "[12:00:01] 没有构建成：桌面还是原来的，改好以后会再构建"] {
            #expect(LogClassifier.classify(l, stream: .stderr) == .error, "\(l)")
        }
        for l in ["/desktop/src/psl-shell/panels.c: In function 'f':", "/desktop/src/psl-shell/panels.c:9:3: note: declared here",
                  "[12:00:01] 源码改了（src/psl-shell/error.c），重新构建", "[12:00:01] psl-spaced: ready, 0 errors"] {
            #expect(LogClassifier.classify(l, stream: .stdout) == .info, "\(l)")
        }
        #expect(LogClassifier.isSyncRefusal("构建副本有独立修改，已停止，请先比对 /W/x"))
        #expect(!LogClassifier.isSyncRefusal("[12:00:01] 就绪"))
    }
}

@Suite struct RepoLocatorTests {
    @Test func findsCheckoutAndSourcesJSON() throws {
        let base = TestPaths.tempDir("repo")
        defer { try? FileManager.default.removeItem(at: base) }
        let root = base.appendingPathComponent("checkout")
        for d in ["tools", "simulator/interactive"] {
            try FileManager.default.createDirectory(at: root.appendingPathComponent(d), withIntermediateDirectories: true)
        }
        FileManager.default.createFile(atPath: root.appendingPathComponent("tools/workspace.py").path, contents: Data())
        FileManager.default.createFile(atPath: root.appendingPathComponent("simulator/interactive/launch.py").path, contents: Data())
        let build = base.appendingPathComponent("build")
        let exeDir = build.appendingPathComponent("work/simulator/out/macos-app/PSLSim.app/Contents/MacOS")
        try FileManager.default.createDirectory(at: exeDir, withIntermediateDirectories: true)
        try JSONSerialization.data(withJSONObject: ["root": root.path, "files": [:]]).write(to: build.appendingPathComponent(".sources.json"))
        let nowhere = URL(fileURLWithPath: "/")
        // the executable inside WORK finds the checkout through BUILD/.sources.json
        let r = RepoLocator.locate(explicit: nil, userSetting: nil, bundle: Bundle(for: BundleToken.self),
                                   executable: exeDir.appendingPathComponent("PSLSim"), env: [:], cwd: nowhere)
        #expect(r?.root.path == root.standardizedFileURL.path && r?.source == ".sources.json")
        #expect(r?.work.path == build.appendingPathComponent("work").path)
        // explicit beats everything; the default WORK is the sibling build dir; PSL_BUILD_DIR moves it
        let e = RepoLocator.locate(explicit: root.path, userSetting: nil, executable: nil, env: [:], cwd: nowhere)
        #expect(e?.source == "--repo" && e?.work.path == base.appendingPathComponent("pico-space-linux-build.nosync/work").path)
        let b = RepoLocator.locate(explicit: root.path, userSetting: nil, executable: nil, env: ["PSL_BUILD_DIR": "/x/b"], cwd: nowhere)
        #expect(b?.work.path == "/x/b/work")
        // the environment and the current directory
        #expect(RepoLocator.locate(explicit: nil, userSetting: nil, executable: nil, env: ["PSL_REPO": root.path], cwd: nowhere)?.source == "PSL_REPO")
        #expect(RepoLocator.locate(explicit: nil, userSetting: nil, executable: nil, env: [:],
                                   cwd: root.appendingPathComponent("simulator/interactive"))?.source == "当前目录")
        #expect(RepoLocator.locate(explicit: nil, userSetting: nil, executable: nil, env: [:], cwd: nowhere) == nil)
        // a user setting that is not a checkout falls through
        #expect(RepoLocator.locate(explicit: nil, userSetting: "/nonexistent", executable: nil, env: ["PSL_REPO": root.path], cwd: nowhere)?.source == "PSL_REPO")
    }
}

final class BundleToken {}
