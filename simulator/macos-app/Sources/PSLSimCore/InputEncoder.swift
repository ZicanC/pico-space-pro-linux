import Foundation

/// Turns the host's keyboard and mouse into QMP input events for the embedded picture.
///
/// - Keys: macOS key codes through `KeyMap`; a down for a key already held (auto-repeat) and an up for a key that
///   is not held (pressed before the capture began, or the capture's own click) are dropped.
/// - Modifiers: flagsChanged is diffed per key on the device-dependent bits; caps lock is a tap per change.
///   Events with no device-dependent bits fall back on the key code and the device-independent flag.
/// - Mouse motion: added up and sent at most every `coalesceInterval` (8 ms) as one rel x/y pair; the fraction
///   left over stays for the next send. A key, button or wheel event first sends the motion added up before it,
///   so the order the guest sees is the order the user made.
/// - Pointer position (debugging mode, `position`): sent at most as often, only the last one, and only when it changed.
/// - releaseAll: the pending motion, then an up for exactly the keys and buttons held, in the order they went
///   down. Every capture-release path calls it, so nothing stays stuck in the guest.
///
/// Not thread safe: the capture calls it on the main thread. Each call returns the events to send as one
/// input-send-event, in order (empty: nothing to send yet).
public final class InputEncoder {
    public static let coalesceInterval: TimeInterval = 0.008

    public private(set) var heldKeys: [String] = []
    public private(set) var heldButtons: [String] = []
    private var flags: UInt = 0
    private var pendX = 0.0, pendY = 0.0
    private var pendSince: TimeInterval?
    private var pendAt: (x: Int, y: Int)?
    private var sentAt: (x: Int, y: Int)?
    private var wheelY = 0.0, wheelX = 0.0
    private let clock: () -> TimeInterval
    /// Mouse counts per host point (1: one point of pointer motion is one count, 0.12° of head turn).
    public var scale: Double

    public init(scale: Double = 1, clock: @escaping () -> TimeInterval = { ProcessInfo.processInfo.systemUptime }) {
        self.scale = scale
        self.clock = clock
    }

    /// The capture begins: modifiers already down on the host count as not held (their ups are dropped).
    public func begin(flags: UInt) {
        self.flags = flags
        heldKeys = []
        heldButtons = []
        pendX = 0; pendY = 0; pendSince = nil
        pendAt = nil; sentAt = nil
        wheelX = 0; wheelY = 0
    }

    // MARK: keys

    public func key(_ qcode: String, down: Bool) -> [InputEvent] {
        if down {
            guard !heldKeys.contains(qcode) else { return [] }
            heldKeys.append(qcode)
        } else {
            guard let i = heldKeys.firstIndex(of: qcode) else { return [] }
            heldKeys.remove(at: i)
        }
        return flush() + [.key(qcode: qcode, down: down)]
    }

    /// keyDown / keyUp. Repeats and unmapped keys send nothing; modifier key codes are left to flagsChanged.
    public func keyCode(_ code: UInt16, down: Bool, isRepeat: Bool = false) -> [InputEvent] {
        guard !isRepeat, !KeyMap.isModifier(code), let q = KeyMap.qcode(code) else { return [] }
        return key(q, down: down)
    }

    /// flagsChanged: a down or up for each modifier whose bit changed, a tap for a caps lock change.
    ///
    /// Some sources (remapping or virtual keyboards, screen sharing) set no device-dependent bits at all. When
    /// neither the old nor the new flags carry any, the event's key code says which modifier changed: it goes
    /// up when its device-independent flag is clear; with the flag still set (the other side of the same
    /// modifier is held) it toggles.
    public func flagsChanged(_ new: UInt, keyCode: UInt16? = nil) -> [InputEvent] {
        var out: [InputEvent] = []
        if let code = keyCode, new & KeyMap.deviceMask == 0, flags & KeyMap.deviceMask == 0,
           let m = KeyMap.modifiers.first(where: { $0.keyCode == code }) {
            let flagOn = new & KeyMap.independentFlag(m) != 0
            let held = heldKeys.contains(m.qcode)
            if !flagOn { out += key(m.qcode, down: false) } else { out += key(m.qcode, down: !held) }
            flags = new
            return out
        }
        for m in KeyMap.modifiers {
            let was = flags & m.mask != 0, now = new & m.mask != 0
            if was != now { out += key(m.qcode, down: now) }
        }
        if (flags ^ new) & KeyMap.capsLockFlag != 0 {
            out += flush() + [.key(qcode: "caps_lock", down: true), .key(qcode: "caps_lock", down: false)]
        }
        flags = new
        return out
    }

