import Foundation
import Testing
@testable import PSLSimCore

/// QKeyCode names of QEMU 11.1 (qapi/ui.json, enum QKeyCode): every KeyMap target must be one of them.
let qkeyCodes: Set<String> = [
    "unmapped", "shift", "shift_r", "alt", "alt_r", "ctrl", "ctrl_r", "menu", "esc", "1", "2", "3", "4", "5", "6", "7", "8",
    "9", "0", "minus", "equal", "backspace", "tab", "q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "bracket_left",
    "bracket_right", "ret", "a", "s", "d", "f", "g", "h", "j", "k", "l", "semicolon", "apostrophe", "grave_accent",
    "backslash", "z", "x", "c", "v", "b", "n", "m", "comma", "dot", "slash", "asterisk", "spc", "caps_lock", "f1", "f2",
    "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "num_lock", "scroll_lock", "kp_divide", "kp_multiply", "kp_subtract",
    "kp_add", "kp_enter", "kp_decimal", "sysrq", "kp_0", "kp_1", "kp_2", "kp_3", "kp_4", "kp_5", "kp_6", "kp_7", "kp_8",
    "kp_9", "less", "f11", "f12", "print", "home", "pgup", "pgdn", "end", "left", "up", "down", "right", "insert", "delete",
    "stop", "again", "props", "undo", "front", "copy", "open", "paste", "find", "cut", "lf", "help", "meta_l", "meta_r",
    "compose", "pause", "ro", "hiragana", "henkan", "yen", "muhenkan", "katakanahiragana", "kp_comma", "kp_equals",
    "power", "sleep", "wake", "audionext", "audioprev", "audiostop", "audioplay", "audiomute", "volumeup", "volumedown",
    "mediaselect", "mail", "calculator", "computer", "ac_home", "ac_back", "ac_forward", "ac_refresh", "ac_bookmarks",
    "lang1", "lang2", "f13", "f14", "f15", "f16", "f17", "f18", "f19", "f20", "f21", "f22", "f23", "f24",
]

