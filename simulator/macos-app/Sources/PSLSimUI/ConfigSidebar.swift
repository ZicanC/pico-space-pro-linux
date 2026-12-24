import AppKit
import PSLSimCore
import SwiftUI

/// 设备配置: mode, desktop, link, size, advanced options, the repo. Options that do not apply are disabled, as launch.py
/// would ignore them; everything is locked while a session runs.
public struct ConfigSidebar: View {
    @Bindable var model: SessionModel
    private var customSize: String {
        get { model.customSize }
        nonmutating set { model.customSize = newValue }
    }

    public init(model: SessionModel) { self.model = model }

    private var presets: [String] { LaunchOptions.sizePresets[model.options.mode] ?? [] }
    /// The text field shows for 自定义, and for a size that is no preset (one typed earlier, or another mode's).
    private var showCustom: Bool { model.customSizeSelected || !presets.contains(model.options.size) }
    private var sizeLabel: String { model.options.mode == .full ? S.sizeFull : S.sizeFast }
    private var sizeError: String? {
        do { return try LaunchOptions.checkSize(mode: model.options.mode, size: model.options.size).note } catch { return "\(error)" }
    }

    public var body: some View {
        Form {
            Section(S.modeSection) {
                Picker(S.modeSection, selection: Binding(get: { model.options.mode }, set: { model.setMode($0) })) {
                    Text(S.modeFast).tag(SimMode.fast)
                    Text(S.modeFull).tag(SimMode.full)
                    Text(S.modeDebug).tag(SimMode.debug)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                Text(S.modeHelp(model.options.mode))
                    .font(.caption).foregroundStyle(.secondary)
            }

            Section(S.desktopSection) {
                Picker(S.desktopSection, selection: Binding(get: { model.options.desktopApplies ? model.options.desktop : .shell },
                                                            set: { model.options.desktop = $0 })) {
                    Text(S.desktopShell).tag(SimDesktop.shell)
                    Text(S.desktopClassic).tag(SimDesktop.classic)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .disabled(!model.options.desktopApplies)
                Text(!model.options.desktopApplies ? S.desktopDebugOnly
                     : model.options.desktop == .shell ? S.desktopShellHelp : S.desktopClassicHelp)
                    .font(.caption).foregroundStyle(.secondary)
                Toggle(S.setup, isOn: Binding(get: { model.options.setupApplies && model.options.setup },
                                              set: { model.options.setup = $0 }))
                    .disabled(!model.options.setupApplies)
                Text(model.options.setupApplies ? S.setupHelp : S.setupOnlyShell)
                    .font(.caption).foregroundStyle(.secondary)
            }

            Section(S.linkSection) {
                Picker(S.linkSection, selection: $model.options.link) {
                    ForEach(SimLink.allCases, id: \.self) { Text(S.linkName($0)).tag($0) }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .disabled(!model.options.linkApplies)
                if model.options.linkApplies {
                    LabeledContent(S.linkResolution, value: model.options.link.resolution.replacingOccurrences(of: "x", with: " × "))
                        .font(.caption)
                } else {
                    Text(S.linkOnlyFull).font(.caption).foregroundStyle(.secondary)
                }
            }

            Section(sizeLabel) {
                Picker(sizeLabel, selection: Binding(
                    get: { showCustom ? S.sizeCustom : model.options.size },
                    set: { v in
                        if v == S.sizeCustom {
                            model.customSizeSelected = true
                            customSize = model.options.size
                        } else {
                            model.customSizeSelected = false
                            customSize = ""
                            model.options.size = v
                        }
                    })) {
                    ForEach(presets, id: \.self) { Text($0.replacingOccurrences(of: "x", with: " × ")).tag($0) }
                    Text(S.sizeCustom).tag(S.sizeCustom)
                }
                .labelsHidden()
                if showCustom {
                    TextField(S.sizePlaceholder, text: Binding(
                        get: { customSize.isEmpty ? model.options.size : customSize },
                        set: { customSize = $0; model.options.size = $0.trimmingCharacters(in: .whitespaces) }))
                        .textFieldStyle(.roundedBorder)
                }
                if let e = sizeError {
                    Text(e).font(.caption).foregroundStyle(.orange)
                }
            }

            Section(S.advanced) {
                Picker(S.smp, selection: $model.options.smp) {
                    ForEach(choices(LaunchOptions.smpChoices, model.options.smp), id: \.self) { Text("\($0)").tag($0) }
                }
                Picker(S.mem, selection: $model.options.mem) {
                    ForEach(choices(LaunchOptions.memChoices, model.options.mem), id: \.self) { Text("\($0 / 1024) GB").tag($0) }
                }
                Picker(S.accel, selection: $model.options.accel) {
                    Text("HVF").tag(SimAccel.hvf)
                    Text("TCG").tag(SimAccel.tcg)
                }
                .disabled(!model.options.accelApplies)
                if !model.options.accelApplies {
                    Text(S.accelFastNote).font(.caption).foregroundStyle(.secondary)
                }
                Toggle(S.noTap, isOn: $model.options.noTap)
                    .disabled(!model.options.noTapApplies)
                Stepper(value: $model.options.readyTimeout, in: 60...1800, step: 60) {
                    LabeledContent(S.readyTimeout, value: "\(model.options.readyTimeout) \(S.seconds)")
                }
                Picker(S.display, selection: $model.options.display) {
                    Text(S.displayCocoa).tag(SimDisplay.cocoa)
                    Text(S.displayNone).tag(SimDisplay.none)
                }
                Text(model.options.mode == .debug ? S.debugDisplayHelp : S.displayHelp).font(.caption).foregroundStyle(.secondary)
                Toggle(S.fake, isOn: $model.useFake)
            }

            Section(S.repoSection) {
                if let r = model.repo {
                    Text(r.root.path).font(.caption.monospaced()).textSelection(.enabled).lineLimit(3)
                } else {
                    Text(S.repoMissing).font(.caption).foregroundStyle(.orange)
                }
                Button(S.repoChoose) { chooseRepo() }
            }
        }
        .formStyle(.grouped)
        .disabled(model.running)
        .overlay(alignment: .bottom) {
            if model.running {
                Text(S.lockedWhileRunning).font(.caption).foregroundStyle(.secondary).padding(6)
            }
        }
    }

    private func choices(_ base: [Int], _ cur: Int) -> [Int] {
        base.contains(cur) ? base : (base + [cur]).sorted()
    }

    private func chooseRepo() {
        let p = NSOpenPanel()
        p.canChooseDirectories = true
        p.canChooseFiles = false
        p.allowsMultipleSelection = false
        if p.runModal() == .OK, let u = p.url { model.setRepo(u) }
    }
}
