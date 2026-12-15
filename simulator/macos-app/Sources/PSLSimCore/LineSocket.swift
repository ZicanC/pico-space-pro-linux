import Foundation

public enum SocketError: Error, CustomStringConvertible, Equatable {
    case pathTooLong(String)
    case connect(String, Int32)
    case io(String, Int32)
    case timeout(String)
    case closed

    public var description: String {
        switch self {
        case let .pathTooLong(p): return "套接字路径太长（macOS 上限 104 字节）：\(p)"
        case let .connect(p, e): return "连不上 \(p)：\(String(cString: strerror(e)))"
        case let .io(what, e): return "\(what) 失败：\(String(cString: strerror(e)))"
        case let .timeout(what): return "\(what) 超时"
        case .closed: return "对方关闭了连接"
        }
    }
}

/// A blocking AF_UNIX stream client that reads and writes lines (ctl.sock and QMP are both line based).
/// Reads, writes and close run on one thread (the owner's queue); `shutdownNow` may be called from any thread
/// to make a blocked read or write return at once.
public final class LineSocket: @unchecked Sendable {
    public let path: String
    private var fd: Int32 = -1
    private let fdLock = NSLock()        // fd against shutdownNow from another thread
    private var buffer = Data()
    private var start = 0                // read offset into buffer (no copy per line)
    private var chunk = [UInt8](repeating: 0, count: 4096)

    /// Connects, retrying until `connectTimeout` (the server may not be listening yet, as with QEMU's QMP).
    public init(path: String, connectTimeout: TimeInterval = 5, ioTimeout: TimeInterval = 15) throws {
        self.path = path
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
        let cap = MemoryLayout.size(ofValue: addr.sun_path)
        guard bytes.count < cap else { throw SocketError.pathTooLong(path) }
        withUnsafeMutableBytes(of: &addr.sun_path) { raw in
            raw.copyBytes(from: bytes)
            raw[bytes.count] = 0
        }
        addr.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        let deadline = Date().addingTimeInterval(connectTimeout)
        while true {
            let s = socket(AF_UNIX, SOCK_STREAM, 0)
            guard s >= 0 else { throw SocketError.io("socket", errno) }
            var one: Int32 = 1
            setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
            let rc = withUnsafePointer(to: &addr) {
                $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                    Darwin.connect(s, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
                }
            }
            if rc == 0 {
                fdLock.withLock { fd = s }
                break
            }
            let e = errno
            Darwin.close(s)
            if Date() >= deadline { throw SocketError.connect(path, e) }
            Thread.sleep(forTimeInterval: 0.1)
        }
        setTimeout(ioTimeout)
    }

    deinit { close() }

    public func setTimeout(_ t: TimeInterval) {
        guard fd >= 0 else { return }
        var tv = timeval(tv_sec: Int(t), tv_usec: Int32((t - floor(t)) * 1_000_000))
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
    }

    public func send(_ data: Data) throws {
        guard fd >= 0 else { throw SocketError.closed }
        try data.withUnsafeBytes { (raw: UnsafeRawBufferPointer) in
            var off = 0
            while off < raw.count {
                let n = Darwin.write(fd, raw.baseAddress! + off, raw.count - off)
                if n < 0 {
                    if errno == EINTR { continue }
                    if errno == EAGAIN { throw SocketError.timeout("写 \(path)") }
                    throw SocketError.io("写 \(path)", errno)
                }
                off += n
            }
        }
    }

    public func sendLine(_ text: String) throws {
        try send(Data((text + "\n").utf8))
    }

    /// The next line without its newline, or nil at EOF.
    public func readLine() throws -> Data? {
        while true {
            if let i = buffer[(buffer.startIndex + start)...].firstIndex(of: 0x0A) {
                let line = Data(buffer[(buffer.startIndex + start)..<i])
                start = i + 1 - buffer.startIndex
                if start == buffer.count { buffer.removeAll(keepingCapacity: true); start = 0 }
                return line
            }
            if start > 0 {                   // keep only the unread tail before reading more
                buffer.removeSubrange(buffer.startIndex..<(buffer.startIndex + start))
                start = 0
            }
            guard fd >= 0 else { throw SocketError.closed }
            let n = chunk.withUnsafeMutableBytes { Darwin.read(fd, $0.baseAddress, $0.count) }
            if n < 0 {
                if errno == EINTR { continue }
                if errno == EAGAIN { throw SocketError.timeout("读 \(path)") }
                throw SocketError.io("读 \(path)", errno)
            }
            if n == 0 {
                if buffer.isEmpty { return nil }
                let rest = buffer
                buffer = Data()
                return rest
            }
            buffer.append(contentsOf: chunk[0..<n])
        }
    }

    /// Any thread: a read or write blocked on this socket returns now (EOF or an error); close stays with the owner.
    public func shutdownNow() {
        fdLock.withLock {
            if fd >= 0 { _ = Darwin.shutdown(fd, SHUT_RDWR) }
        }
    }

    public func close() {
        fdLock.withLock {
            if fd >= 0 {
                Darwin.close(fd)
                fd = -1
            }
        }
    }
}
