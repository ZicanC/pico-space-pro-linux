import AppKit
import PSLSimCore

/// The embedded picture's keyboard and mouse capture.
///
/// begin: hide the cursor, decouple it from the mouse (CGAssociateMouseAndMouseCursorPosition(0)) and install a
/// local event monitor that swallows every key and mouse event and feeds it to the InputEncoder; the encoder's
/// events go to `sink` (the tools channel). Release happens on ⌃⌥G, when the app or the window loses focus, when
/// the window closes, on screen lock, display or system sleep and fast user switching (these need not deactivate
/// the app), and when the model calls `release` (the session left ready, 停止). Every release path runs
/// the encoder's releaseAll first, so no key or button stays down in the guest, then restores the cursor.
///
/// Debugging mode (`place` given): the cursor stays the user's own. Where it is over the picture is sent as a position,
/// presses and the wheel only when they are over the picture, all keys. A press beside the picture releases and goes to
/// the app as usual.
@MainActor
public final class CaptureController {
    public enum Reason: String, Sendable {
        case chord, appInactive, focusLost, windowClosed, sessionLeftReady, stopped, button, screenLocked, pressedBeside
    }

    public private(set) var active = false
    public private(set) var lastRelease: Reason?
    public let encoder: InputEncoder
    private let sink: ([InputEvent]) -> Void
    private let onChange: (Bool) -> Void
    /// false in tests: no cursor, no monitor, no notifications; events go through `handle` directly
    private let hardware: Bool
    private var monitor: Any?
    private var observers: [NSObjectProtocol] = []
    private var workspaceObservers: [NSObjectProtocol] = []
    private var cursorHidden = false
    private var flushPending = false
    /// Where an event is in the picture, 0 ... 1 from the top left, beyond that outside; nil: another window, no picture.
    public typealias Place = (NSEvent) -> CGPoint?
    private var place: Place?

    /// In the picture, not on the bars beside it.
    static func over(_ p: CGPoint) -> Bool { (0...1).contains(p.x) && (0...1).contains(p.y) }

    public static let eventMask: NSEvent.EventTypeMask = [
        .keyDown, .keyUp, .flagsChanged, .mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged,
        .leftMouseDown, .leftMouseUp, .rightMouseDown, .rightMouseUp, .otherMouseDown, .otherMouseUp, .scrollWheel,
    ]

    public init(hardware: Bool = true, encoder: InputEncoder = InputEncoder(),
                sink: @escaping ([InputEvent]) -> Void, onChange: @escaping (Bool) -> Void = { _ in }) {
        self.hardware = hardware
        self.encoder = encoder
        self.sink = sink
        self.onChange = onChange
    }

    /// Whether a capture may start: only while the app is active and its window is key. Decoupling the mouse
    /// (CGAssociateMouseAndMouseCursorPosition) is system-wide, and a capture started in the background would get
    /// no resign-active or resign-key notification to end it, so the user's own cursor would stay frozen.
    public static func mayBegin(appActive: Bool, windowKey: Bool?) -> Bool {
        appActive && (windowKey ?? true)
    }

