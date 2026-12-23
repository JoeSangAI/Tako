import CoreGraphics
import Foundation

/// A screenshot may be transparent, one colour, or only the rounded frame of
/// a window. Count visible pixels inside it, never bytes from alpha or padding.
struct WindowPixels {
    private let bitmap: CGContext
    private let xs, ys: Range<Int>

    init?(_ image: CGImage) {
        let w = min(image.width, 384), h = min(image.height, 80)
        guard w >= 8, h >= 8,
              let space = CGColorSpace(name: CGColorSpace.sRGB),
              let context = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
                                      space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        context.interpolationQuality = .medium
        context.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        bitmap = context
        let dx = max(1, w / 24), dy = max(1, h / 8)
        xs = dx..<(w - dx)
        ys = dy..<(h - dy)
    }

    // Core Graphics stores premultiplied RGB. On a translucent title bar
    // compare the actual shade, not the amount of opacity. Ignore the
    // transparent margins and very faint shadows entirely.
    private func color(_ data: UnsafePointer<UInt8>, _ index: Int) -> (Int, Int, Int)? {
        let alpha = Int(data[index + 3])
        guard alpha >= 128 else { return nil }
        if alpha == 255 { return (Int(data[index]), Int(data[index + 1]), Int(data[index + 2])) }
        func channel(_ i: Int) -> Int { min(255, (Int(data[i]) * 255 + alpha / 2) / alpha) }
        return (channel(index), channel(index + 1), channel(index + 2))
    }

    var hasContent: Bool {
        guard let data = bitmap.data?.assumingMemoryBound(to: UInt8.self) else { return false }
        var visible = 0, different = 0
        var sample: (Int, Int, Int)?
        for y in ys {
            for x in xs {
                guard let pixel = color(data, (y * bitmap.width + x) * 4) else { continue }
                visible += 1
                guard let first = sample else { sample = pixel; continue }
                if abs(pixel.0 - first.0) > 12 || abs(pixel.1 - first.1) > 12 ||
                    abs(pixel.2 - first.2) > 12 { different += 1 }
            }
        }
        return visible * 3 >= xs.count * ys.count * 2 && different >= 4 && visible - different >= 4
    }

    // The right half of the title strip is over the conversation, away
    // from the list and the search field. Keep the most frequent neutral.
    var headerColor: [Int]? {
        guard let data = bitmap.data?.assumingMemoryBound(to: UInt8.self) else { return nil }
        var shades = [Int](repeating: 0, count: 64)
        var rgb = [[Int]](repeating: [0, 0, 0], count: shades.count)
        let columns = (bitmap.width * 3 / 5)..<(bitmap.width * 9 / 10)
        for y in ys {
            for x in columns {
                guard let (r, g, b) = color(data, (y * bitmap.width + x) * 4) else { continue }
                guard max(r, g, b) - min(r, g, b) < 32 else { continue }
                let k = (r + g + b) / 12
                shades[k] += 1
                rgb[k][0] += r; rgb[k][1] += g; rgb[k][2] += b
            }
        }
        guard let index = shades.indices.max(by: { shades[$0] < shades[$1] }),
              shades[index] * 4 >= ys.count * columns.count else { return nil }
        return rgb[index].map { $0 / shades[index] }
    }
}

struct Skin: Equatable {
    var paper: [Int], bar: [Int], dark: Bool, barHeight: CGFloat

    init(systemDark: Bool) {
        dark = systemDark
        paper = systemDark ? [32, 32, 34] : [255, 255, 255]
        bar = paper
        barHeight = 52
    }

    /// Use only the title strip already needed for recognition. A failed
    /// capture never decides whether the panel should be dark.
    init?(wechatHeader image: CGImage) {
        guard let pixels = WindowPixels(image), pixels.hasContent, let color = pixels.headerColor else { return nil }
        let light = color.reduce(0, +) / 3
        guard light >= 195 || light <= 80 else { return nil }
        self.init(systemDark: light <= 80)
        if light >= 225 || (light >= 18 && light <= 58) {
            bar = color
            paper = color
        }
    }

    init?(image: CGImage, height: CGFloat) {
        let w = image.width, h = image.height
        guard w > 40, h > 40, let context = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
                space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        context.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        guard let raw = context.data?.assumingMemoryBound(to: UInt8.self) else { return nil }
        // Row 0 of the bitmap is the top of the picture: this context stores rows top-down.
        func pixel(_ x: Int, _ y: Int) -> [Int] {
            let at = (y * w + x) * 4
            return [Int(raw[at]), Int(raw[at + 1]), Int(raw[at + 2])]
        }
        /// The commonest colour in a run of pixels, near enough.
        func commonest(_ points: [(Int, Int)]) -> [Int] {
            var counts: [Int: (Int, [Int])] = [:]
            for (x, y) in points {
                guard raw[(y * w + x) * 4 + 3] >= 248 else { continue }
                let c = pixel(x, y)
                let key = (c[0] / 6) << 16 | (c[1] / 6) << 8 | (c[2] / 6)
                counts[key] = ((counts[key]?.0 ?? 0) + 1, c)
            }
            return counts.values.max { $0.0 < $1.0 }?.1 ?? [250, 250, 250]
        }
        func far(_ a: [Int], _ b: [Int]) -> Bool { abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2]) > 15 }
        // Only the far right of the window: that is what the panel will sit against.
        let columns = Array(stride(from: w * 3 / 4, to: w - 8, by: max(1, w / 120)))
        let barRow = max(4, Int(CGFloat(h) * 8 / height))
        let top = commonest(columns.map { ($0, barRow) })
        // The title bar ends where the row's commonest colour stops being the bar's.
        var end = 0
        for y in stride(from: barRow, to: min(h, Int(CGFloat(h) * 96 / height)), by: 1) {
            if far(commonest(columns.map { ($0, y) }), top) { end = y; break }
        }
        let measured = CGFloat(end) * height / CGFloat(h)
        barHeight = measured >= 30 ? min(88, measured) : 52
        var body: [(Int, Int)] = []
        for x in stride(from: w - 2 - w / 20, to: w - 2 - w / 40, by: 1) {
            for y in stride(from: h / 5, to: h - 8, by: max(1, h / 60)) { body.append((x, y)) }
        }
        paper = Skin.calm(commonest(body))
        bar = Skin.calm(top)
        let light = (paper[0] * 299 + paper[1] * 587 + paper[2] * 114) / 1000
        dark = light < 120
        // Dark paper must stay readable: the panel never goes as bright as mid-grey on a dark window, or the reverse.
        if !dark && light < 200 { paper = [244, 244, 243]; bar = paper }
        if dark && light > 70 { paper = [38, 38, 40]; bar = paper }
        // A bar much lighter or darker than the paper (Docker's blue) would lose the text on it.
        let barLight = (bar[0] * 299 + bar[1] * 587 + bar[2] * 114) / 1000
        if abs(barLight - (paper[0] * 299 + paper[1] * 587 + paper[2] * 114) / 1000) > 28 { bar = paper }
    }

    /// A panel can take a window's greys and soft tints, not its loud colours.
    static func calm(_ c: [Int]) -> [Int] {
        let high = c.max() ?? 0, low = c.min() ?? 0
        guard high - low > 26 else { return c }
        let grey = (c[0] + c[1] + c[2]) / 3
        return c.map { grey + ($0 - grey) * 2 / 10 }
    }
}
