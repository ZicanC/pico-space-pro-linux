import Foundation
@testable import PSLSimCore

/// Paths shared by the tests. The package sits at <tree>/simulator/macos-app in both the checkout and the build
/// copy (WORK), and both have simulator/interactive/launch.py and devtools/tests/fixtures/sim-gui next to it.
enum TestPaths {
    static let package = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    static let tree = package.deletingLastPathComponent().deletingLastPathComponent()
    static let launcher = tree.appendingPathComponent("simulator/interactive/launch.py")
    static let interactive = tree.appendingPathComponent("simulator/interactive")
    static let fixtures = tree.appendingPathComponent("devtools/tests/fixtures/sim-gui")
    /// The command line tool: swift test builds it next to the test bundle.
    static let tool = Bundle(for: LineServer.self).bundleURL.deletingLastPathComponent().appendingPathComponent("pslsim")
    static let python = ProcessInfo.processInfo.environment["PSL_TEST_PYTHON"] ?? "/usr/bin/python3"
    static var hasPython: Bool { FileManager.default.isExecutableFile(atPath: python) && FileManager.default.fileExists(atPath: launcher.path) }

    static func fixture(_ name: String) throws -> Data { try Data(contentsOf: fixtures.appendingPathComponent(name)) }

    /// A fresh, short temp dir (socket paths must stay under 104 bytes).
    static func tempDir(_ tag: String) -> URL {
        let d = URL(fileURLWithPath: "/tmp").resolvingSymlinksInPath()
            .appendingPathComponent("psl-t-\(tag)-\(getpid())-\(UInt32.random(in: 0...UInt32.max))")
        try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
        return d
    }
}

/// Runs a Python snippet with launch.py importable; returns (exit code, stdout).
func runPython(_ script: String, args: [String] = []) throws -> (Int32, String) {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: TestPaths.python)
    p.arguments = ["-B", "-c", script, TestPaths.interactive.path] + args
    let out = Pipe(), err = Pipe()
    p.standardOutput = out
    p.standardError = err
    try p.run()
    let d = out.fileHandleForReading.readDataToEndOfFile()
    _ = err.fileHandleForReading.readDataToEndOfFile()
    p.waitUntilExit()
    return (p.terminationStatus, String(decoding: d, as: UTF8.self))
}

/// A tiny AF_UNIX line server on a background thread: for each connection it calls `handler` with a writer
/// and each received line. Used as a fake QEMU QMP and a fake ctl.sock.
final class LineServer: @unchecked Sendable {
    let path: String
    private let lock = NSLock()
    private var stopped = false
    private var _lines: [String] = []
    var lines: [String] { lock.withLock { _lines } }

    typealias Handler = @Sendable (_ send: (String) -> Void, _ line: String?) -> Void

    init(path: String, handler: @escaping Handler) throws {
        self.path = path
        unlink(path)
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
        withUnsafeMutableBytes(of: &addr.sun_path) { raw in raw.copyBytes(from: bytes); raw[bytes.count] = 0 }
        let rc = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        guard rc == 0, listen(fd, 4) == 0 else { throw SocketError.io("bind", errno) }
        let t = Thread { [weak self] in
            // Only this thread closes the socket: closed by stop(), its number may be another test's by the next accept, which
            // then answers there.
            defer { close(fd) }
            while true {
                var p = pollfd(fd: fd, events: Int16(POLLIN), revents: 0)
                let n = poll(&p, 1, 50)
                guard let s = self, !s.lock.withLock({ s.stopped }) else { return }
                if n <= 0 { continue }
                let c = accept(fd, nil, nil)
                if c < 0 { return }
                var one: Int32 = 1
                setsockopt(c, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
                let send: (String) -> Void = { s in
                    let d = Array((s + "\n").utf8)
                    _ = d.withUnsafeBytes { write(c, $0.baseAddress, $0.count) }
                }
                handler(send, nil)          // connected
                var buf = [UInt8]()
                var chunk = [UInt8](repeating: 0, count: 4096)
                loop: while true {
                    let n = chunk.withUnsafeMutableBytes { read(c, $0.baseAddress, $0.count) }
                    if n <= 0 { break }
                    buf += chunk[0..<n]
                    while let i = buf.firstIndex(of: 0x0A) {
                        let line = String(decoding: buf[0..<i], as: UTF8.self)
                        buf.removeSubrange(0...i)
                        self?.lock.withLock { self?._lines.append(line) }
                        handler(send, line)
                    }
                }
                close(c)
            }
        }
        t.start()
    }

    func stop() {
        lock.withLock { stopped = true }
        unlink(path)
        rmdir((path as NSString).deletingLastPathComponent)     // the test's own temp dir, empty by now
    }

    deinit { stop() }
}
