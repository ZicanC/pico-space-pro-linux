import Foundation

/// Takes the pictures of QEMU's screendump through a named pipe: QEMU writes a P6 into it as into a file, and nothing
/// reaches the disk (at 1920x1200 and 16 a second it would be 110 MB a second). QEMU waits for the reader while it
/// writes, so a queue of its own does the reading and nothing else.
final class FramePipe {
    let path: String
    private var fd: Int32 = -1
    private let queue = DispatchQueue(label: "pslsim.frame-pipe", qos: .userInteractive)

    init(path: String) { self.path = path }
    deinit { close() }

    /// The picture that `dump` (a screendump to `path`) makes QEMU write, and what `dump` returns.
    func take<T>(_ dump: () throws -> T) throws -> (T, PPMImage) {
        if fd < 0 { try open() }
        let r = Reading(fd: fd)
        let ended = DispatchSemaphore(value: 0)
        queue.async { r.run(); ended.signal() }
        do {
            let got = try dump()
            // QEMU has answered, so all of it is written: what the pipe still holds takes no time
            if ended.wait(timeout: .now() + 1) == .timedOut {
                r.cancel()
                ended.wait()
            }
            return (got, try PPMImage(data: r.data))
        } catch {
            r.cancel()
            queue.sync {}
            close()                      // part of a picture may be left in it, and QEMU removes the path when it fails
            throw error
        }
    }

    /// The path goes first: QEMU would wait for ever for somebody to read from a pipe that nobody has open.
    func close() {
        guard fd >= 0 else { return }
        unlink(path)
        Darwin.close(fd)
        fd = -1
    }

    private func open() throws {
        unlink(path)
        guard mkfifo(path, 0o600) == 0 else { throw SocketError.io("mkfifo", errno) }
        // for writing as well: opening does not wait for QEMU, and there is no end of file between two pictures
        fd = Darwin.open(path, O_RDWR | O_NONBLOCK | O_CLOEXEC)
        if fd < 0 || fd >= FD_SETSIZE {          // select takes no more
            let e = fd < 0 ? errno : EMFILE
            close()
            unlink(path)
            throw SocketError.io("open", e)
        }
    }

    /// Reads one picture; its header says how long it is.
    private final class Reading: @unchecked Sendable {
        private let fd: Int32
        private let lock = NSLock()
        private var cancelled = false
        private(set) var data = Data()          // to be read when run() has ended

        init(fd: Int32) { self.fd = fd }

        func cancel() { lock.withLock { cancelled = true } }

        func run() {
            let size = 1 << 16
            let part = UnsafeMutablePointer<UInt8>.allocate(capacity: size)
            defer { part.deallocate() }
            var want: Int?
            while data.count < want ?? .max {
                let ready = waitForData()
                if lock.withLock({ cancelled }) { return }
                if !ready { continue }
                let n = read(fd, part, min(size, (want ?? .max) - data.count))
                if n < 0, errno == EAGAIN || errno == EINTR { continue }
                if n <= 0 { return }
                data.append(part, count: n)
                if want == nil, let head = try? PPMImage.header([UInt8](data.prefix(256))) {
                    want = head.length
                    data.reserveCapacity(head.length)
                }
            }
        }

        /// For at most 20 ms. With select: poll misses what comes into a named pipe when the writer writes much at once.
        private func waitForData() -> Bool {
            var set = fd_set()
            withUnsafeMutableBytes(of: &set) { $0[Int(fd) / 8] |= 1 << (UInt8(fd % 8)) }
            var most = timeval(tv_sec: 0, tv_usec: 20_000)
            return select(fd + 1, &set, nil, nil, &most) > 0
        }
    }
}
