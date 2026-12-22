import Foundation

/// One line of the launcher's output, sorted for the 日志 tab.
public struct LogLine: Sendable, Equatable, Identifiable {
    public enum Kind: String, Sendable, CaseIterable {
        case error      // 错误: … (die), Python tracebacks, the workspace's refusal, a compiler's or linker's error
        case warning    // timeouts, 没有等到…, 面板无输出
        case guest      // 客体 +12.3s  <milestone>
        case status     // the \r status line ([状态] …), repeated every 2 s
        case model      // [预览] / [面板] / [模型]
        case info
    }

    public let id: Int
    public let stream: OutStream
    public let kind: Kind
    public let text: String

    public init(id: Int, stream: OutStream, kind: Kind, text: String) {
        self.id = id; self.stream = stream; self.kind = kind; self.text = text
    }
}

public enum LogClassifier {
    /// launch.py's log() prefix: "[HH:MM:SS] ".
    static func body(_ line: String) -> String {
        let s = line.trimmingCharacters(in: .whitespaces)
        if s.count > 11, s.first == "[", s.dropFirst(9).first == "]",
           s.dropFirst(1).prefix(8).allSatisfy({ $0.isNumber || $0 == ":" }) {
            return String(s.dropFirst(11))
        }
        return s
    }

    public static func classify(_ line: String, stream: OutStream) -> LogLine.Kind {
        let b = body(line)
        if b.hasPrefix("错误") || b.hasPrefix("Traceback") || b.hasPrefix("构建副本有独立修改")
            || b.hasPrefix("构建目录") || b.hasPrefix("拒绝越界") || b.contains("Error:") || b.hasPrefix("error:") {
            return .error
        }
        // a build: "FILE:LINE:COLUMN: error: …", "collect2: error: …", and what the debugging mode says after it
        if b.contains(": error: ") || b.contains(": fatal error: ") || b.contains(": undefined reference to ") || b.hasPrefix("没有构建成") {
            return .error
        }
        if b.hasPrefix("[状态]") { return .status }
        if b.hasPrefix("[预览]") || b.hasPrefix("[面板]") || b.hasPrefix("[模型]") {
            return b.contains("无输出") || b.contains("失败") ? .warning : .model
        }
        if b.hasPrefix("客体 +") {
            return b.contains(" timeout ") ? .warning : .guest
        }
        if b.hasPrefix("没有等到") || b.hasPrefix("警告") || b.contains("超时") { return .warning }
        return .info
    }

    /// workspace.py refuses to sync when the build copy has its own edits; the app shows that text as is.
    public static func isSyncRefusal(_ line: String) -> Bool {
        let b = body(line)
        return b.hasPrefix("构建副本有独立修改") || b.hasPrefix("构建目录属于其他检出") || b.hasPrefix("构建目录须在仓库外")
    }
}
