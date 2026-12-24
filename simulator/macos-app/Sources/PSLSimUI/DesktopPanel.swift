import PSLSimCore
import SwiftUI

/// 空间桌面: F1 视角/应用 (confirmed through live.json input.mode), R 回到起点, F2 what points (input.points), the
/// headset's keys while the shell runs, the head pose and the read-only window list from windows.txt. In the debugging
/// mode there is no input bridge: the ⌃⌥ keys instead.
public struct DesktopPanel: View {
    var model: SessionModel

    public init(model: SessionModel) { self.model = model }

    private var live: LiveDoc? { model.currentLive }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                if model.isDebug { debugKeys } else { bridge }
                windows
            }
            .padding()
        }
    }

    private var debugKeys: some View {
        GroupBox(S.debugKeysTitle) {
            VStack(alignment: .leading, spacing: 8) {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 104), spacing: 8)], alignment: .leading, spacing: 8) {
                    ForEach(S.debugKeys, id: \.qcode) { k in
                        Button { model.chord(k.qcode) } label: { Text(k.text).frame(maxWidth: .infinity) }
                    }
                }
                .disabled(!model.ready)
                Text(S.debugKeysHint).font(.caption).foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var bridge: some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 12) {
                    LabeledContent(S.desktopMode) {
                        Text(modeName(live?.input.mode)).bold()
                    }
                    .fixedSize()
                    Button(S.toggleMode) { model.tap("f1") }
                    Button(S.home) { model.tap("r") }
                        .disabled(live?.input.mode == "app")
                }
                .disabled(!model.ready)
                HStack(spacing: 12) {
                    LabeledContent(S.pointsWith) {
                        Text(pointsName(live?.input.points)).bold()
                    }
                    .fixedSize()
                    Button(S.togglePoints) { model.tap("f2") }
                    if model.current?.desktop == "shell" {
                        Button(S.crownKey) { model.tap("h") }
                        Button(S.functionKey) { model.tap("j") }
                    }
                }
                .disabled(!model.ready || live?.input.mode == "app")
                if model.current?.desktop == "shell" {
                    HStack(spacing: 12) {
                        ForEach(S.shellKeys, id: \.qcode) { k in Button(k.text) { model.tap(k.qcode) } }
                    }
                    .disabled(!model.ready || live?.input.mode == "app")
                    Text(S.shellHint).font(.caption).foregroundStyle(.secondary)
                }
                Text(S.desktopHint).font(.caption).foregroundStyle(.secondary)
                Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 4) {
                    GridRow {
                        Text(S.head).foregroundStyle(.secondary)
                        Text(vec(live?.input.head)).monospacedDigit()
                    }
                    GridRow {
                        Text("\(S.yaw) / \(S.pitch)").foregroundStyle(.secondary)
                        Text("\(num(live?.input.yaw))° / \(num(live?.input.pitch))°").monospacedDigit()
                    }
                }
                .font(.caption)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var windows: some View {
        GroupBox(S.windowsList) {
            let ws = live?.windows ?? []
            if ws.isEmpty {
                Text(S.noWindows).foregroundStyle(.secondary).frame(maxWidth: .infinity, alignment: .leading)
            } else {
                Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 4) {
                    GridRow {
                        ForEach([S.colId, S.colAnchor, S.colPos, S.colWidth, S.colPixels, S.colOutput], id: \.self) {
                            Text($0).font(.caption.bold()).foregroundStyle(.secondary)
                        }
                    }
                    ForEach(ws) { w in
                        GridRow {
                            Text(w.id + (w.pinned == true ? S.pinned : ""))
                            Text(w.anchor ?? "—")
                            Text(vec(w.pos)).monospacedDigit()
                            Text(num(w.width, 2)).monospacedDigit()
                            Text(w.pixels ?? "—")
                            Text(w.output ?? "—")
                        }
                        .font(.caption)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private func modeName(_ m: String?) -> String {
        switch m {
        case "view": return S.modeView
        case "app": return S.modeApp
        default: return "—"
        }
    }

    private func pointsName(_ p: String?) -> String {
        switch p {
        case "controller": return S.pointsController
        case "hand": return S.pointsHand
        default: return "—"
        }
    }

    private func num(_ v: Double?, _ d: Int = 1) -> String { v.map { String(format: "%.\(d)f", $0) } ?? "—" }

    private func vec(_ v: [Double?]?) -> String {
        guard let v, !v.isEmpty else { return "—" }
        return v.map { num($0, 2) }.joined(separator: ", ")
    }
}
