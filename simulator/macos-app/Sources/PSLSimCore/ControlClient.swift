import Foundation

/// One reply from ctl.sock. Unknown fields are ignored; `live` is filled for `status`.
public struct ControlReply: Decodable, Sendable {
    public var ok: Bool
    public var op: String?
    public var code: String?
    public var error: String?
    public var view: String?
    public var reply: String?
    public var phase: String?
    public var pid: Int32?
    public var live: LiveDoc?
    /// The reply line as received.
    public var raw: String = ""

    enum CodingKeys: String, CodingKey { case ok, op, code, error, view, reply, phase, pid, live }
}

public enum ControlError: Error, CustomStringConvertible {
    case noReply(String)
    case badReply(String)

    public var description: String {
        switch self {
        case let .noReply(p): return "控制套接字 \(p) 没有回复"
        case let .badReply(s): return "控制套接字的回复看不懂：\(s)"
        }
    }
}

/// The launcher's control socket: one JSON request line, one JSON reply line, then the connection closes.
public struct ControlClient: Sendable {
    public let path: String
    public var timeout: TimeInterval

    /// The launcher answers between waits (every 0.2 s while booting, every 2 s once ready), and `view` runs a
    /// model hook on its QMP connection, so the default timeout is generous.
    public init(path: String, timeout: TimeInterval = 10) {
        self.path = path
        self.timeout = timeout
    }

    public func send(rawLine: String) throws -> ControlReply {
        let s = try LineSocket(path: path, connectTimeout: 1, ioTimeout: timeout)
        defer { s.close() }
        try s.sendLine(rawLine)
        guard let line = try s.readLine() else { throw ControlError.noReply(path) }
        do {
            var r = try JSONDecoder().decode(ControlReply.self, from: line)
            r.raw = String(decoding: line, as: UTF8.self)
            return r
        } catch {
            throw ControlError.badReply(String(decoding: line, as: UTF8.self))
        }
    }

    public func send(_ request: JSONValue) throws -> ControlReply {
        try send(rawLine: request.pythonText)
    }

    public func ping() throws -> ControlReply { try send(.object([("op", "ping")])) }
    public func status() throws -> ControlReply { try send(.object([("op", "status")])) }
    public func stop() throws -> ControlReply { try send(.object([("op", "stop")])) }
    public func view(_ v: PreviewView) throws -> ControlReply { try send(.object([("op", "view"), ("view", .string(v.rawValue))])) }
}
