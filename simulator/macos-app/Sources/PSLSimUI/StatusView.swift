import PSLSimCore
import SwiftUI

/// 状态: the phase with a progress bar, the failure text when the launcher exited early, the preview buttons, the
/// guest milestones and the session's settings.
public struct StatusView: View {
    var model: SessionModel

    public init(model: SessionModel) { self.model = model }

    static let order: [Phase] = [.preparing, .booting, .ready]

    private var progress: Double? {
        switch model.phase {
        case .preparing: return 0.15
        case .buildingQemu: return 0.3
        case .booting: return 0.6
        case .ready: return 1
        case .stopping: return 1
        default: return model.launching ? 0.05 : nil
        }
    }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                header
                if let f = model.failureText {
                    GroupBox {
                        VStack(alignment: .leading, spacing: 6) {
                            Text(f).font(.headline).foregroundStyle(.red)
                            Text(model.failureLines.joined(separator: "\n"))
                                .font(.caption.monospaced())
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                }
                if model.stale, model.session != nil, !model.running {
                    Text(S.staleSession).foregroundStyle(.orange)
                }
                GroupBox(S.previewLabel) {
                    VStack(alignment: .leading, spacing: 6) {
                        PreviewControls(model: model)
                        if model.current?.display == "cocoa" {
                            Label(model.isDebug ? S.debugWindowHint : S.qemuHint, systemImage: "cursorarrow.click.2").font(.caption).foregroundStyle(.secondary)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                milestones
                facts
            }
            .padding()
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(model.phaseText).font(.title2.bold())
                if model.current?.fake == true {
                    Text(S.fakeBadge).font(.caption.bold()).padding(.horizontal, 6).padding(.vertical, 2)
                        .background(.purple.opacity(0.2), in: Capsule())
                }
                Spacer()
                if let r = model.current?.ready_s {
                    Text("\(S.readyIn) \(String(format: "%.1f", r)) \(S.seconds)").foregroundStyle(.secondary)
                }
            }
            if let p = progress {
                ProgressView(value: p).tint(model.phase == .failed ? .red : .accentColor)
            }
            if let m = model.message {
                Text(m).font(.callout).foregroundStyle(.secondary)
            }
        }
    }

    private var milestones: some View {
        GroupBox(S.milestones) {
            let ms = (model.current ?? model.session)?.milestones ?? []
            VStack(alignment: .leading, spacing: 2) {
                if ms.isEmpty {
                    Text(S.noMilestones).foregroundStyle(.secondary)
                }
                ForEach(Array(ms.suffix(30).enumerated()), id: \.offset) { _, m in
                    HStack(alignment: .firstTextBaseline) {
                        Text(m.t.map { String(format: "+%5.1fs", $0) } ?? "")
                            .font(.caption.monospaced()).foregroundStyle(.secondary)
                        Text(m.text).font(.caption.monospaced())
                            .foregroundStyle(m.text.hasPrefix("timeout") ? .orange : .primary)
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var facts: some View {
        GroupBox(model.current == nil && model.session != nil ? S.previousSession : S.facts) {
            let d = model.current ?? model.session
            Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 4) {
                if let d {
                    row(S.modeSection, S.modeName(d.mode))
                    if let k = d.desktop {
                        row(S.desktopSection, (k == "shell" ? S.desktopShell : S.desktopClassic) + (d.setup == true ? S.setupOn : ""))
                    }
                    if let l = d.link { row(S.linkSection, l) }
                    row(d.isFull ? S.sizeFull : S.sizeFast, d.size ?? "?")
                    row("\(S.smp) / \(S.mem)", "\(d.smp ?? 0) / \(d.mem ?? 0) MB")
                    row(S.display, d.display == "none" ? S.displayNone : S.displayCocoa)
                    row("pid", "\(d.pid)" + (d.qemu_pid.map { " · QEMU \($0)" } ?? ""))
                    if let c = d.exit_code { row(S.exitCode, "\(c)") }
                    if let r = d.recording { row(S.recording, r) }
                } else {
                    row(S.idle, "")
                }
            }
            .font(.caption)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func row(_ k: String, _ v: String) -> some View {
        GridRow {
            Text(k).foregroundStyle(.secondary)
            Text(v).textSelection(.enabled)
        }
    }
}