@Suite struct KeyMapTests {
    @Test func coverageAndNames() {
        let targets = Set(KeyMap.table.values)
        let letters = "abcdefghijklmnopqrstuvwxyz".map(String.init)
        let digits = (0...9).map(String.init)
        let fkeys = (1...12).map { "f\($0)" }
        let others = ["ret", "tab", "spc", "backspace", "esc", "delete", "minus", "equal", "bracket_left", "bracket_right",
                      "semicolon", "apostrophe", "grave_accent", "backslash", "comma", "dot", "slash",
                      "left", "right", "up", "down", "home", "end", "pgup", "pgdn",
                      "shift", "shift_r", "ctrl", "ctrl_r", "alt", "alt_r", "meta_l", "meta_r", "caps_lock"]
        for q in letters + digits + fkeys + others { #expect(targets.contains(q), "没有映射到 \(q)") }
        for q in targets { #expect(qkeyCodes.contains(q), "\(q) 不是 QKeyCode") }
    }

    @Test func noDuplicateTargets() {
        var seen: [String: UInt16] = [:]
        for (k, q) in KeyMap.table {
            #expect(seen[q] == nil, "\(q) 同时来自 \(seen[q] ?? 0) 和 \(k)")
            seen[q] = k
        }
    }

    @Test func knownPositions() {
        // kVK_ANSI_* values from HIToolbox Events.h
        #expect(KeyMap.qcode(0x00) == "a" && KeyMap.qcode(0x0D) == "w" && KeyMap.qcode(0x01) == "s" && KeyMap.qcode(0x02) == "d")
        #expect(KeyMap.qcode(0x7A) == "f1" && KeyMap.qcode(0x0F) == "r" && KeyMap.qcode(0x35) == "esc")
        #expect(KeyMap.qcode(0x7E) == "up" && KeyMap.qcode(0x24) == "ret" && KeyMap.qcode(0x31) == "spc")
        #expect(KeyMap.qcode(0x3F) == nil)     // kVK_Function: never sent
        #expect(KeyMap.qcode(0xFF) == nil)
    }

    @Test func modifiersAgreeWithTheTable() {
        #expect(KeyMap.modifiers.count == 8)
        #expect(Set(KeyMap.modifiers.map(\.mask)).count == 8)
        for m in KeyMap.modifiers {
            #expect(KeyMap.table[m.keyCode] == m.qcode)
            #expect(KeyMap.isModifier(m.keyCode))
        }
        #expect(KeyMap.isModifier(KeyMap.capsLockKeyCode) && !KeyMap.isModifier(0x00))
        #expect(KeyMap.isReleaseChord(keyCode: 0x05, flags: KeyMap.controlFlag | KeyMap.optionFlag))
        #expect(KeyMap.isReleaseChord(keyCode: 0x05, flags: KeyMap.controlFlag | KeyMap.optionFlag | KeyMap.shiftFlag))
        #expect(!KeyMap.isReleaseChord(keyCode: 0x05, flags: KeyMap.controlFlag))
        #expect(!KeyMap.isReleaseChord(keyCode: 0x04, flags: KeyMap.controlFlag | KeyMap.optionFlag))
    }
}

/// A clock the tests move by hand.
final class TestClock: @unchecked Sendable {
    var now: TimeInterval = 1000
    func advance(_ s: TimeInterval) { now += s }
}

@Suite struct InputEncoderTests {
    func encoder() -> (InputEncoder, TestClock) {
        let c = TestClock()
        let e = InputEncoder(clock: { c.now })
        e.begin(flags: 0)
        return (e, c)
    }

    @Test func keysRepeatsAndStrayUps() {
        let (e, _) = encoder()
        #expect(e.keyCode(0x0D, down: true) == [.key(qcode: "w", down: true)])
        #expect(e.keyCode(0x0D, down: true, isRepeat: true) == [])        // auto-repeat dropped
        #expect(e.keyCode(0x0D, down: true) == [])                         // already held
        #expect(e.keyCode(0x00, down: false) == [])                        // never went down here
        #expect(e.keyCode(0x3F, down: true) == [])                         // fn: unmapped
        #expect(e.keyCode(0x38, down: true) == [])                         // shift: flagsChanged only
        #expect(e.keyCode(0x0D, down: false) == [.key(qcode: "w", down: false)])
        #expect(e.heldKeys.isEmpty)
    }

    @Test func coalescingAndFractions() {
        let (e, c) = encoder()
        #expect(e.motion(dx: 2.5, dy: -1) == [])
        #expect(e.flushDeadline == 1000 + InputEncoder.coalesceInterval)
        c.advance(0.003)
        #expect(e.motion(dx: 2.5, dy: -1) == [])
        #expect(e.tick() == [])                                            // not due yet
        c.advance(0.006)
        #expect(e.tick() == [.rel(axis: "x", value: 5), .rel(axis: "y", value: -2)])
        #expect(e.flushDeadline == nil)
        // the fraction carries over; a motion arriving after the interval goes out at once
        #expect(e.motion(dx: 0.75, dy: 0) == [])
        c.advance(0.010)
        #expect(e.motion(dx: 0.75, dy: 0) == [.rel(axis: "x", value: 1)])  // 1.5 → 1, 0.5 left
        #expect(e.motion(dx: 0.5, dy: 0) == [])
        #expect(e.flush() == [.rel(axis: "x", value: 1)])                  // 0.5 + 0.5
        // 100 motions within one interval: one pair
        for _ in 0..<100 { _ = e.motion(dx: 1, dy: 1) }
        c.advance(0.008)
        #expect(e.tick() == [.rel(axis: "x", value: 100), .rel(axis: "y", value: 100)])
    }

    /// The debugging mode's pointer: the last position of 8 ms counts, only what changed is sent, a press comes after it.
    @Test func positions() {
        let (e, c) = encoder()
        #expect(e.position(x: 0.1, y: 0.1) == [])
        #expect(e.position(x: 0.5, y: 1) == [])
        c.advance(0.009)
        #expect(e.tick() == [.abs(axis: "x", value: 16384), .abs(axis: "y", value: 0x7fff)])
        #expect(e.position(x: 0.5, y: 0) == [] && e.flushDeadline != nil)
        #expect(e.button("left", down: true) == [.abs(axis: "y", value: 0), .button(name: "left", down: true)])
        #expect(e.position(x: 0.5, y: 0) == [])
        #expect(e.releaseAll() == [.button(name: "left", down: false)])          // it is there already
        #expect(e.position(x: -3, y: 7) == [])                                    // beside the picture: its edge
        #expect(e.flush() == [.abs(axis: "x", value: 0), .abs(axis: "y", value: 0x7fff)])
        e.begin(flags: 0)                                                         // another capture: sent anew
        _ = e.position(x: 0, y: 1)
        #expect(e.flush() == [.abs(axis: "x", value: 0), .abs(axis: "y", value: 0x7fff)])
    }

    @Test func motionBeforeKeyKeepsOrder() {
        let (e, _) = encoder()
        _ = e.motion(dx: 7, dy: 0)
        #expect(e.keyCode(0x01, down: true) == [.rel(axis: "x", value: 7), .key(qcode: "s", down: true)])
        _ = e.motion(dx: 0, dy: 3)
        #expect(e.button("left", down: true) == [.rel(axis: "y", value: 3), .button(name: "left", down: true)])
        _ = e.motion(dx: -4, dy: 0)
        #expect(e.flagsChanged(0x0002 | KeyMap.shiftFlag) == [.rel(axis: "x", value: -4), .key(qcode: "shift", down: true)])
    }

    @Test func releaseAllSendsUpsForExactlyTheHeldSet() {
        let (e, _) = encoder()
        _ = e.keyCode(0x0D, down: true)                  // w
        _ = e.keyCode(0x00, down: true)                  // a
        _ = e.keyCode(0x00, down: false)                 // a up again: not held any more
        _ = e.flagsChanged(0x0001 | KeyMap.controlFlag)  // ctrl
        _ = e.button("right", down: true)
        _ = e.motion(dx: 3, dy: 0)
        let r = e.releaseAll()
        #expect(r == [.rel(axis: "x", value: 3), .button(name: "right", down: false),
                      .key(qcode: "w", down: false), .key(qcode: "ctrl", down: false)])
        #expect(e.heldKeys.isEmpty && e.heldButtons.isEmpty && e.flushDeadline == nil)
        #expect(e.releaseAll() == [])                    // a second release sends nothing
        #expect(e.keyCode(0x0D, down: false) == [])      // the host's late key-up is dropped
    }