    /// `flags`: the host's modifier flags right now (held modifiers count as not held in the guest).
    /// Returns false (and captures nothing) when `mayBegin` says no.
    @discardableResult
    public func begin(window: NSWindow?, flags: UInt, place: Place? = nil) -> Bool {
        guard !active else { return true }
        if hardware, !Self.mayBegin(appActive: NSApp.isActive, windowKey: window.map { $0.isKeyWindow }) {
            return false
        }
        active = true
        self.place = place
        lastRelease = nil
        encoder.begin(flags: flags)
        if hardware {
            window?.acceptsMouseMovedEvents = true
            if place == nil {
                NSCursor.hide()
                cursorHidden = true
                CGAssociateMouseAndMouseCursorPosition(0)
            }
            monitor = NSEvent.addLocalMonitorForEvents(matching: Self.eventMask) { [weak self] e in
                let swallow = MainActor.assumeIsolated { self?.consume(e) ?? false }
                return swallow ? nil : e
            }
            let nc = NotificationCenter.default
            observers.append(nc.addObserver(forName: NSApplication.didResignActiveNotification, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.release(.appInactive) }
            })
            let wc = NSWorkspace.shared.notificationCenter
            for name in [NSWorkspace.sessionDidResignActiveNotification, NSWorkspace.screensDidSleepNotification,
                         NSWorkspace.willSleepNotification] {
                workspaceObservers.append(wc.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                    MainActor.assumeIsolated { self?.release(.screenLocked) }
                })
            }
            // the screen lock itself (⌃⌘Q) is only a distributed notification
            workspaceObservers.append(DistributedNotificationCenter.default().addObserver(
                forName: NSNotification.Name("com.apple.screenIsLocked"), object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.release(.screenLocked) }
            })
            if let window {
                observers.append(nc.addObserver(forName: NSWindow.didResignKeyNotification, object: window, queue: .main) { [weak self] _ in
                    MainActor.assumeIsolated { self?.release(.focusLost) }
                })
                observers.append(nc.addObserver(forName: NSWindow.willCloseNotification, object: window, queue: .main) { [weak self] _ in
                    MainActor.assumeIsolated { self?.release(.windowClosed) }
                })
            }
        }
        onChange(true)
        return true
    }

    /// The monitor's handler: nil (swallowed) for every event it takes while captured.
    public func handle(_ e: NSEvent) -> NSEvent? { consume(e) ? nil : e }

    private func consume(_ e: NSEvent) -> Bool {
        guard active else { return false }
        switch e.type {
        case .keyDown:
            if KeyMap.isReleaseChord(keyCode: e.keyCode, flags: UInt(e.modifierFlags.rawValue)) {
                release(.chord)
                return true
            }
            sink(encoder.keyCode(e.keyCode, down: true, isRepeat: e.isARepeat))
        case .keyUp:
            sink(encoder.keyCode(e.keyCode, down: false))
        case .flagsChanged:
            sink(encoder.flagsChanged(UInt(e.modifierFlags.rawValue), keyCode: e.keyCode))
        case .mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged,
             .leftMouseDown, .rightMouseDown, .otherMouseDown, .leftMouseUp, .rightMouseUp, .otherMouseUp, .scrollWheel:
            return place == nil ? relative(e) : pointed(e)
        default:
            return false
        }
        return true
    }

    /// The mouse in the debugging mode: a position in the picture.
    private func pointed(_ e: NSEvent) -> Bool {
        let p = place?(e)
        let over = p.map(Self.over) ?? false
        let held = !encoder.heldButtons.isEmpty
        if let p, over || held { sink(encoder.position(x: p.x, y: p.y)) }
        switch e.type {
        case .leftMouseDown, .rightMouseDown, .otherMouseDown:
            guard over else {
                release(.pressedBeside)
                return false
            }
            if let b = InputEncoder.buttonName(e.buttonNumber) { sink(encoder.button(b, down: true)) }
        case .leftMouseUp, .rightMouseUp, .otherMouseUp:
            guard let b = InputEncoder.buttonName(e.buttonNumber), encoder.heldButtons.contains(b) else { return false }
            sink(encoder.button(b, down: false))
        case .scrollWheel:
            guard over else { return false }
            sink(encoder.scroll(dx: Double(e.scrollingDeltaX), dy: Double(e.scrollingDeltaY),
                                precise: e.hasPreciseScrollingDeltas))
        default:
            scheduleFlush()
        }
        return over || held
    }

    /// The mouse of the other modes: how far it moved.
    private func relative(_ e: NSEvent) -> Bool {
        switch e.type {
        case .mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged:
            sink(encoder.motion(dx: Double(e.deltaX), dy: Double(e.deltaY)))
            scheduleFlush()
        case .leftMouseDown, .rightMouseDown, .otherMouseDown:
            if let b = InputEncoder.buttonName(e.buttonNumber) { sink(encoder.button(b, down: true)) }
        case .leftMouseUp, .rightMouseUp, .otherMouseUp:
            if let b = InputEncoder.buttonName(e.buttonNumber) { sink(encoder.button(b, down: false)) }
        case .scrollWheel:
            sink(encoder.scroll(dx: Double(e.scrollingDeltaX), dy: Double(e.scrollingDeltaY),
                                precise: e.hasPreciseScrollingDeltas))
        default:
            return false
        }
        return true
    }

    /// Sends the coalesced motion when it is due (8 ms after the first motion still waiting).
    private func scheduleFlush() {
        guard !flushPending, let due = encoder.flushDeadline else { return }
        flushPending = true
        let delay = max(0, due - ProcessInfo.processInfo.systemUptime)
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.flushPending = false
                guard self.active else { return }
                self.sink(self.encoder.tick())
                self.scheduleFlush()
            }
        }
    }

    /// Every release path: releaseAll to the guest, then the monitor, the observers and the cursor.
    public func release(_ reason: Reason) {
        guard active else { return }
        active = false
        sink(encoder.releaseAll())
        if let m = monitor { NSEvent.removeMonitor(m) }
        monitor = nil
        for o in observers { NotificationCenter.default.removeObserver(o) }
        observers = []
        if !workspaceObservers.isEmpty {
            // three on NSWorkspace's centre, the last on the distributed one; removing from the wrong one is a no-op
            for o in workspaceObservers {
                NSWorkspace.shared.notificationCenter.removeObserver(o)
                DistributedNotificationCenter.default().removeObserver(o)
            }
        }
        workspaceObservers = []
        if hardware, place == nil {
            CGAssociateMouseAndMouseCursorPosition(1)
            if cursorHidden { NSCursor.unhide() }
        }
        cursorHidden = false
        place = nil
        lastRelease = reason
        onChange(false)
    }
}
