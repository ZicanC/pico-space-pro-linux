import Charts
import PSLSimCore
import SwiftUI

/// 性能: labelled tiles (each says what it measures) and 2-minute sparklines. 桌面提交帧率 and Monado 合成帧率 are
/// kept apart; live latency is only the guest-clock 输入→合成 segment. Below: 「测一次性能」, the authoritative
/// host-clock numbers from a separate `profile` run.
public struct PerformanceView: View {
    var model: SessionModel

    public init(model: SessionModel) { self.model = model }

    private var live: LiveDoc? { model.currentLive }

    public var body: some View {
        ScrollView {
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 230), spacing: 12)], spacing: 12) {
                Tile(title: S.perfSubmit, value: fmt(live?.desktop.submit_fps), unit: S.fps, help: S.perfSubmitHelp,
                     series: model.history.map { ($0.t, $0.submit) })
                if !model.isDebug {
                    Tile(title: S.perfComposed, value: fmt(live?.composed_fps), unit: S.fps, help: S.perfComposedHelp,
                         series: model.history.map { ($0.t, $0.composed) })
                }
                if model.isFull {
                    Tile(title: S.perfPairs, value: fmt(live?.model?.pairs_fps), unit: S.fps,
                         help: S.perfPairsHelp + "  \(S.perfModelIn) \(fmt(live?.model?.in_fps)) · \(S.perfDrops) \(live?.model?.drops.map(String.init) ?? "—")",
                         series: model.history.map { ($0.t, $0.pairs) })
                }
                if !model.isDebug {
                    Tile(title: S.perfLatency, value: fmt(live?.latency.bridge_to_compose_ms, digits: 0), unit: S.ms,
                         help: S.perfLatencyHelp + "  \(S.perfMedian) \(fmt(live?.latency.median_ms, digits: 0)) · \(S.perfSamples) \(live?.latency.n ?? 0)"
                            + ((live?.latency.n ?? 0) > 0 && (live?.latency.n ?? 0) < 3 ? " · \(S.perfFewSamples)" : ""),
                         series: model.history.map { ($0.t, $0.latency) })
                }
                if model.isFull, let m = live?.model {
                    Tile(title: S.perfAges, value: "\(m.in_age_ms.map(String.init) ?? "—") / \(m.eye_age_ms.map(String.init) ?? "—")",
                         unit: S.ms, help: "tap \(m.tap ?? "?") · vst \(m.vst_state ?? "?") · #\(m.frame_no.map(String.init) ?? "?")",
                         series: [])
                }
            }
            .padding()
            ProfileSection(model: model).padding([.horizontal, .bottom])
        }
    }

    private func fmt(_ v: Double?, digits: Int = 1) -> String {
        guard let v else { return "—" }
        return String(format: "%.\(digits)f", v)
    }
}

struct Tile: View {
    let title: String
    let value: String
    let unit: String
    let help: String
    let series: [(Date, Double?)]

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.headline)
            HStack(alignment: .firstTextBaseline, spacing: 4) {
                Text(value).font(.system(size: 28, weight: .semibold, design: .rounded)).monospacedDigit()
                Text(unit).foregroundStyle(.secondary)
            }
            let pts = series.compactMap { t, v in v.map { (t, $0) } }
            if pts.count >= 2 {
                Chart(pts.indices, id: \.self) { i in
                    LineMark(x: .value("t", pts[i].0), y: .value(title, pts[i].1))
                        .interpolationMethod(.monotone)
                }
                .chartXAxis(.hidden)
                .chartYAxis { AxisMarks(position: .trailing, values: .automatic(desiredCount: 3)) }
                .frame(height: 48)
                Text(S.perfLast2min).font(.caption2).foregroundStyle(.tertiary)
            } else if !series.isEmpty || value == "—" {
                Text(S.perfNoData).font(.caption).foregroundStyle(.tertiary).frame(height: 48, alignment: .center)
            }
            Text(help).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 10))
    }
}

