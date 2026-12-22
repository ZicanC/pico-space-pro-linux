import CoreGraphics
import Foundation

public enum PPMError: Error, Equatable, CustomStringConvertible {
    case notP6
    case badHeader(String)
    case unsupportedMaxval(Int)
    case truncated(want: Int, have: Int)

    public var description: String {
        switch self {
        case .notP6: return "不是 P6 格式的 PPM"
        case let .badHeader(s): return "PPM 文件头不对：\(s)"
        case let .unsupportedMaxval(m): return "PPM 的最大值 \(m) 不支持（只支持 1–255）"
        case let .truncated(w, h): return "PPM 不完整：像素要 \(w) 字节，只有 \(h)"
        }
    }
}

/// A decoded P6 image (QEMU's screendump format): 8-bit RGB, rows top to bottom.
public struct PPMImage: Sendable, Equatable {
    public let width: Int
    public let height: Int
    public let rgb: Data

    /// What stands before the pixels, and how many bytes the whole picture has.
    struct Header { let width: Int, height: Int, maxval: Int, start: Int, length: Int }

    /// Comments (#… to end of line) and any whitespace between the fields, one whitespace byte before the pixels.
    static func header(_ b: [UInt8]) throws -> Header {
        guard b.count >= 2, b[0] == 0x50, b[1] == 0x36 else { throw PPMError.notP6 }
        var i = 2
        func isSpace(_ c: UInt8) -> Bool { c == 0x20 || c == 0x09 || c == 0x0A || c == 0x0D || c == 0x0B || c == 0x0C }
        func field(_ name: String) throws -> Int {
            while i < b.count {
                if isSpace(b[i]) { i += 1 } else if b[i] == 0x23 {
                    while i < b.count && b[i] != 0x0A && b[i] != 0x0D { i += 1 }
                } else { break }
            }
            var v = 0, n = 0
            while i < b.count, b[i] >= 0x30, b[i] <= 0x39 {
                v = v * 10 + Int(b[i] - 0x30)
                guard v < 1 << 24 else { throw PPMError.badHeader("\(name) 太大") }
                i += 1; n += 1
            }
            guard n > 0 else { throw PPMError.badHeader("缺少\(name)") }
            return v
        }
        let w = try field("宽"), h = try field("高"), maxval = try field("最大值")
        guard w > 0, h > 0 else { throw PPMError.badHeader("宽高要大于 0") }
        guard (1...255).contains(maxval) else { throw PPMError.unsupportedMaxval(maxval) }
        guard i < b.count, isSpace(b[i]) else { throw PPMError.badHeader("最大值后面要有一个空白") }
        i += 1
        return Header(width: w, height: h, maxval: maxval, start: i, length: i + w * h * 3)
    }

    /// Parses a P6 file; maxval 1–255 (scaled to 0–255). Extra bytes after the pixels are ignored.
    public init(data: Data) throws {
        let b = [UInt8](data)
        let head = try PPMImage.header(b)
        guard b.count >= head.length else {
            throw PPMError.truncated(want: head.length - head.start, have: b.count - head.start)
        }
        var px = Array(b[head.start..<head.length])
        if head.maxval != 255 {
            for k in px.indices { px[k] = UInt8(min(255, Int(px[k]) * 255 / head.maxval)) }
        }
        width = head.width
        height = head.height
        rgb = Data(px)
    }

    public init(contentsOf url: URL) throws {
        try self.init(data: Data(contentsOf: url))
    }

    /// The pixel at (x, y) as (r, g, b).
    public func pixel(_ x: Int, _ y: Int) -> (UInt8, UInt8, UInt8) {
        let o = (y * width + x) * 3
        return (rgb[rgb.startIndex + o], rgb[rgb.startIndex + o + 1], rgb[rgb.startIndex + o + 2])
    }

    /// Variance of the luma (0.299 R + 0.587 G + 0.114 B) over a sample grid: 0 for a flat picture.
    public func lumaVariance(samples: Int = 4096) -> Double {
        let n = width * height
        let step = max(1, n / samples)
        var sum = 0.0, sq = 0.0, k = 0.0
        var p = 0
        while p < n {
            let o = rgb.startIndex + p * 3
            let y = 0.299 * Double(rgb[o]) + 0.587 * Double(rgb[o + 1]) + 0.114 * Double(rgb[o + 2])
            sum += y; sq += y * y; k += 1
            p += step
        }
        let mean = sum / k
        return max(0, sq / k - mean * mean)
    }

    /// FNV-1a over every pixel byte and the size: equal digests mean the same picture (change detection).
    public var digest: UInt64 {
        var h: UInt64 = 0xcbf2_9ce4_8422_2325
        for v in [width, height] { h = (h ^ UInt64(v)) &* 0x100_0000_01b3 }
        rgb.withUnsafeBytes { (raw: UnsafeRawBufferPointer) in
            for b in raw { h = (h ^ UInt64(b)) &* 0x100_0000_01b3 }
        }
        return h
    }

    /// The share of sampled pixels whose largest channel difference to `other` exceeds `threshold` (1 when the
    /// sizes differ). Tells "the picture moved" apart from a counter or a cursor blinking.
    public func changedFraction(vs other: PPMImage, threshold: Int = 24, samples: Int = 16384) -> Double {
        guard width == other.width, height == other.height else { return 1 }
        let n = width * height
        let step = max(1, n / samples)
        var changed = 0, k = 0
        rgb.withUnsafeBytes { (a: UnsafeRawBufferPointer) in
            other.rgb.withUnsafeBytes { (b: UnsafeRawBufferPointer) in
                var p = 0
                while p < n {
                    let o = p * 3
                    let d = max(abs(Int(a[o]) - Int(b[o])), abs(Int(a[o + 1]) - Int(b[o + 1])), abs(Int(a[o + 2]) - Int(b[o + 2])))
                    if d > threshold { changed += 1 }
                    k += 1
                    p += step
                }
            }
        }
        return k == 0 ? 0 : Double(changed) / Double(k)
    }

    /// The image as a P6 file.
    public var ppmData: Data { Data("P6\n\(width) \(height)\n255\n".utf8) + rgb }

    public var cgImage: CGImage? {
        guard let provider = CGDataProvider(data: rgb as CFData) else { return nil }
        return CGImage(width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 24, bytesPerRow: width * 3,
                       space: CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB(),
                       bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
                       provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
    }
}
