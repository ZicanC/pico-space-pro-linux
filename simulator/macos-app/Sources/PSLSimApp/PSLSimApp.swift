import AppKit
import PSLSimCore
import PSLSimUI
import SwiftUI

/// Quitting while a session runs: the guest powers down first (the launcher would stop anyway when its stdin
/// closes, but this way the app waits for it and QEMU never outlives the app).
final class AppDelegate: NSObject, NSApplicationDelegate {
    @MainActor static var model: SessionModel?

    func applicationDidFinishLaunching(_ notification: Notification) {
        // a bare executable (not the .app bundle) still gets a Dock icon and a menu bar
        NSApp.setActivationPolicy(.regular)
        NSApp.activate()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    @MainActor
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let m = AppDelegate.model, m.busy else { return .terminateNow }
        m.stopForQuit { NSApp.reply(toApplicationShouldTerminate: true) }
        return .terminateLater
    }
}

@main
struct PSLSimApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    // the App value is created once; no @State (the Command Line Tools have no SwiftUI macro plugin)
    private let model: SessionModel

    init() {
        let m = SessionModel()
        model = m
        AppDelegate.model = m
    }

    var body: some Scene {
        WindowGroup {
            ContentView(model: model)
        }
        .windowToolbarStyle(.unified)
        .commands {
            CommandGroup(replacing: .newItem) {}
        }
    }
}