/// 「测一次性能」: runs `psl simulator profile --link L` as its own locked job (only while nothing holds the run lock),
/// streams its log, then shows report.json: rates, host-clock input to picture (median / P95), the slowest segments.
struct ProfileSection: View {
    @Bindable var model: SessionModel

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline) {
                Text(S.profileTitle).font(.title3.weight(.semibold))
                Spacer()
                Picker(S.linkSection, selection: $model.profileLink) {
                    ForEach(SimLink.allCases, id: \.self) { Text(S.linkName($0)).tag($0) }
                }
                .pickerStyle(.segmented)
                .fixedSize()
                .disabled(model.profileRunning)
                if model.profileRunning {
                    Button(model.profileStopping ? S.profileStopping : S.profileStop) { model.stopProfile() }
                        .disabled(model.profileStopping)
                } else {
                    Button(S.profileRun) { model.runProfile() }
                        .buttonStyle(.borderedProminent)
                        .disabled(!model.canProfile)
                }
            }
            Text(S.profileHelp).font(.caption).foregroundStyle(.secondary)
            if let why = model.profileDisabledReason {
                Text(why).font(.caption).foregroundStyle(.orange)
            }
            if model.profileRunning || !model.profileLines.isEmpty && model.profileReport == nil {
                ScrollView {
                    Text(model.profileLines.suffix(14).joined(separator: "\n"))
                        .font(.caption.monospaced())
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                }
                .frame(height: 150)
                .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 6))
            }
            if let f = model.profileFailure {
                Text(f).font(.callout).foregroundStyle(.red)
            }
            if let r = model.profileReport {
                ProfileReportView(report: r, dir: model.profileDir, isLast: model.profileIsLast) { model.open($0) }
            } else if !model.profileRunning {
                Text(S.profileNone).font(.caption).foregroundStyle(.tertiary)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.quaternary.opacity(0.3), in: RoundedRectangle(cornerRadius: 10))
    }
}

public struct ProfileReportView: View {
    let report: ProfileReport
    let dir: URL?
    let isLast: Bool
    let open: (String?) -> Void

    public init(report: ProfileReport, dir: URL?, isLast: Bool, open: @escaping (String?) -> Void) {
        self.report = report
        self.dir = dir
        self.isLast = isLast
        self.open = open
    }

    private func f(_ v: Double?, _ d: Int = 1) -> String { v.map { String(format: "%.\(d)f", $0) } ?? "—" }

    public var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(isLast ? S.profileLast : S.profileThis).font(.headline)
                Text([report.config?.link.map { S.linkName(SimLink(rawValue: $0) ?? .bypass) }, report.config?.started,
                      report.config?.gpu_route, report.window_s.map { "\(S.profileWindow) \(f($0, 0)) \(S.seconds)" }]
                    .compactMap { $0 }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary)
                Spacer()
                if let dir {
                    Button(S.profileOpenMd) { open(dir.appendingPathComponent("report.md").path) }
                }
            }
            Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 4) {
                GridRow {
                    Text(S.profileComposed); Text(S.profileAppFps); Text(S.profileModelIn); Text(S.profilePairs)
                }
                .font(.caption).foregroundStyle(.secondary)
                GridRow {
                    Text("\(f(report.rates?.composed_fps)) \(S.fps)")
                    Text("\(f(report.rates?.app_fps)) \(S.fps)")
                    Text("\(f(report.rates?.model_in_fps)) \(S.fps)")
                    Text("\(f(report.rates?.eye_pairs_per_s)) \(S.pairsUnit)")
                }
                .monospacedDigit()
            }
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(S.profileHostLatency).font(.callout)
                if let h = report.hostLatency {
                    Text("\(S.perfMedian) \(f(h.median_ms, 0)) \(S.ms) · P95 \(f(h.p95_ms, 0)) \(S.ms) · \(S.perfSamples) \(h.n ?? 0)")
                        .font(.callout.weight(.semibold)).monospacedDigit()
                } else {
                    Text(S.profileInvalid).font(.callout).foregroundStyle(.orange)
                }
            }
            let segs = report.topSegments(5)
            if !segs.isEmpty {
                Text(S.profileTopSegments).font(.caption).foregroundStyle(.secondary)
                Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 2) {
                    ForEach(segs, id: \.key) { s in
                        GridRow {
                            Text(s.stat.reliable == false ? "\(s.label)（\(S.profileUnreliable)）" : s.label)
                                .foregroundStyle(s.stat.reliable == false ? .secondary : .primary)
                            Text("\(f(s.stat.median_ms)) \(S.ms)").monospacedDigit()
                            Text("P95 \(f(s.stat.p95_ms))").monospacedDigit().foregroundStyle(.secondary)
                        }
                    }
                }
                .font(.caption)
            }
        }
    }
}
