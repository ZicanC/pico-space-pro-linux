import Foundation

public enum SimMode: String, CaseIterable, Codable, Sendable { case fast, full }
public enum SimLink: String, CaseIterable, Codable, Sendable {
    case bypass, dpu, mr

    /// The link's native output (the guest's virtio-gpu in full mode); fixed per link, shown read-only.
    public var resolution: String {
        switch self {
        case .bypass: return "3552x3840"
        case .dpu: return "4160x2176"
        case .mr: return "7104x3840"
        }
    }
}
public enum SimAccel: String, CaseIterable, Codable, Sendable { case hvf, tcg }
public enum SimDisplay: String, CaseIterable, Codable, Sendable { case cocoa, none }
/// The rules of the desktop: `shell` looks and pinches (desktop/docs/05-shell.md), `classic` opens three windows at boot
/// and moves them with a ray.
public enum SimDesktop: String, CaseIterable, Codable, Sendable { case shell, classic }
public enum PreviewView: String, CaseIterable, Codable, Sendable { case ap, left, right, sbs }

public struct OptionError: Error, Equatable, CustomStringConvertible {
    public let message: String
    public var description: String { message }
}

/// The options of `launch.py start`, their validation and the argv, mirroring launch.py main() and check_size().
/// Tests compare these tables with the Python ones.
public struct LaunchOptions: Codable, Equatable, Sendable {
    public var mode: SimMode = .fast
    public var desktop: SimDesktop = .shell
    public var link: SimLink = .bypass
    public var noTap = false
    public var accel: SimAccel = .hvf
    public var size = "1280x720"
    public var smp = 6
    public var mem = 6144
    public var readyTimeout = 600
    public var display: SimDisplay = .cocoa

    public init() {}

    /// Options saved by an earlier version of the app lack what was added since; the default stands in for that.
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        mode = try c.decodeIfPresent(SimMode.self, forKey: .mode) ?? mode
        desktop = try c.decodeIfPresent(SimDesktop.self, forKey: .desktop) ?? desktop
        link = try c.decodeIfPresent(SimLink.self, forKey: .link) ?? link
        noTap = try c.decodeIfPresent(Bool.self, forKey: .noTap) ?? noTap
        accel = try c.decodeIfPresent(SimAccel.self, forKey: .accel) ?? accel
        size = try c.decodeIfPresent(String.self, forKey: .size) ?? size
        smp = try c.decodeIfPresent(Int.self, forKey: .smp) ?? smp
        mem = try c.decodeIfPresent(Int.self, forKey: .mem) ?? mem
        readyTimeout = try c.decodeIfPresent(Int.self, forKey: .readyTimeout) ?? readyTimeout
        display = try c.decodeIfPresent(SimDisplay.self, forKey: .display) ?? display
    }

    /// launch.py SIZE_LIMITS: per side.
    public static let sizeLimits: [SimMode: ClosedRange<Int>] = [.fast: 320...4096, .full: 64...4096]
    public static let sizePresets: [SimMode: [String]] = [
        .fast: ["1280x720", "1600x900", "1920x1080", "2560x1440"],
        .full: ["640x360", "1280x720", "1776x1920", "1920x1080"],
    ]
    public static let smpChoices = [2, 4, 6, 8]
    public static let memChoices = [4096, 6144, 8192]

    /// launch.py check_size(): "WxH"; fast 320..4096 per side; full 64..4096 per side with the width rounded
    /// down to even. Returns the size to use and, when it was rounded, a note.
    public static func checkSize(mode: SimMode, size: String) throws -> (size: String, note: String?) {
        let parts = size.split(separator: "x", omittingEmptySubsequences: false)
        guard parts.count == 2, parts.allSatisfy({ !$0.isEmpty && $0.allSatisfy { $0.isASCII && $0.isNumber } }) else {
            throw OptionError(message: "--size \(size) 的格式不对：要写成 宽x高，比如 1280x720")
        }
        // Python's int() has no overflow: a huge side is "out of range", not "bad format"
        let w = Int(parts[0]) ?? Int.max, h = Int(parts[1]) ?? Int.max
        let r = sizeLimits[mode]!
        guard r.contains(w), r.contains(h) else {
            let what = mode == .full ? "预览窗口分辨率" : "画面分辨率"
            throw OptionError(message: "\(what) \(size) 超出范围：每边 \(r.lowerBound) 到 \(r.upperBound)")
        }
        if mode == .full && w % 2 == 1 {
            return ("\(w - 1)x\(h)", "预览窗口的宽要取偶数：\(size) 改成 \(w - 1)x\(h)")
        }
        return ("\(w)x\(h)", nil)
    }

    // which options apply (the rest are disabled in the UI and left out of the argv)
    public var linkApplies: Bool { mode == .full }
    public var accelApplies: Bool { mode == .full }       // fast mode always uses HVF
    public var noTapApplies: Bool { mode == .full && link == .bypass }
    public var viewsApply: Bool { mode == .full }

    /// Checks everything launch.py would reject; returns the options with the size normalised.
    public func validated() throws -> LaunchOptions {
        var o = self
        o.size = try LaunchOptions.checkSize(mode: mode, size: size).size
        guard smp >= 1 && smp <= 64 else { throw OptionError(message: "vCPU 数 \(smp) 不对：1 到 64") }
        guard mem >= 1024 && mem <= 65536 else { throw OptionError(message: "内存 \(mem) MB 不对：1024 到 65536") }
        guard readyTimeout >= 10 else { throw OptionError(message: "就绪超时至少 10 秒") }
        return o
    }

    /// The arguments after `launch.py` (or `psl simulator`) for a --gui start.
    public func startArgs(gui: Bool = true) -> [String] {
        var a = ["start"]
        if gui { a.append("--gui") }
        a += ["--mode", mode.rawValue]
        if linkApplies { a += ["--link", link.rawValue] }
        if noTapApplies && noTap { a.append("--no-tap") }
        if accelApplies { a += ["--accel", accel.rawValue] }
        a += ["--size", size, "--smp", String(smp), "--mem", String(mem), "--ready-timeout", String(readyTimeout),
              "--display", display.rawValue, "--" + desktop.rawValue]
        return a
    }

    /// The stand-in: `launch.py start --gui --fake --out DIR` with the options it uses.
    public func fakeArgs(out: String) -> [String] {
        var a = ["start", "--gui", "--fake", "--out", out, "--mode", mode.rawValue]
        if linkApplies { a += ["--link", link.rawValue] }
        if noTapApplies && noTap { a.append("--no-tap") }
        a += ["--size", size, "--ready-timeout", String(readyTimeout), "--display", display.rawValue, "--" + desktop.rawValue]
        return a
    }
}