    @Test func flagsDiffedPerModifier() {
        let (e, _) = encoder()
        // left shift, then right shift too, then left released: per-key ups and downs
        #expect(e.flagsChanged(0x0002 | KeyMap.shiftFlag) == [.key(qcode: "shift", down: true)])
        #expect(e.flagsChanged(0x0006 | KeyMap.shiftFlag) == [.key(qcode: "shift_r", down: true)])
        #expect(e.flagsChanged(0x0004 | KeyMap.shiftFlag) == [.key(qcode: "shift", down: false)])
        // two bits changing in one event (a lost event) still give both
        #expect(e.flagsChanged(0x0020 | 0x0010 | KeyMap.optionFlag | KeyMap.commandFlag)
                == [.key(qcode: "shift_r", down: false), .key(qcode: "meta_r", down: true), .key(qcode: "alt", down: true)])
        #expect(e.flagsChanged(0) == [.key(qcode: "meta_r", down: false), .key(qcode: "alt", down: false)])
        // caps lock: a tap per change of the lock state
        let tap: [InputEvent] = [.key(qcode: "caps_lock", down: true), .key(qcode: "caps_lock", down: false)]
        #expect(e.flagsChanged(KeyMap.capsLockFlag) == tap)
        #expect(e.flagsChanged(0) == tap)
    }

    @Test func modifiersHeldBeforeTheCaptureAreNotReleased() {
        let c = TestClock()
        let e = InputEncoder(clock: { c.now })
        e.begin(flags: 0x0008 | KeyMap.commandFlag)        // ⌘ was down when the capture began
        #expect(e.flagsChanged(0) == [])                    // its release is not sent
        #expect(e.flagsChanged(0x0008 | KeyMap.commandFlag) == [.key(qcode: "meta_l", down: true)])
        #expect(e.releaseAll() == [.key(qcode: "meta_l", down: false)])
    }

    @Test func buttonsAndWheel() {
        let (e, _) = encoder()
        #expect(InputEncoder.buttonName(0) == "left" && InputEncoder.buttonName(1) == "right" && InputEncoder.buttonName(2) == "middle")
        #expect(InputEncoder.buttonName(9) == nil)
        #expect(e.button("left", down: false) == [])       // the capture's own click: its up is dropped
        #expect(e.button("left", down: true).count == 1)
        #expect(e.button("left", down: true) == [])
        let notch: [InputEvent] = [.button(name: "wheel-up", down: true), .button(name: "wheel-up", down: false)]
        #expect(e.scroll(dx: 0, dy: 1, precise: false) == notch)
        #expect(e.scroll(dx: 0, dy: -3, precise: false) == [.button(name: "wheel-down", down: true), .button(name: "wheel-down", down: false)])
        #expect(e.scroll(dx: 0, dy: 5, precise: true) == [])
        #expect(e.scroll(dx: 0, dy: 8, precise: true) == notch)          // 13 ≥ 12: one notch, 1 left
        #expect(e.scroll(dx: -12, dy: 0, precise: true) == [.button(name: "wheel-right", down: true), .button(name: "wheel-right", down: false)])
        #expect(!e.heldButtons.contains("wheel-up"))
    }

    @Test func eventJSONIsLaunchPysEncoding() {
        // launch.py Qmp.key / rel / button (json.dumps)
        #expect(InputEvent.key(qcode: "f1", down: true).json.pythonText
                == #"{"type": "key", "data": {"down": true, "key": {"type": "qcode", "data": "f1"}}}"#)
        #expect(InputEvent.rel(axis: "x", value: -5).json.pythonText == #"{"type": "rel", "data": {"axis": "x", "value": -5}}"#)
        #expect(InputEvent.abs(axis: "y", value: 32767).json.pythonText == #"{"type": "abs", "data": {"axis": "y", "value": 32767}}"#)
        #expect(InputEvent.button(name: "wheel-up", down: false).json.pythonText
                == #"{"type": "btn", "data": {"down": false, "button": "wheel-up"}}"#)
    }
}

