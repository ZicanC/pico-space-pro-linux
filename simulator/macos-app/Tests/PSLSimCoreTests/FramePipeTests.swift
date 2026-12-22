import Foundation
import Testing
@testable import PSLSimCore

/// FramePipe: QEMU's screendump comes through a named pipe. The writer is another process where that matters.
@Suite struct FramePipeTests {
    /// A writer as QEMU (row by row) or as the stand-in (all at once); it ends when everything is read.
    func write(_ path: String, _ w: Int, _ h: Int, _ value: Int, rows: Bool) throws {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: TestPaths.python)
        p.arguments = ["-c", """
            import sys
            path, w, h, v, rows = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), sys.argv[5] == "true"
            row = bytes([v, 0, 255 - v]) * w
            with open(path, "wb", buffering=0) as f:
                def put(b):
                    while b:
                        b = b[f.write(b):]
                put(b"P6\\n%d %d\\n255\\n" % (w, h))
                for part in ([row] * h if rows else [row * h]):
                    put(part)
            """, path, String(w), String(h), String(value), String(rows)]
        try p.run()
        p.waitUntilExit()
        guard p.terminationStatus == 0 else { throw SocketError.closed }
    }

    @Test(.enabled(if: TestPaths.hasPython), .timeLimit(.minutes(1)), arguments: [true, false])
    func picturesArriveWhole(_ rows: Bool) throws {
        let d = TestPaths.tempDir("pipe1")
        defer { try? FileManager.default.removeItem(at: d) }
        let pipe = FramePipe(path: d.appendingPathComponent("frame.ppm").path)
        for v in [7, 200, 9] {
            let (took, img) = try pipe.take { () -> TimeInterval in
                let t0 = Date()
                try write(pipe.path, 1280, 800, v, rows: rows)
                return Date().timeIntervalSince(t0)
            }
            #expect(img.width == 1280 && img.height == 800 && img.rgb.count == 1280 * 800 * 3)
            for (x, y) in [(0, 0), (1279, 799), (640, 400)] { #expect(img.pixel(x, y) == (UInt8(v), 0, UInt8(255 - v))) }
            #expect(took < 2, "\(took): 3 MB in pieces of 8 KB, a wait for each would take 7 s")
        }
        pipe.close()
        #expect(!FileManager.default.fileExists(atPath: pipe.path))
    }

    /// A dump that fails, one that ends too early, one that writes nothing: the next picture is whole again.
    @Test(.timeLimit(.minutes(1))) func afterAFailure() throws {
        let d = TestPaths.tempDir("pipe2")
        defer { try? FileManager.default.removeItem(at: d) }
        let pipe = FramePipe(path: d.appendingPathComponent("frame.ppm").path)
        func put(_ text: String, _ bytes: [UInt8]) throws {
            let f = try FileHandle(forWritingTo: URL(fileURLWithPath: pipe.path))
            try f.write(contentsOf: Data(text.utf8) + Data(bytes))
            try f.close()
        }
        func good() throws {
            #expect(try pipe.take { try put("P6\n2 1\n255\n", [1, 2, 3, 4, 5, 6]) }.1.rgb == Data([1, 2, 3, 4, 5, 6]))
        }
        try good()
        #expect(throws: QMPError.self) { try pipe.take { throw QMPError.command("screendump", "GenericError", "no surface") } }
        #expect(!FileManager.default.fileExists(atPath: pipe.path), "nobody may find a pipe that is not read")
        try good()
        #expect(throws: PPMError.truncated(want: 6, have: 2)) { try pipe.take { try put("P6\n2 1\n255\n", [1, 2]) } }
        try good()
        #expect(throws: PPMError.self) { try pipe.take {} }            // nothing at all
        try good()
        pipe.close()
    }

    /// QEMU still writes when the channel is closed (停止): it gets an error and goes on, it does not wait for a reader.
    @Test(.timeLimit(.minutes(1))) func closedUnderTheWriter() throws {
        let d = TestPaths.tempDir("pipe3")
        defer { try? FileManager.default.removeItem(at: d) }
        let pipe = FramePipe(path: d.appendingPathComponent("frame.ppm").path)
        final class Result: @unchecked Sendable { let done = DispatchSemaphore(value: 0); var code: Int32 = 0 }
        let r = Result()
        let path = pipe.path
        #expect(throws: SocketError.self) {
            try pipe.take {
                let began = DispatchSemaphore(value: 0)
                Thread.detachNewThread {
                    let fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0o666)
                    _ = fcntl(fd, F_SETNOSIGPIPE, 1)
                    let row = [UInt8](repeating: 1, count: 3000)
                    _ = Darwin.write(fd, "P6\n1000 100000\n255\n", 19)
                    began.signal()
                    while Darwin.write(fd, row, row.count) > 0 {}
                    r.code = errno
                    close(fd)
                    r.done.signal()
                }
                began.wait()
                throw SocketError.closed
            }
        }
        #expect(r.done.wait(timeout: .now() + 5) == .success, "the writer hangs")
        #expect(r.code == EPIPE)
    }
}
