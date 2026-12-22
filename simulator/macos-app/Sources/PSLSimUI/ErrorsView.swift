import PSLSimCore
import SwiftUI

/// 错误: built from session.json errors[]. die and qemu-exit in red (open qemu.out), guest-timeout in orange (open
/// the diag file), the panel reason in yellow.
public struct ErrorsView: View {
    var model: SessionModel

    public init(model: SessionModel) { self.model = model }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                if model.current == nil, model.session != nil, !model.errors.isEmpty {
                    Text(S.previousSession).font(.caption).foregroundStyle(.secondary)
                }
                if let f = model.failureText {
                    ErrorRow(color: .red, title: f, text: model.failureLines.joined(separator: "\n"), button: nil, action: {})
                }
                if model.errors.isEmpty && model.failureText == nil {
                    Text(S.noErrors).foregroundStyle(.secondary)
                }
                ForEach(Array(model.errors.enumerated()), id: \.offset) { _, e in
                    ErrorRow(color: color(e.kind),
                             title: S.errorKind(e.kind) + (e.t.map(S.errorTime) ?? ""),
                             text: e.text, button: button(e), action: { model.open(e.file ?? model.current?.qemu_out) })
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding()
        }
    }

    private func color(_ k: SessionError.Kind) -> Color {
        switch k {
        case .die, .qemuExit: return .red
        case .guestTimeout, .readyTimeout, .desktopBuild: return .orange
        case .panel: return .yellow
        case .other: return .secondary
        }
    }

    private func button(_ e: SessionError) -> String? {
        switch e.kind {
        case .qemuExit, .die: return e.file != nil || model.current?.qemu_out != nil ? S.openQemuOut : nil
        case .guestTimeout: return e.file != nil ? S.openDiag : nil
        case .readyTimeout: return e.file != nil ? S.openSerial : nil
        default: return e.file != nil ? S.openFile : nil
        }
    }
}

struct ErrorRow: View {
    let color: Color
    let title: String
    let text: String
    let button: String?
    let action: () -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            RoundedRectangle(cornerRadius: 2).fill(color).frame(width: 4)
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.headline)
                Text(text).font(.callout.monospaced()).textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if let button {
                    Button(button, action: action)
                }
            }
        }
        .padding(10)
        .background(color.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
    }
}
