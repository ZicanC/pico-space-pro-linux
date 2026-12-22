import PSLSimCore
import SwiftUI

public enum MainTab: String, CaseIterable, Hashable {
    case status, screen, performance, desktop, errors, log
}

/// The main window: 设备配置 on the left, the tabs on the right, 启动 / 停止 / 切到设备窗口 / 捕获键鼠 and the
/// preview buttons in the toolbar.
public struct ContentView: View {
    @Bindable var model: SessionModel

    public init(model: SessionModel) { self.model = model }

    public var body: some View {
        NavigationSplitView {
            ConfigSidebar(model: model)
                .navigationSplitViewColumnWidth(min: 260, ideal: 300, max: 380)
        } detail: {
            TabView(selection: $model.tab) {
                StatusView(model: model).tabItem { Text(S.tabStatus) }.tag(MainTab.status)
                EmbeddedScreen(model: model).tabItem { Text(S.tabScreen) }.tag(MainTab.screen)
                PerformanceView(model: model).tabItem { Text(S.tabPerformance) }.tag(MainTab.performance)
                DesktopPanel(model: model).tabItem { Text(S.tabDesktop) }.tag(MainTab.desktop)
                ErrorsView(model: model).tabItem { Text(errorsTitle) }.tag(MainTab.errors)
                LogView(model: model).tabItem { Text(S.tabLog) }.tag(MainTab.log)
            }
            .padding(.top, 4)
        }
        .navigationTitle(S.appTitle)
        .navigationSubtitle(model.phaseText)
        .toolbar {
            ToolbarItemGroup(placement: .primaryAction) {
                Button {
                    model.start()
                } label: {
                    Label(S.start, systemImage: "play.fill")
                }
                .disabled(model.running || model.profileRunning)
                Button {
                    model.stop()
                } label: {
                    Label(model.stopping ? S.stopping : S.stop, systemImage: "stop.fill")
                }
                .disabled(!model.running || model.stopping)
                Button {
                    model.activateQemu()
                } label: {
                    Label(S.showQemu, systemImage: "macwindow")
                }
                .help(model.isDebug ? S.debugWindowHint : S.qemuHint)
                .disabled(!model.canActivateQemu)
                Button {
                    if model.canRelease { model.releaseCapture() } else { model.tab = .screen; model.beginCapture(window: nil) }
                } label: {
                    Label(model.canRelease ? S.captureRelease : S.capture, systemImage: model.captured ? "keyboard.badge.ellipsis" : "keyboard")
                }
                .help(model.isDebug ? S.debugCaptureHint : S.captureHint)
                .disabled(!model.canCapture && !model.canRelease)
            }
            ToolbarItem(placement: .principal) {
                PreviewControls(model: model)
            }
        }
        .frame(minWidth: 900, minHeight: 560)
    }

    private var errorsTitle: String {
        let n = model.errors.count + (model.failureText == nil ? 0 : 1)
        return n > 0 ? "\(S.tabErrors)（\(n)）" : S.tabErrors
    }
}
