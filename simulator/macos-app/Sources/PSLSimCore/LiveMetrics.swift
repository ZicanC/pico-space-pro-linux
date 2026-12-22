import Foundation

/// The live numbers the app's 性能 tab shows, with their labels and units. The UI takes its labels from here
/// (Strings.swift), so the real end-to-end check (`pslsim selftest --real`) can require that every shown number is
/// present and labelled at steady state.
public enum MetricLabel {
    public static let submit = "桌面提交帧率"
    public static let composed = "Monado 合成帧率"
    public static let pairs = "模型出图（对/秒）"
    public static let modelIn = "模型收帧"
    public static let drops = "丢帧"
    public static let latency = "输入→合成延迟"
    public static let ages = "预览帧龄"
    public static let fps = "帧/秒"
    public static let pairsUnit = "对/秒"
    public static let ms = "毫秒"
}

public struct LiveMetric: Codable, Sendable, Equatable {
    public var key: String           // the live.json path
    public var label: String
    public var unit: String
    public var value: Double?
}

public enum LiveMetrics {
    /// What the 性能 tab shows for this mode. `latency`: include the input→compose latency (only present once input
    /// reached the guest).
    public static func shown(_ l: LiveDoc, full: Bool, debug: Bool = false, latency: Bool = true) -> [LiveMetric] {
        let submit = LiveMetric(key: "desktop.submit_fps", label: MetricLabel.submit, unit: MetricLabel.fps, value: l.desktop.submit_fps)
        if debug { return [submit] }           // no runtime, no input bridge, no model
        var m = [
            submit,
            LiveMetric(key: "composed_fps", label: MetricLabel.composed, unit: MetricLabel.fps, value: l.composed_fps),
        ]
        if latency {
            m.append(LiveMetric(key: "latency.bridge_to_compose_ms", label: MetricLabel.latency, unit: MetricLabel.ms,
                                value: l.latency.bridge_to_compose_ms))
        }
        if full {
            m += [
                LiveMetric(key: "model.pairs_fps", label: MetricLabel.pairs, unit: MetricLabel.pairsUnit, value: l.model?.pairs_fps),
                LiveMetric(key: "model.in_fps", label: MetricLabel.modelIn, unit: MetricLabel.fps, value: l.model?.in_fps),
                LiveMetric(key: "model.drops", label: MetricLabel.drops, unit: "", value: l.model?.drops.map(Double.init)),
                LiveMetric(key: "model.in_age_ms", label: MetricLabel.ages + "（收）", unit: MetricLabel.ms,
                           value: l.model?.in_age_ms.map(Double.init)),
                LiveMetric(key: "model.eye_age_ms", label: MetricLabel.ages + "（出）", unit: MetricLabel.ms,
                           value: l.model?.eye_age_ms.map(Double.init)),
            ]
        }
        return m
    }

    /// One line for logs: "label value unit, …"; a missing value is "—".
    public static func describe(_ m: [LiveMetric]) -> String {
        m.map { x in
            let v = x.value.map { $0 == $0.rounded() ? String(Int($0)) : String(format: "%.2f", $0) } ?? "—"
            return "\(x.label) \(v)\(x.unit.isEmpty ? "" : " " + x.unit)"
        }.joined(separator: "，")
    }
}
