import PSLSimCore
import SwiftUI

/// AP / 左眼 / 右眼 / 双眼 over ctl.sock. The selection follows live.json model.view; a badge shows when the
/// model's preview has no output. Disabled in fast mode (one picture only) and before ready.
public struct PreviewControls: View {
    var model: SessionModel

    public init(model: SessionModel) { self.model = model }

    private var shown: PreviewView? { model.currentLive?.model?.view.flatMap(PreviewView.init(rawValue:)) }
    private var enabled: Bool { model.isFull && model.ready }

    public var body: some View {
        HStack(spacing: 8) {
            Picker(S.previewLabel, selection: Binding(
                get: { shown ?? .sbs },
                set: { model.setView($0) })) {
                ForEach(PreviewView.allCases, id: \.self) { Text(S.viewName($0)).tag($0) }
            }
            .pickerStyle(.segmented)
            .fixedSize()
            .disabled(!enabled)
            .help(model.isFull ? (model.ready ? S.previewLabel : S.previewNotReady) : S.previewFastOff)
            if model.currentLive?.model?.stale == true {
                Label(S.previewStale, systemImage: "exclamationmark.triangle.fill")
                    .foregroundStyle(.yellow)
                    .font(.caption)
            }
        }
    }
}
