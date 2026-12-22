import AppKit
import PSLSimCore
import SwiftUI

/// 画面: the embedded picture (「内嵌画面」 display). Frames come from the model's screendump poller and are drawn
/// aspect-fit; a click (or 捕获键鼠) captures the keyboard and mouse, ⌃⌥G releases (debugging mode: the cursor stays,
/// what it points at is what the eyes look at). Under the picture: what one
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
                    ScreenView(image: model.frameImage, onPlace: { model.picturePlace = $0 }) { window, at in
                        // debugging mode: a press on the bars beside the picture gives the keyboard back, it must not take it again
                        if model.isDebug, let at, !CaptureController.over(at) { return }
                        model.beginCapture(window: window)
                    }
                    .background(Color.black)
                    if model.frameImage == nil {
                        Text(S.screenWaiting).foregroundStyle(.white.opacity(0.7)).padding(.top, 40)
                    }
                    if model.captured && !model.isDebug {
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
                    Text(hint).font(.caption).foregroundStyle(.secondary)
                }
            }
        }
        .padding(10)
        .onAppear { model.screenVisible = true }
        .onDisappear { model.screenVisible = false }
    }

    private var hint: String {
        if model.isDebug { return model.captured ? S.debugReleaseHint : S.debugCaptureHint }
        return model.captured ? S.captureReleaseHint : S.captureHint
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

/// An NSView that shows a CGImage aspect-fit (layer contents, scaled by Core Animation), reports clicks and knows where in
/// the picture an event is.
struct ScreenView: NSViewRepresentable {
    let image: CGImage?
    let onPlace: (@escaping CaptureController.Place) -> Void
    let onClick: (NSWindow?, CGPoint?) -> Void       // and where in the picture, as `place(of:)`

    func makeNSView(context: Context) -> ScreenNSView {
        let v = ScreenNSView()
        onPlace { [weak v] e in v?.place(of: e) }
        return v
    }

    func updateNSView(_ v: ScreenNSView, context: Context) {
        v.onClick = onClick
        v.show(image)
    }
}

final class ScreenNSView: NSView {
    var onClick: ((NSWindow?, CGPoint?) -> Void)?
    private var imageSize: CGSize?

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.backgroundColor = NSColor.black.cgColor
        layer?.contentsGravity = .resizeAspect
        layer?.magnificationFilter = .linear
        layer?.minificationFilter = .trilinear
    }

    required init?(coder: NSCoder) { fatalError("not used") }

    /// Where an event is in the picture: 0 ... 1 from the top left, beyond that beside it; nil: another window, no picture.
    func place(of e: NSEvent) -> CGPoint? {
        guard let window, e.window === window, let size = imageSize else { return nil }
        return ScreenNSView.place(convert(e.locationInWindow, from: nil), in: bounds, image: size)
    }

    /// The same for a point of this view (its y runs upwards), whose picture is as large as fits, in the middle.
    static func place(_ p: NSPoint, in b: NSRect, image: CGSize) -> CGPoint? {
        guard image.width > 0, image.height > 0, b.width > 0, b.height > 0 else { return nil }
        let k = min(b.width / image.width, b.height / image.height)
        return CGPoint(x: (p.x - b.midX) / (image.width * k) + 0.5, y: 0.5 - (p.y - b.midY) / (image.height * k))
    }

    func show(_ image: CGImage?) {
        imageSize = image.map { CGSize(width: $0.width, height: $0.height) }
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        layer?.contents = image
        CATransaction.commit()
    }

    override var acceptsFirstResponder: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func mouseDown(with event: NSEvent) {
        onClick?(window, place(of: event))
    }
}
