import PSLSimCore
import SwiftUI

/// 日志: the launcher's output, coloured by kind. The repeating [状态] line is hidden unless asked for.
public struct LogView: View {
    @Bindable var model: SessionModel
    private var filter: LogLine.Kind? { model.logFilter }
    private var showStatus: Bool { model.logShowStatus }

    public init(model: SessionModel) { self.model = model }

    private var lines: [LogLine] {
        model.logs.filter { l in
            (showStatus || l.kind != .status || filter == .status) && (filter == nil || l.kind == filter)
        }
    }

    public var body: some View {
        VStack(spacing: 0) {
            HStack {
                Picker("", selection: $model.logFilter) {
                    Text(S.logFilterAll).tag(LogLine.Kind?.none)
                    ForEach(LogLine.Kind.allCases, id: \.self) { Text(S.logKind($0)).tag(LogLine.Kind?.some($0)) }
                }
                .fixedSize()
                Toggle(S.logShowStatus, isOn: $model.logShowStatus)
                Spacer()
                Button(S.logClear) { model.clearLog() }
            }
            .padding(8)
            Divider()
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 1) {
                        if lines.isEmpty {
                            Text(S.logEmpty).foregroundStyle(.secondary).padding()
                        }
                        ForEach(lines) { l in
                            Text(l.text)
                                .font(.caption.monospaced())
                                .foregroundStyle(color(l.kind))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .id(l.id)
                        }
                    }
                    .padding(8)
                }
                .onChange(of: model.logs.last?.id) { _, id in
                    if let id { proxy.scrollTo(id, anchor: .bottom) }
                }
            }
        }
    }

    private func color(_ k: LogLine.Kind) -> Color {
        switch k {
        case .error: return .red
        case .warning: return .orange
        case .guest: return .blue
        case .status: return .secondary
        case .model: return .purple
        case .info: return .primary
        }
    }
}
