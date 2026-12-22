import Foundation
import Testing
@testable import PSLSimCore

/// LaunchOptions mirrors launch.py: the same choices, defaults and size rules, and an argv its parser accepts.
@Suite struct LaunchOptionsTests {
    /// launch.py's `start` parser and SIZE_LIMITS, dumped as JSON (main() is run up to parse_args).
    static let dumpParser = """
    import argparse, json, sys
    sys.path.insert(0, sys.argv[1])
    import launch as L
    cap = {}
    def grab(self, args=None, namespace=None):
        cap["p"] = self
        raise SystemExit(0)
    argparse.ArgumentParser.parse_args = grab
    try:
        L.main()
    except SystemExit:
        pass
    sub = [a for a in cap["p"]._actions if isinstance(a, argparse._SubParsersAction)][0]
    start = sub.choices["start"]
    opts = {a.option_strings[0]: {"default": a.default, "choices": sorted(a.choices) if a.choices else None}
            for a in start._actions if a.option_strings and a.option_strings[0] != "-h"}
    out = {"start": opts, "size_limits": {k: list(v) for k, v in L.SIZE_LIMITS.items()}, "views": list(L.VIEWS),
           "desktops": [a.const for a in start._actions if a.dest == "desktop"]}
    if len(sys.argv) > 2:
        ns = argparse.ArgumentParser.parse_known_args(start, json.loads(sys.argv[2]))[0]
        out["parsed"] = {k: v for k, v in vars(ns).items()}
    print(json.dumps(out))
    """

    func python(_ argv: [String]? = nil) throws -> [String: Any] {
        let extra = try argv.map { [String(decoding: try JSONSerialization.data(withJSONObject: $0), as: UTF8.self)] } ?? []
        let (code, out) = try runPython(Self.dumpParser, args: extra)
        #expect(code == 0)
        return try JSONSerialization.jsonObject(with: Data(out.utf8)) as! [String: Any]
    }

