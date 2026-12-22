import Foundation

public enum QMPError: Error, CustomStringConvertible {
    case closed
    case command(String, String, String)    // command, error class, description
    case badLine(String)

    public var description: String {
        switch self {
        case .closed: return "QMP 连接关闭了"
        case let .command(name, cls, desc): return "\(name)：\(cls) \(desc)"
        case let .badLine(s): return "QMP 回了看不懂的一行：\(s)"
        }
    }
}

/// One input event, encoded exactly as launch.py's `Qmp.key` / `Qmp.rel` / `Qmp.button` do.
public enum InputEvent: Sendable, Equatable {
    case key(qcode: String, down: Bool)
    case rel(axis: String, value: Int)
    /// Where the pointer is, 0 ... `absMax` over the picture (the debugging mode's tablet).
    case abs(axis: String, value: Int)
    case button(name: String, down: Bool)

    public static let absMax = 0x7fff

    public var json: JSONValue {
        switch self {
        case let .key(q, down):
            return .object([("type", "key"), ("data", .object([("down", .bool(down)),
                                                               ("key", .object([("type", "qcode"), ("data", .string(q))]))]))])
        case let .rel(axis, value):
            return .object([("type", "rel"), ("data", .object([("axis", .string(axis)), ("value", .int(value))]))])
        case let .abs(axis, value):
            return .object([("type", "abs"), ("data", .object([("axis", .string(axis)), ("value", .int(value))]))])
        case let .button(name, down):
            return .object([("type", "btn"), ("data", .object([("down", .bool(down)), ("button", .string(name))]))])
        }
    }
}

extension InputEvent: CustomStringConvertible {
    /// "key:w:down", "rel:x:5", "abs:x:16384", "btn:left:up" (logs and check details).
    public var description: String {
        switch self {
        case let .key(q, down): return "key:\(q):\(down ? "down" : "up")"
        case let .rel(axis, value): return "rel:\(axis):\(value)"
        case let .abs(axis, value): return "abs:\(axis):\(value)"
        case let .button(name, down): return "btn:\(name):\(down ? "down" : "up")"
        }
    }
}

/// The app's QMP client for qmp-tools.sock. It can only negotiate capabilities, send input events and take
/// screendumps: the model's `hook` property (qom-set / qom-get) belongs to the launcher alone, so this type has
/// no way to send any qom-* command (docs/simulator/gui-control.md). Asynchronous events are skipped.
public final class QMPClient: @unchecked Sendable {
    private let sock: LineSocket
    /// Every request line sent, in order (tests check what went over the wire); empty unless `keepSent`.
    public private(set) var sent: [String] = []
    private let keepSent: Bool
    /// Events skipped while waiting for replies.
    public private(set) var skippedEvents = 0
    public let greeting: JSONValue

    public init(path: String, connectTimeout: TimeInterval = 5, timeout: TimeInterval = 15, keepSent: Bool = true) throws {
        self.keepSent = keepSent
        sock = try LineSocket(path: path, connectTimeout: connectTimeout, ioTimeout: timeout)
        greeting = try QMPClient.readMessage(sock, skipped: nil)
        _ = try execute("qmp_capabilities", nil)
    }

    deinit { sock.close() }

    public func close() { sock.close() }

    /// Any thread: makes a request blocked on this connection fail now (ToolsChannel.close).
    public func shutdownNow() { sock.shutdownNow() }

    // MARK: the commands the app may send

    public func send(events: [InputEvent]) throws {
        guard !events.isEmpty else { return }
        _ = try execute("input-send-event", [("events", .array(events.map(\.json)))])
    }

    public func key(_ qcode: String, down: Bool) throws { try send(events: [.key(qcode: qcode, down: down)]) }

    public func tap(_ qcode: String, hold: TimeInterval = 0.05) throws {
        try key(qcode, down: true)
        Thread.sleep(forTimeInterval: hold)
        try key(qcode, down: false)
    }

    /// launch.py `Qmp.rel`: x first, then y; a zero axis is left out.
    public func rel(dx: Int = 0, dy: Int = 0) throws {
        var ev: [InputEvent] = []
        if dx != 0 { ev.append(.rel(axis: "x", value: dx)) }
        if dy != 0 { ev.append(.rel(axis: "y", value: dy)) }
        _ = try execute("input-send-event", [("events", .array(ev.map(\.json)))])
    }

    public func button(_ name: String, down: Bool) throws { try send(events: [.button(name: name, down: down)]) }

    /// screendump as PPM. Full mode: device "vivian" (the model's preview console); fast mode: no device.
    public func screendump(to path: String, device: String? = nil) throws {
        var args: [(String, JSONValue)] = [("filename", .string(path))]
        if let device { args.append(("device", .string(device))) }
        _ = try execute("screendump", args)
    }

    // MARK: wire

    /// The request text launch.py's `Qmp.cmd` would send for the same command (Python json.dumps).
    public static func requestText(_ name: String, _ args: [(String, JSONValue)]?) -> String {
        var req: [(String, JSONValue)] = [("execute", .string(name))]
        if let args, !args.isEmpty { req.append(("arguments", .object(args))) }
        return JSONValue.object(req).pythonText
    }

    private func execute(_ name: String, _ args: [(String, JSONValue)]?) throws -> JSONValue {
        precondition(!name.hasPrefix("qom-"), "qom-* belongs to the launcher")
        let text = QMPClient.requestText(name, args)
        if keepSent { sent.append(text) }
        try sock.sendLine(text)
        var skipped = 0
        let rep = try QMPClient.readMessage(sock, skipped: &skipped)
        skippedEvents += skipped
        if let e = rep["error"] {
            throw QMPError.command(name, e["class"]?.string ?? "?", e["desc"]?.string ?? "")
        }
        return rep["return"] ?? .null
    }

    private static func readMessage(_ s: LineSocket, skipped: UnsafeMutablePointer<Int>?) throws -> JSONValue {
        while true {
            guard let line = try s.readLine() else { throw QMPError.closed }
            if line.allSatisfy({ $0 == 0x20 || $0 == 0x0D }) { continue }
            guard let msg = try? JSONValue.parse(line) else { throw QMPError.badLine(String(decoding: line, as: UTF8.self)) }
            if msg["event"] != nil {
                skipped?.pointee += 1
                continue
            }
            return msg
        }
    }

    private static func readMessage(_ s: LineSocket, skipped: inout Int) throws -> JSONValue {
        try withUnsafeMutablePointer(to: &skipped) { try readMessage(s, skipped: $0) }
    }
}
