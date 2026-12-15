import Foundation

/// macOS virtual key codes (kVK_*, Carbon HIToolbox Events.h) to QEMU QKeyCode names (qapi/ui.json), our own
/// table. Positional, like QEMU's Cocoa window: the US ANSI key at that place, whatever the host layout prints.
/// The modifier keys are listed too; the embedded capture sends them from flagsChanged (diffed per key, see
/// `KeyMap.modifiers`), never from keyDown.
public enum KeyMap {
    public static let table: [UInt16: String] = [
        // letters
        0x00: "a", 0x0B: "b", 0x08: "c", 0x02: "d", 0x0E: "e", 0x03: "f", 0x05: "g", 0x04: "h", 0x22: "i",
        0x26: "j", 0x28: "k", 0x25: "l", 0x2E: "m", 0x2D: "n", 0x1F: "o", 0x23: "p", 0x0C: "q", 0x0F: "r",
        0x01: "s", 0x11: "t", 0x20: "u", 0x09: "v", 0x0D: "w", 0x07: "x", 0x10: "y", 0x06: "z",
        // digits row
        0x12: "1", 0x13: "2", 0x14: "3", 0x15: "4", 0x17: "5", 0x16: "6", 0x1A: "7", 0x1C: "8", 0x19: "9",
        0x1D: "0", 0x1B: "minus", 0x18: "equal",
        // punctuation
        0x21: "bracket_left", 0x1E: "bracket_right", 0x29: "semicolon", 0x27: "apostrophe", 0x32: "grave_accent",
        0x2A: "backslash", 0x2B: "comma", 0x2F: "dot", 0x2C: "slash",
        0x0A: "less",            // ISO section key (between left shift and Z on ISO boards)
        // editing and whitespace
        0x24: "ret", 0x30: "tab", 0x31: "spc", 0x33: "backspace", 0x35: "esc", 0x75: "delete",
        0x72: "insert",          // kVK_Help: the Insert key of a PC keyboard on a Mac
        // navigation
        0x73: "home", 0x77: "end", 0x74: "pgup", 0x79: "pgdn",
        0x7B: "left", 0x7C: "right", 0x7D: "down", 0x7E: "up",
        // function keys
        0x7A: "f1", 0x78: "f2", 0x63: "f3", 0x76: "f4", 0x60: "f5", 0x61: "f6", 0x62: "f7", 0x64: "f8",
        0x65: "f9", 0x6D: "f10", 0x67: "f11", 0x6F: "f12", 0x69: "f13", 0x6B: "f14", 0x71: "f15", 0x6A: "f16",
        0x40: "f17", 0x4F: "f18", 0x50: "f19", 0x5A: "f20",
        // keypad
        0x52: "kp_0", 0x53: "kp_1", 0x54: "kp_2", 0x55: "kp_3", 0x56: "kp_4", 0x57: "kp_5", 0x58: "kp_6",
        0x59: "kp_7", 0x5B: "kp_8", 0x5C: "kp_9", 0x41: "kp_decimal", 0x43: "kp_multiply", 0x45: "kp_add",
        0x4B: "kp_divide", 0x4E: "kp_subtract", 0x4C: "kp_enter", 0x51: "kp_equals",
        0x47: "num_lock",        // kVK_ANSI_KeypadClear
        // JIS and media
        0x5D: "yen", 0x5E: "ro", 0x66: "lang2", 0x68: "lang1",
        0x48: "volumeup", 0x49: "volumedown", 0x4A: "audiomute",
        0x6E: "compose",         // kVK_ContextualMenu (the PC menu key)
        // modifiers (sent from flagsChanged)
        0x38: "shift", 0x3C: "shift_r", 0x3B: "ctrl", 0x3E: "ctrl_r", 0x3A: "alt", 0x3D: "alt_r",
        0x37: "meta_l", 0x36: "meta_r", 0x39: "caps_lock",
    ]

    public static func qcode(_ keyCode: UInt16) -> String? { table[keyCode] }

    /// A modifier key and its device-dependent bit in NSEvent.modifierFlags / CGEventFlags (IOKit
    /// NX_DEVICE*KEYMASK). Diffing these bits per key tells left and right apart and survives a lost event.
    public struct Modifier: Sendable, Equatable {
        public let keyCode: UInt16
        public let qcode: String
        public let mask: UInt
    }

    public static let modifiers: [Modifier] = [
        Modifier(keyCode: 0x3B, qcode: "ctrl", mask: 0x0001),
        Modifier(keyCode: 0x38, qcode: "shift", mask: 0x0002),
        Modifier(keyCode: 0x3C, qcode: "shift_r", mask: 0x0004),
        Modifier(keyCode: 0x37, qcode: "meta_l", mask: 0x0008),
        Modifier(keyCode: 0x36, qcode: "meta_r", mask: 0x0010),
        Modifier(keyCode: 0x3A, qcode: "alt", mask: 0x0020),
        Modifier(keyCode: 0x3D, qcode: "alt_r", mask: 0x0040),
        Modifier(keyCode: 0x3E, qcode: "ctrl_r", mask: 0x2000),
    ]
    /// All the device-dependent modifier bits above.
    public static let deviceMask: UInt = 0x207F

    /// The device-independent flag of a modifier (both sides share it).
    public static func independentFlag(_ m: Modifier) -> UInt {
        switch m.qcode {
        case "ctrl", "ctrl_r": return controlFlag
        case "shift", "shift_r": return shiftFlag
        case "alt", "alt_r": return optionFlag
        default: return commandFlag
        }
    }

    public static let capsLockKeyCode: UInt16 = 0x39
    /// NSEvent.ModifierFlags.capsLock: a lock state, not a held key.
    public static let capsLockFlag: UInt = 1 << 16

    // device-independent flags (NSEvent.ModifierFlags), for the release chord
    public static let shiftFlag: UInt = 1 << 17
    public static let controlFlag: UInt = 1 << 18
    public static let optionFlag: UInt = 1 << 19
    public static let commandFlag: UInt = 1 << 20

    /// ⌃⌥G (positional G, as QEMU's window) releases the capture.
    public static let releaseKeyCode: UInt16 = 0x05
    public static func isReleaseChord(keyCode: UInt16, flags: UInt) -> Bool {
        keyCode == releaseKeyCode && flags & controlFlag != 0 && flags & optionFlag != 0
    }

    public static func isModifier(_ keyCode: UInt16) -> Bool {
        keyCode == capsLockKeyCode || modifiers.contains { $0.keyCode == keyCode }
    }
}