    @Test(.enabled(if: TestPaths.hasPython)) func tablesEqualPython() throws {
        let py = try python()
        let start = py["start"] as! [String: [String: Any]]
        #expect(start["--mode"]?["choices"] as? [String] == SimMode.allCases.map(\.rawValue).sorted())
        #expect(start["--link"]?["choices"] as? [String] == SimLink.allCases.map(\.rawValue).sorted())
        #expect(start["--accel"]?["choices"] as? [String] == SimAccel.allCases.map(\.rawValue).sorted())
        #expect(start["--display"]?["choices"] as? [String] == SimDisplay.allCases.map(\.rawValue).sorted())
        let d = LaunchOptions()
        #expect(start["--mode"]?["default"] as? String == d.mode.rawValue)
        #expect(start["--link"]?["default"] as? String == d.link.rawValue)
        #expect(start["--accel"]?["default"] as? String == d.accel.rawValue)
        #expect(start["--display"]?["default"] as? String == d.display.rawValue)
        #expect((py["desktops"] as? [String])?.sorted() == SimDesktop.allCases.map(\.rawValue).sorted())
        #expect(start["--shell"]?["default"] as? String == d.desktop.rawValue)
        #expect(start["--classic"]?["default"] as? String == d.desktop.rawValue)
        #expect(start["--size"]?["default"] as? String == d.size)
        #expect(start["--smp"]?["default"] as? Int == d.smp)
        #expect(start["--mem"]?["default"] as? Int == d.mem)
        #expect((start["--ready-timeout"]?["default"] as? NSNumber)?.intValue == d.readyTimeout)
        let lim = py["size_limits"] as! [String: [Int]]
        for m in SimMode.allCases {
            let r = LaunchOptions.sizeLimits[m]!
            #expect(lim[m.rawValue] == [r.lowerBound, r.upperBound])
        }
        #expect(py["views"] as? [String] == PreviewView.allCases.map(\.rawValue))
        // every option the app passes exists in the parser
        for flag in ["--gui", "--fake", "--out", "--no-tap", "--frame-dump", "--frame-hash"] { #expect(start[flag] != nil, "\(flag)") }
    }

    @Test(.enabled(if: TestPaths.hasPython)) func argvParsesInPython() throws {
        var o = LaunchOptions()
        o.mode = .full
        o.link = .mr
        o.accel = .tcg
        o.size = "1776x1920"
        o.smp = 4
        o.mem = 8192
        o.readyTimeout = 300
        o.display = .none
        let a = o.startArgs()
        #expect(a.first == "start")
        let parsed = try python(Array(a.dropFirst()))["parsed"] as! [String: Any]
        #expect(parsed["gui"] as? Bool == true)
        #expect(parsed["mode"] as? String == "full" && parsed["link"] as? String == "mr" && parsed["accel"] as? String == "tcg")
        #expect(parsed["size"] as? String == "1776x1920" && parsed["smp"] as? Int == 4 && parsed["mem"] as? Int == 8192)
        #expect((parsed["ready_timeout"] as? NSNumber)?.intValue == 300 && parsed["display"] as? String == "none")
        #expect(parsed["no_tap"] as? Bool == false)
        for k in SimDesktop.allCases {
            o.desktop = k
            #expect(try python(Array(o.startArgs().dropFirst()))["parsed"].flatMap { ($0 as? [String: Any])?["desktop"] as? String } == k.rawValue)
            #expect(o.fakeArgs(out: "/tmp/x").last == "--" + k.rawValue)
        }
        // no-tap only with full + bypass; link/accel left out in fast mode
        o.link = .bypass
        o.noTap = true
        #expect(o.startArgs().contains("--no-tap"))
        o.link = .dpu
        #expect(!o.startArgs().contains("--no-tap"))
        o.mode = .fast
        #expect(!o.startArgs().contains("--link") && !o.startArgs().contains("--accel"))
        let fake = o.fakeArgs(out: "/tmp/x")
        #expect(Array(fake.prefix(5)) == ["start", "--gui", "--fake", "--out", "/tmp/x"])
        let pf = try python(Array(fake.dropFirst()))["parsed"] as! [String: Any]
        #expect(pf["fake"] as? Bool == true && pf["out"] as? String == "/tmp/x")
    }

    /// What an earlier version of the app has saved lacks the newer options: nothing of the rest is lost.
    @Test func savedOptionsOfAnEarlierVersion() throws {
        var o = LaunchOptions()
        o.mode = .full
        o.link = .mr
        o.smp = 8
        o.desktop = .classic
        let data = try JSONEncoder().encode(o)
        #expect(try JSONDecoder().decode(LaunchOptions.self, from: data) == o)
        var saved = try JSONSerialization.jsonObject(with: data) as! [String: Any]
        saved["desktop"] = nil
        o.desktop = LaunchOptions().desktop
        #expect(try JSONDecoder().decode(LaunchOptions.self, from: JSONSerialization.data(withJSONObject: saved)) == o)
        saved["mode"] = "sideways"
        #expect(throws: (any Error).self) { try JSONDecoder().decode(LaunchOptions.self, from: JSONSerialization.data(withJSONObject: saved)) }
    }

    static let sizeCases: [(SimMode, String)] = [
        (.fast, "1280x720"), (.fast, "320x320"), (.fast, "319x720"), (.fast, "4096x4096"), (.fast, "4097x720"),
        (.fast, "12x34x"), (.fast, "abc"), (.fast, ""), (.fast, "1280X720"), (.fast, " 1280x720"), (.fast, "0x0"),
        (.fast, "99999999999999999999999x720"), (.fast, "1281x721"), (.full, "1281x721"), (.full, "65x64"),
        (.full, "64x64"), (.full, "63x64"), (.full, "5000x720"), (.full, "4095x4096"), (.full, "640x360"),
        (.full, "-640x360"), (.full, "640x"),
    ]

    @Test func sizeRulesHandTable() {
        #expect((try? LaunchOptions.checkSize(mode: .full, size: "1281x721"))?.size == "1280x721")
        #expect((try? LaunchOptions.checkSize(mode: .full, size: "1281x721"))?.note != nil)
        #expect((try? LaunchOptions.checkSize(mode: .fast, size: "1281x721"))?.size == "1281x721")
        #expect(throws: OptionError.self) { try LaunchOptions.checkSize(mode: .full, size: "5000x720") }
        #expect(throws: OptionError.self) { try LaunchOptions.checkSize(mode: .fast, size: "12x34x") }
        #expect(throws: OptionError.self) { try LaunchOptions.checkSize(mode: .fast, size: "200x200") }
        var o = LaunchOptions()
        o.size = "100x100"
        #expect(throws: OptionError.self) { try o.validated() }
        o.mode = .full
        #expect((try? o.validated())?.size == "100x100")
    }

    @Test(.enabled(if: TestPaths.hasPython)) func sizeRulesEqualPython() throws {
        let script = """
        import json, sys, io, contextlib
        sys.path.insert(0, sys.argv[1])
        import launch as L
        out = []
        for mode, size in json.loads(sys.argv[2]):
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    out.append(L.check_size(mode, size))
            except SystemExit:
                out.append(None)
        print(json.dumps(out))
        """
        let arg = String(decoding: try JSONSerialization.data(withJSONObject: Self.sizeCases.map { [$0.0.rawValue, $0.1] }), as: UTF8.self)
        let (code, out) = try runPython(script, args: [arg])
        #expect(code == 0)
        let py = try JSONSerialization.jsonObject(with: Data(out.utf8)) as! [Any]
        for (i, c) in Self.sizeCases.enumerated() {
            let swift = try? LaunchOptions.checkSize(mode: c.0, size: c.1).size
            #expect(swift == (py[i] as? String), "\(c.0) \(c.1)")
        }
    }
}
