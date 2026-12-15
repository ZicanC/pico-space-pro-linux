import Foundation
import Testing
@testable import PSLSimCore

/// QMPClient against an in-process fake QEMU: the wire text matches launch.py's Qmp byte for byte, events are
/// skipped, and nothing qom-* can be sent.
@Suite struct QMPClientTests {
    /// What launch.py's Qmp writes for the same calls (its write side captured, no socket).
    static let pythonWire = """
    import io, sys
    sys.path.insert(0, sys.argv[1])
    import launch as L
    q = L.Qmp.__new__(L.Qmp)
    buf = io.BytesIO()
    class F:
        def write(self, b): buf.write(b)
        def flush(self): pass
    q.f = F()
    q._read = lambda: {"return": {}}
    q.cmd("qmp_capabilities")
    q.key("f1", True); q.key("f1", False); q.rel(150, 0); q.rel(0, -20); q.rel(3, 4)
    q.button("left", True); q.button("left", False)
    q.cmd("screendump", filename="/tmp/p s\\u00e9.ppm", device="vivian"); q.cmd("screendump", filename="/tmp/y.ppm")
    sys.stdout.write(buf.getvalue().decode())
    """

    static let expected = [
        #"{"execute": "qmp_capabilities"}"#,
        #"{"execute": "input-send-event", "arguments": {"events": [{"type": "key", "data": {"down": true, "key": {"type": "qcode", "data": "f1"}}}]}}"#,
        #"{"execute": "input-send-event", "arguments": {"events": [{"type": "key", "data": {"down": false, "key": {"type": "qcode", "data": "f1"}}}]}}"#,
        #"{"execute": "input-send-event", "arguments": {"events": [{"type": "rel", "data": {"axis": "x", "value": 150}}]}}"#,
        #"{"execute": "input-send-event", "arguments": {"events": [{"type": "rel", "data": {"axis": "y", "value": -20}}]}}"#,
        #"{"execute": "input-send-event", "arguments": {"events": [{"type": "rel", "data": {"axis": "x", "value": 3}}, {"type": "rel", "data": {"axis": "y", "value": 4}}]}}"#,
        #"{"execute": "input-send-event", "arguments": {"events": [{"type": "btn", "data": {"down": true, "button": "left"}}]}}"#,
        #"{"execute": "input-send-event", "arguments": {"events": [{"type": "btn", "data": {"down": false, "button": "left"}}]}}"#,
        #"{"execute": "screendump", "arguments": {"filename": "/tmp/p s\u00e9.ppm", "device": "vivian"}}"#,
        #"{"execute": "screendump", "arguments": {"filename": "/tmp/y.ppm"}}"#,
    ]

    /// A fake QEMU: greeting, an event before each reply (clients must skip it), {"return": {}}.
    func fakeQemu() throws -> LineServer {
        let path = TestPaths.tempDir("qmp").appendingPathComponent("q.sock").path
        return try LineServer(path: path) { send, line in
            guard let line else {
                send(#"{"QMP": {"version": {"qemu": {"major": 11, "minor": 1, "micro": 4}}, "capabilities": ["oob"]}}"#)
                return
            }
            send(#"{"event": "RESUME", "data": {}, "timestamp": {"seconds": 1, "microseconds": 2}}"#)
            if line.contains("\"nope\"") {
                send(#"{"error": {"class": "DeviceNotFound", "desc": "Device 'nope' not found"}}"#)
            } else {
                send(#"{"return": {}}"#)
            }
        }
    }

    func drive(_ q: QMPClient) throws {
        try q.key("f1", down: true)
        try q.key("f1", down: false)
        try q.rel(dx: 150)
        try q.rel(dy: -20)
        try q.rel(dx: 3, dy: 4)
        try q.button("left", down: true)
        try q.button("left", down: false)
        try q.screendump(to: "/tmp/p s\u{e9}.ppm", device: "vivian")
        try q.screendump(to: "/tmp/y.ppm")
    }

    @Test func wireTextMatchesTable() throws {
        let srv = try fakeQemu()
        defer { srv.stop() }
        let q = try QMPClient(path: srv.path)
        try drive(q)
        q.close()
        #expect(q.sent == Self.expected)
        #expect(q.skippedEvents == Self.expected.count)
        // and what reached the server is the same text
        #expect(srv.lines == Self.expected)
    }

    @Test(.enabled(if: TestPaths.hasPython)) func wireTextMatchesLaunchPy() throws {
        let (code, out) = try runPython(Self.pythonWire)
        #expect(code == 0)
        let py = out.split(separator: "\n").map(String.init)
        let srv = try fakeQemu()
        defer { srv.stop() }
        let q = try QMPClient(path: srv.path)
        try drive(q)
        q.close()
        #expect(q.sent == py)
    }

    @Test func errorsAreReported() throws {
        let srv = try fakeQemu()
        defer { srv.stop() }
        let q = try QMPClient(path: srv.path)
        #expect(throws: QMPError.self) { try q.screendump(to: "/tmp/z.ppm", device: "nope") }
        q.close()
    }

    @Test func neverSendsQom() throws {
        // nothing in the client's API reaches qom-*; every request it can build is one of three commands
        let srv = try fakeQemu()
        defer { srv.stop() }
        let q = try QMPClient(path: srv.path)
        try drive(q)
        try q.tap("r", hold: 0)
        try q.send(events: [.key(qcode: "w", down: true), .key(qcode: "w", down: false)])
        q.close()
        let names = Set(srv.lines.compactMap { try? JSONValue.parse($0)["execute"]?.string })
        #expect(names.isSubset(of: ["qmp_capabilities", "input-send-event", "screendump"]))
        #expect(!srv.lines.contains { $0.contains("qom-") })
        // and the source has no other command name in it
        let src = try String(contentsOf: TestPaths.package.appendingPathComponent("Sources/PSLSimCore/QMPClient.swift"), encoding: .utf8)
        let executes = src.components(separatedBy: "execute(\"").dropFirst().map { $0.prefix(while: { $0 != "\"" }) }
        #expect(Set(executes.map(String.init)) == ["qmp_capabilities", "input-send-event", "screendump"])
    }

    @Test func pythonJSONText() throws {
        #expect(JSONValue.object([("a", 1), ("b", .array([true, .null, .double(0.5)])), ("c", "x\"\n\u{e9}\u{1F600}")]).pythonText
                == #"{"a": 1, "b": [true, null, 0.5], "c": "x\"\n\u00e9\ud83d\ude00"}"#)
        #expect(JSONValue.pythonFloat(1.0) == "1.0" && JSONValue.pythonFloat(1e16) == "1e+16" && JSONValue.pythonFloat(1e-05) == "1e-05")
    }
}