@Suite struct PollSchedulerTests {
    @Test func tenHertzAtNineMilliseconds() {
        var s = PollScheduler()
        #expect(s.period == 0.1)                              // before the first dump
        for _ in 0..<10 { s.record(cost: 0.009) }
        #expect(abs(s.period - 0.1) < 1e-9)
        #expect(abs(s.delay(after: 0.009) - 0.091) < 1e-9)
        #expect(s.duty <= 0.1 + 1e-9)
    }

    @Test func slowDumpsStretchThePeriodToTheBudget() {
        var s = PollScheduler()
        for _ in 0..<30 { s.record(cost: 0.030) }
        #expect(abs(s.period - 0.3) < 1e-6)                  // 30 ms at 10 %
        #expect(abs(s.duty - 0.1) < 1e-6)
        var cap = PollScheduler()
        for _ in 0..<30 { cap.record(cost: 0.5) }
        #expect(cap.period == 2.0 && cap.duty == 0.25)        // capped: the picture still updates
        #expect(cap.delay(after: 3) == 0)
    }

    @Test func spikesBackOffQuicklyAndRecoverSlowly() {
        var s = PollScheduler()
        for _ in 0..<10 { s.record(cost: 0.010) }
        s.record(cost: 0.050)
        #expect(abs((s.cost ?? 0) - 0.030) < 1e-9)           // half way at once
        #expect(abs(s.period - 0.3) < 1e-6)
        s.record(cost: 0.010)
        #expect(abs((s.cost ?? 0) - 0.024) < 1e-9)           // 0.03 + 0.3 × (0.01 − 0.03)
        for _ in 0..<40 { s.record(cost: 0.010) }
        #expect(abs(s.period - 0.1) < 1e-3)
        #expect(s.samples == 52 && s.lastCost == 0.010)
    }

    /// The debugging mode looks less often the longer the picture stands still, the other modes always the same.
    @Test func aStillPictureIsLookedAtLessOften() {
        var s = PollScheduler(minPeriod: 0.04, maxPeriod: 1, budget: 0.5, rests: true)
        for _ in 0..<10 { s.record(cost: 0.009) }
        #expect(s.period(still: 0) == 0.04 && s.period(still: 0.1) == 0.04)
        #expect(s.period(still: 2) == 0.5 && s.period(still: 60) == 1)
        #expect(abs(s.delay(after: 0.009, still: 2) - 0.491) < 1e-9 && s.delay(after: 0.009) == s.delay(after: 0.009, still: 0))
        var other = PollScheduler()
        for _ in 0..<10 { other.record(cost: 0.030) }
        #expect(other.period(still: 60) == other.period)
    }
}

@Suite struct PPMDigestTests {
    @Test func digestFollowsPixelsAndSize() throws {
        let a = try PPMImage(data: Data("P6\n2 1\n255\n".utf8) + Data([1, 2, 3, 4, 5, 6]))
        let b = try PPMImage(data: Data("P6 # same pixels\n2 1\n255\n".utf8) + Data([1, 2, 3, 4, 5, 6]))
        let c = try PPMImage(data: Data("P6\n2 1\n255\n".utf8) + Data([1, 2, 3, 4, 5, 7]))
        let d = try PPMImage(data: Data("P6\n1 2\n255\n".utf8) + Data([1, 2, 3, 4, 5, 6]))
        #expect(a.digest == b.digest)
        #expect(a.digest != c.digest && a.digest != d.digest)
    }

    @Test func changedFraction() throws {
        let w = 10, h = 10
        func img(_ f: (Int) -> UInt8) throws -> PPMImage {
            try PPMImage(data: Data("P6\n\(w) \(h)\n255\n".utf8) + Data((0..<(w * h)).flatMap { i in [f(i), f(i), f(i)] }))
        }
        let base = try img { _ in 100 }
        #expect(base.changedFraction(vs: base) == 0)
        #expect(base.changedFraction(vs: try img { _ in 110 }) == 0)                  // under the threshold
        #expect(base.changedFraction(vs: try img { $0 < 25 ? 200 : 100 }) == 0.25)
        #expect(base.changedFraction(vs: try PPMImage(data: Data("P6\n1 1\n255\n".utf8) + Data([0, 0, 0]))) == 1)
        #expect(try PPMImage(data: base.ppmData) == base)
    }
}
