import AppKit
import PSLSimCore
import SwiftUI

/// 画面: the embedded picture (「内嵌画面」 display). Frames come from the model's screendump poller and are drawn
/// aspect-fit; a click (or 捕获键鼠) captures the keyboard and mouse, ⌃⌥G releases. Under the picture: what one
/// dump costs and how often it runs, so the load on the guest is visible.
public struct EmbeddedScreen: View {
    var model: SessionModel

    public init(model: SessionModel) { self.model = model }

    public var body: some View {
        VStack(spacing: 8) {
            if let why = model.embeddedUnavailable {
                ContentUnavailableLabel(text: why)
            } else {
                ZStack(alignment: .top) {
                    ScreenView(image: model.frameImage) { window in model.beginCapture(window: window) }
                        .background(Color.black)
                    if model.frameImage == nil {
                        Text(S.screenWaiting).foregroundStyle(.white.opacity(0.7)).padding(.top, 40)
                    }
                    if model.captured {
                        Text(S.capturedBanner)
                            .font(.callout.weight(.semibold))
                            .padding(.horizontal, 12).padding(.vertical, 6)
                            .background(.ultraThinMaterial, in: Capsule())
                            .padding(.top, 10)
                    }
                }
                .clipShape(RoundedRectangle(cornerRadius: 6))
                HStack(spacing: 12) {
                    Text(statsText).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    Spacer()
                    Text(model.captured ? S.captureReleaseHint : S.captureHint).font(.caption).foregroundStyle(.secondary)
                }
            }
        }
        .padding(10)
        .onAppear { model.screenVisible = true }
        .onDisappear { model.screenVisible = false }
    }

    private var statsText: String {
        guard let s = model.frameStats else { return S.screenNoStats }
        func f(_ v: Double?, _ d: Int = 0) -> String { v.map { String(format: "%.\(d)f", $0) } ?? "—" }
        var t = "\(S.screenCost) \(f(s.lastCostMs, 1)) ms（\(S.screenMean) \(f(s.meanCostMs, 1))）· \(S.screenPeriod) \(f(s.periodMs)) ms · "
        t += "\(f(s.fps, 1)) \(S.fps) · \(S.screenDuty) \(f(s.duty.map { $0 * 100 }, 1))%"
        if let w = s.width, let h = s.height { t += " · \(w)×\(h)" }
        if s.errors > 0 { t += " · \(S.screenErrors) \(s.errors)" }
        if let e = s.lastError { t += "\n\(S.screenDumpFailed)：\(e)" }
        return t
    }
}

struct ContentUnavailableLabel: View {
    let text: String
    var body: some View {
        VStack(spacing: 8) {
            Image(systemName: "rectangle.dashed").font(.largeTitle).foregroundStyle(.tertiary)
            Text(text).multilineTextAlignment(.center).foregroundStyle(.secondary).frame(maxWidth: 420)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// An NSView that shows a CGImage aspect-fit (layer contents, scaled by Core Animation) and reports clicks.
struct ScreenView: NSViewRepresentable {
    let image: CGImage?
    let onClick: (NSWindow?) -> Void

    func makeNSView(context: Context) -> ScreenNSView { ScreenNSView() }

    func updateNSView(_ v: ScreenNSView, context: Context) {
        v.onClick = onClick
        v.show(image)
    }
}

final class ScreenNSView: NSView {
    var onClick: ((NSWindow?) -> Void)?

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.backgroundColor = NSColor.black.cgColor
        layer?.contentsGravity = .resizeAspect
        layer?.magnificationFilter = .linear
        layer?.minificationFilter = .trilinear
    }

    required init?(coder: NSCoder) { fatalError("not used") }

    func show(_ image: CGImage?) {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        layer?.contents = image
        CATransaction.commit()
    }

    override var acceptsFirstResponder: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func mouseDown(with event: NSEvent) {
        onClick?(window)
    }
}