    // MARK: mouse

    public func button(_ name: String, down: Bool) -> [InputEvent] {
        if down {
            guard !heldButtons.contains(name) else { return [] }
            heldButtons.append(name)
        } else {
            guard let i = heldButtons.firstIndex(of: name) else { return [] }
            heldButtons.remove(at: i)
        }
        return flush() + [.button(name: name, down: down)]
    }

    /// NSEvent button numbers: 0 left, 1 right, 2 middle, 3 and 4 side (QEMU's "side" / "extra").
    public static func buttonName(_ number: Int) -> String? {
        switch number {
        case 0: return "left"
        case 1: return "right"
        case 2: return "middle"
        case 3: return "side"
        case 4: return "extra"
        default: return nil
        }
    }

    /// Pointer motion in host points (y down, as QEMU's rel y). Sent when 8 ms have passed since the first
    /// motion that is still waiting; otherwise call `tick()` by `flushDeadline`.
    public func motion(dx: Double, dy: Double) -> [InputEvent] {
        pendX += dx * scale
        pendY += dy * scale
        let now = clock()
        if pendSince == nil { pendSince = now }
        return now - pendSince! >= InputEncoder.coalesceInterval ? flush() : []
    }

    /// Where the pointer is in the picture: 0 ... 1 from the top left; what is outside counts as the edge.
    public func position(x: Double, y: Double) -> [InputEvent] {
        func place(_ v: Double) -> Int { Int((min(1, max(0, v)) * Double(InputEvent.absMax)).rounded()) }
        pendAt = (place(x), place(y))
        let now = clock()
        if pendSince == nil { pendSince = now }
        return now - pendSince! >= InputEncoder.coalesceInterval ? flush() : []
    }

    /// When the waiting motion is due (nil: none waits).
    public var flushDeadline: TimeInterval? { pendSince.map { $0 + InputEncoder.coalesceInterval } }

    /// The waiting motion if it is due.
    public func tick() -> [InputEvent] {
        guard let d = flushDeadline, clock() >= d else { return [] }
        return flush()
    }

    /// The waiting motion now: whole counts only, the fraction stays.
    public func flush() -> [InputEvent] {
        guard pendSince != nil else { return [] }
        pendSince = nil
        let ix = Int(pendX.rounded(.towardZero)), iy = Int(pendY.rounded(.towardZero))
        pendX -= Double(ix)
        pendY -= Double(iy)
        var out: [InputEvent] = []
        if ix != 0 { out.append(.rel(axis: "x", value: ix)) }
        if iy != 0 { out.append(.rel(axis: "y", value: iy)) }
        if let p = pendAt {
            if sentAt?.x != p.x { out.append(.abs(axis: "x", value: p.x)) }
            if sentAt?.y != p.y { out.append(.abs(axis: "y", value: p.y)) }
            sentAt = p
            pendAt = nil
        }
        return out
    }

    /// One wheel notch per `step` of scrolling (as QEMU's window: deltaY > 0 is wheel-up); `precise` deltas
    /// (trackpads) are added up, a line-based wheel sends a notch per event.
    public func scroll(dx: Double, dy: Double, precise: Bool, step: Double = 12) -> [InputEvent] {
        var out = flush()
        func notches(_ acc: inout Double, _ d: Double, _ pos: String, _ neg: String) {
            if precise {
                acc += d
                while abs(acc) >= step {
                    let up = acc > 0
                    out += [.button(name: up ? pos : neg, down: true), .button(name: up ? pos : neg, down: false)]
                    acc -= up ? step : -step
                }
            } else if d != 0 {
                out += [.button(name: d > 0 ? pos : neg, down: true), .button(name: d > 0 ? pos : neg, down: false)]
            }
        }
        notches(&wheelY, dy, "wheel-up", "wheel-down")
        notches(&wheelX, dx, "wheel-left", "wheel-right")
        return out
    }

    // MARK: release

    /// Every capture-release path: the motion still waiting, then ups for exactly what is held.
    public func releaseAll() -> [InputEvent] {
        var out = flush()
        out += heldButtons.map { .button(name: $0, down: false) }
        out += heldKeys.map { .key(qcode: $0, down: false) }
        heldKeys = []
        heldButtons = []
        pendX = 0; pendY = 0
        wheelX = 0; wheelY = 0
        return out
    }
}
