// ShotAtlas live compositor. The timeline is immutable for one document revision.
// Rendering is lazy. The caller supplies only admitted, normalized 30 Hz proxies
// and evaluates this CI graph on its display queue, never on the UI thread.
import Foundation
import CoreImage
import CoreText
import CoreVideo

private typealias RTObject = [String: Any]

private extension Dictionary where Key == String, Value == Any {
    func rtNumber(_ field: String, _ fallback: Double = 0) -> Double {
        guard let n = (self[field] as? NSNumber)?.doubleValue, n.isFinite, abs(n) < 10_000_000 else { return fallback }
        return n
    }
    func rtBool(_ field: String) -> Bool { (self[field] as? Bool) ?? false }
    func rtString(_ field: String) -> String { (self[field] as? String) ?? "" }
}

private struct RTAnimation {
    let base: Double
    let values: [(t: Double, v: Double)]

    init(_ field: String, _ props: RTObject, _ keys: [RTObject], _ fallback: Double = 0) {
        base = props.rtNumber(field, fallback)
        values = keys.compactMap { k in
            guard k[field] != nil else { return nil }
            return (k.rtNumber("t"), k.rtNumber(field, fallback))
        }
    }

    func at(_ time: Double) -> Double {
        guard let first = values.first else { return base }
        if time <= first.t { return first.v }
        var a = 0, b = values.count
        while a + 1 < b {
            let i = (a + b) >> 1
            if values[i].t <= time { a = i } else { b = i }
        }
        let p = values[a]
        guard b < values.count else { return p.v }
        let q = values[b]
        return p.v + (q.v - p.v) * (time - p.t) / (q.t - p.t)
    }
}

// An immutable LUT payload is shared across clips and revisions. Work is
// limited to 33^3 samples even for an externally supplied project.
private final class RTLook {
    private static let tables: NSCache<NSString, RTLook> = {
        let cache = NSCache<NSString, RTLook>()
        cache.totalCostLimit = 12 * 1024 * 1024
        cache.countLimit = 32
        return cache
    }()
    let size: Int
    let data: Data
    private init(_ size: Int, _ data: Data) { self.size = size; self.data = data }
    static func read(_ p: RTObject) -> RTLook? {
        let encoded = p.rtString("lookRGB")
        guard !encoded.isEmpty else { return nil }
        let n = Int(p.rtNumber("lookSize"))
        guard (2...33).contains(n), encoded.utf8.count == n*n*n*4 else { return nil }
        let key = encoded as NSString
        if let table = tables.object(forKey: key) { return table }
        guard let rgb = Data(base64Encoded: encoded), rgb.count == 3*n*n*n else { return nil }
        var rgba = [Float](repeating: 1, count: 4*n*n*n)
        for i in 0 ..< n*n*n {
            for j in 0..<3 { rgba[4*i+j] = Float(rgb[3*i+j]) / 255 }
        }
        let table = RTLook(n, rgba.withUnsafeBytes { Data($0) })
        tables.setObject(table, forKey: key, cost: table.data.count)
        return table
    }

    func apply(_ source: CIImage, _ amount: Double) -> CIImage {
        if amount <= 0 { return source }
        let graded = source.applyingFilter("CIColorCube", parameters: [
            "inputCubeDimension": size, "inputCubeData": data])
        if amount >= 1 { return graded }
        return source.applyingFilter("CIDissolveTransition", parameters: [
            kCIInputTargetImageKey: graded, kCIInputTimeKey: amount])
    }
}

private struct RTClip {
    let start, end: Int
    let duration, markIn, markOut, speed: Double
    let firstLegal, lastLegal: Int
    let frozen, reverse, flipX, flipY: Bool
    let kind, proxy, curve, filter, animation, transition, mask, blend: String
    let x, y, scale, rotation, opacity, brightness, contrast, saturation: RTAnimation
    let fadeIn, fadeOut, cropL, cropR, cropT, cropB: Double
    let caption: RTCaption?
    let look: RTLook?
    let lookMix, entrySeconds, entryOffset: Double
    var previous: Int?

    init?(_ c: RTObject, fps: Double, bounds: CGRect) {
        let p = c["props"] as? RTObject ?? [:]
        let keys = ((c["keys"] as? [RTObject]) ?? []).sorted { $0.rtNumber("t") < $1.rtNumber("t") }
        let first = c.rtNumber("start")
        duration = c.rtNumber("duration")
        guard first >= 0, duration > 0 else { return nil }
        start = Int((first * fps).rounded())
        end = Int(((first + duration) * fps).rounded())
        guard end > start else { return nil }
        kind = c.rtString("kind")
        speed = max(0.01, min(p.rtNumber("speed", 1), 100))
        reverse = p.rtBool("reverse")
        frozen = p.rtBool("freeze")
        curve = p.rtString("curve")
        markIn = max(0, c.rtNumber("minIn"), c.rtNumber("in"))
        markOut = min(c.rtNumber("out", markIn + speed * duration), c.rtNumber("maxOut", 86400))
        let lim = c.rtNumber("maxOut", 86400)
        // The proxy is normalized to round(sourceDuration * 30) samples.
        firstLegal = max(0, Int(ceil(c.rtNumber("minIn") * 30 - 0.000001)))
        lastLegal = min(Int((30 * c.rtNumber("sourceDuration", lim)).rounded()) - 1,
                        Int(ceil(30 * (frozen ? lim : markOut) - 0.000001)) - 1)
        if kind == "video" {
            proxy = (c.rtString("preview") as NSString).lastPathComponent
            guard proxy.utf8.count == 73, proxy.hasSuffix("-1080.mp4"),
                  proxy.utf8.prefix(64).allSatisfy({ ($0 >= 48 && $0 <= 57) || ($0 >= 97 && $0 <= 102) }),
                  c["sha"] == nil || proxy == c.rtString("sha") + "-1080.mp4",
                  firstLegal <= lastLegal else { return nil }
        } else {
            guard ["text", "sticker", "effect"].contains(kind) else { return nil }
            proxy = ""
        }
        filter = p.rtString("filter")
        look = RTLook.read(p)
        if !p.rtString("lookRGB").isEmpty && look == nil { return nil }
        lookMix = min(1, max(0, p.rtNumber("lookMix", 1)))
        entrySeconds = max(0.01, min(5, p.rtNumber("entrySeconds", 0.25)))
        entryOffset = max(0, p.rtNumber("entryOffset"))
        animation = p.rtString("animation")
        transition = p.rtString("transition")
        mask = p.rtString("mask")
        blend = p.rtString("blend")
        flipX = p.rtBool("flipX")
        flipY = p.rtBool("flipY")
        x = RTAnimation("x", p, keys)
        y = RTAnimation("y", p, keys, kind == "text" ? 0.32 : 0)
        rotation = RTAnimation("rotation", p, keys)
        scale = RTAnimation("scale", p, keys, 1)
        opacity = RTAnimation("opacity", p, keys, 1)
        brightness = RTAnimation("brightness", p, keys)
        contrast = RTAnimation("contrast", p, keys, 1)
        saturation = RTAnimation("saturation", p, keys, 1)
        fadeIn = p.rtNumber("fadeIn")
        fadeOut = p.rtNumber("fadeOut")
        cropL = p.rtNumber("cropL")
        cropR = p.rtNumber("cropR")
        cropT = p.rtNumber("cropT")
        cropB = p.rtNumber("cropB")
        caption = (kind == "text" || kind == "sticker")
            ? RTCaption(c.rtString("text"), props: p, width: bounds.width, height: bounds.height) : nil
    }

    // Match studio_render._segments including the rounding of odd-length curves.
    func sourceFrame(_ n: Int, _ fps: Double) -> Int {
        if frozen { return min(lastLegal, max(firstLegal, Int((markIn * 30).rounded()))) }
        let half = (end - start + 1) / 2
        let before = curve == "easeIn" ? 0.5 : curve == "easeOut" ? 1.5 : 1.0
        let pos = n - start
        let t = Double(pos + (reverse ? 1 : 0)) / fps
        let offset: Double
        if before == 1 || pos < half { offset = t * before * speed }
        else { offset = (duration * 0.5 * before + (t - Double(half) / fps) * (2 - before)) * speed }
        let target = reverse ? max(markIn, markOut - offset) : min(markOut, markIn + offset)
        return max(firstLegal, min(lastLegal, Int((target * 30).rounded())))
    }

    func phase(_ frame: Int, _ fps: Double) -> Double {
        let span = max(1, min(end - start, Int((fps * 0.35).rounded(.toNearestOrEven))))
        return min(1, Double(frame - start + 1) / Double(span))
    }

    // Single matrix for exposure, contrast, Rec.709 saturation and warm/cool.
    func adjusted(_ input: CIImage, _ time: Double, _ amount: Double = 1) -> CIImage {
        if amount <= 0 { return input }
        if look != nil && amount < 1 {
            return input.applyingFilter("CIDissolveTransition", parameters: [
                kCIInputTargetImageKey: adjusted(input, time), kCIInputTimeKey: amount])
        }
        let source = look?.apply(input, lookMix) ?? input
        let gain = 1 + brightness.at(time), contrastValue = contrast.at(time)
        let chroma = saturation.at(time) * (filter == "mono" ? 1 - lookMix : 1)
        let heat = lookMix * (filter == "warm" ? 0.08 : filter == "cool" ? -0.08 : 0.0)
        if amount <= 0 || (gain == 1 && contrastValue == 1 && chroma == 1 && heat == 0) { return source }
        let bias = amount * gain * (1 - contrastValue) * 0.5
        func row(_ i: Int, _ k: Double) -> CIVector {
            let strength = k * gain * contrastValue * amount
            let luma = (1 - chroma) * strength
            let direct = chroma * strength + (1 - amount)
            return CIVector(x: 0.2126*luma + (i == 0 ? direct : 0), y: 0.7152*luma + (i == 1 ? direct : 0),
                            z: 0.0722*luma + (i == 2 ? direct : 0), w: 0)
        }
        return source.applyingFilter("CIColorMatrix", parameters: [
            "inputRVector": row(0, 1 + heat), "inputGVector": row(1, 1), "inputBVector": row(2, 1 - heat),
            "inputBiasVector": CIVector(x: bias, y: bias, z: bias, w: 0)])
    }

    func composite(_ raw: CIImage, over base: CIImage, seconds t: Double, slide: Double, bounds: CGRect) -> CIImage {
        let r = 1 - min(1, (t + entryOffset) / entrySeconds), q = r*r*r
        var zoom = min(100, scale.at(t)), alpha = min(1, opacity.at(t))
        var dx = 0.0, dy = 0.0, turn = 0.0
        switch animation {
        case "pop": zoom *= 1 - 0.35*r
        case "fade": alpha *= 1 - r
        case "rise": dy = 0.14*q; alpha *= 1-q
        case "drop": dy = -0.20*q; alpha *= 1-q
        case "fromLeft": dx = -q
        case "fromRight": dx = q
        case "push": zoom *= 1-0.18*q; alpha *= 1-q
        case "pull": zoom *= 1+0.32*q
        case "bounce": zoom *= 1+1.85*r*r-2.55*q
        case "tilt": turn = -13*q; zoom *= 1-0.25*q; alpha *= 1-q
        default: break
        }
        if fadeIn > 0 { alpha *= min(1, t / fadeIn) }
        if fadeOut > 0 { alpha *= min(1, (duration - t) / fadeOut) }
        guard alpha > 0, zoom > 0 else { return base }
        let src = raw.extent
        var crop = CGRect(x: src.minX + (src.width * cropL).rounded(), y: src.minY + (src.height * cropB).rounded(),
                          width: src.width - (src.width * cropL).rounded() - (src.width * cropR).rounded(),
                          height: src.height - (src.height * cropT).rounded() - (src.height * cropB).rounded())
        guard crop.size.width > 0, crop.size.height > 0 else { return base }
        if mask == "rect" { crop = crop.insetBy(dx: floor(crop.width / 10), dy: floor(crop.height / 10)) }
        var layer = adjusted(crop == src ? raw : raw.cropped(to: crop), t)
        if mask == "circle" {
            let r = min(crop.width, crop.height) / 2
            if let circle = CIFilter(name: "CIRadialGradient", parameters: [
                "inputCenter": CIVector(x: crop.midX, y: crop.midY),
                "inputRadius0": max(0, r - 0.5), "inputRadius1": r + 0.5,
                "inputColor0": CIColor.white, "inputColor1": CIColor.clear])?.outputImage {
                layer = layer.applyingFilter("CISourceInCompositing", parameters: [
                    kCIInputBackgroundImageKey: circle.cropped(to: crop)])
            }
        }
        let factor = zoom * (caption == nil ? min(bounds.width / src.width, bounds.height / src.height) : 1)
        let transform = CGAffineTransform(translationX: (0.5 + x.at(t) + slide + dx) * bounds.width,
                                          y: (0.5 - y.at(t) - dy) * bounds.height)
            .rotated(by: -(rotation.at(t) + turn) * .pi / 180)
            .scaledBy(x: flipX ? -factor : factor, y: flipY ? -factor : factor)
            .translatedBy(x: -src.midX, y: -src.midY)
        if !transform.isIdentity { layer = layer.transformed(by: transform) }
        let visible = layer.extent.intersection(bounds)
        if visible.isEmpty { return base }
        if visible != layer.extent { layer = layer.cropped(to: visible) }
        if alpha < 1 {
            layer = layer.applyingFilter("CIColorMatrix", parameters: [
                "inputAVector": CIVector(x: 0, y: 0, z: 0, w: alpha)])
        }
        if blend == "screen" || blend == "multiply" {
            return layer.applyingFilter(blend == "screen" ? "CIScreenBlendMode" : "CIMultiplyBlendMode",
                                        parameters: [kCIInputBackgroundImageKey: base])
        }
        return layer.composited(over: base)
    }
}

final class RealtimeComposition {
    let width, height: Int
    private let fps: Double
    private let bounds: CGRect
    private let clips: [RTClip]
    private let blank: CIImage

    init?(_ project: [String: Any]) {
        width = Int(project.rtNumber("width"))
        height = Int(project.rtNumber("height"))
        fps = project.rtNumber("fps", 30)
        guard (1...4096).contains(width), (1...4096).contains(height), (1...120).contains(fps),
              let tracks = project["tracks"] as? [RTObject], tracks.count <= 80,
              let rows = project["clips"] as? [RTObject], rows.count <= 5000 else { return nil }
        bounds = CGRect(x: 0, y: 0, width: width, height: height)
        blank = CIImage(color: CIColor.black).cropped(to: bounds)
        var layers = [RTClip]()
        let byTrack = Dictionary(grouping: rows, by: { $0.rtString("track") })
        for track in tracks where !track.rtBool("hidden") {
            let parts = (byTrack[track.rtString("id")] ?? []).sorted { $0.rtNumber("start") < $1.rtNumber("start") }
            var previous: Int?
            for c in parts where c.rtString("kind") != "audio" {
                guard var clip = RTClip(c, fps: fps, bounds: bounds) else { return nil }
                if let i = previous, layers[i].end == clip.start, layers[i].kind == "video",
                   clip.kind == "video", ["fade","slideLeft"].contains(clip.transition) {
                    clip.previous = i
                }
                previous = layers.count
                layers.append(clip)
            }
        }
        clips = layers
    }

    private func tick(_ time: Double) -> Int {
        guard time.isFinite else { return 0 }
        return Int(floor(max(0, min(86400, time)) * fps + 0.000001))
    }

    func requests(at time: Double) -> [(String, Int)] {
        let n = tick(time)
        var result = [(String, Int)]()
        for c in clips where c.start <= n && n < c.end && c.kind == "video" {
            result.append((c.proxy, c.sourceFrame(n, fps)))
            if let i = c.previous, c.phase(n, fps) < 1 {
                let previous = clips[i]
                result.append((previous.proxy, previous.sourceFrame(previous.end - 1, fps)))
            }
        }
        return result
    }

    func image(at time: Double, frame: (String, Int) -> CVPixelBuffer?) -> CIImage? {
        let n = tick(time)
        var composite = blank
        for c in clips where c.start <= n && n < c.end {
            let seconds = Double(n - c.start) / fps
            if c.kind == "effect" {
                composite = c.adjusted(composite, seconds, min(1, c.opacity.at(seconds)))
                continue
            }
            let source: CIImage
            if let caption = c.caption {
                let fraction = c.animation == "type" ? seconds / c.duration : 1
                guard let raster = caption.image(fraction: fraction) else { continue }
                source = raster
            } else {
                guard let pixel = frame(c.proxy, c.sourceFrame(n, fps)) else { return nil }
                source = CIImage(cvPixelBuffer: pixel)
            }
            if let i = c.previous, c.phase(n, fps) < 1 {
                let previous = clips[i], phase = c.phase(n, fps)
                let last = previous.end - 1
                guard let pixel = frame(previous.proxy, previous.sourceFrame(last, fps)) else { return nil }
                let fade = c.transition == "fade"
                let tail = previous.composite(CIImage(cvPixelBuffer: pixel), over: composite,
                    seconds: Double(last - previous.start) / fps, slide: fade ? 0 : -phase, bounds: bounds)
                if fade {
                    let head = c.composite(source, over: composite, seconds: seconds, slide: 0, bounds: bounds)
                    composite = tail.applyingFilter("CIDissolveTransition", parameters: [
                        kCIInputTargetImageKey: head, kCIInputTimeKey: phase])
                } else {
                    composite = c.composite(source, over: tail, seconds: seconds, slide: 1 - phase, bounds: bounds)
                }
            } else {
                composite = c.composite(source, over: composite, seconds: seconds, slide: 0, bounds: bounds)
            }
        }
        return composite.cropped(to: bounds)
    }
}

// CoreText is usable on the display queue. Cache small, transparent caption
// textures across frames. Their transforms and animation stay in the CI graph.
private final class RTCaption {
    private static let cache: NSCache<NSString, CIImage> = {
        let objects = NSCache<NSString, CIImage>()
        objects.totalCostLimit = 24 * 1024 * 1024
        objects.countLimit = 64
        return objects
    }()
    private let key = UUID().uuidString
    private let text: String
    private let count: Int
    private let p: RTObject
    private let width, height: CGFloat

    init(_ string: String, props: RTObject, width: CGFloat, height: CGFloat) {
        text = String(string.replacingOccurrences(of: "\r", with: "").prefix(4096))
        count = text.count
        p = props
        self.width = width
        self.height = height
    }

    private static func color(_ s: String, _ fallback: UInt32) -> CGColor {
        let raw = s.dropFirst()
        var rgba = fallback
        if s.hasPrefix("#"), (raw.count == 6 || raw.count == 8), let value = UInt32(raw, radix: 16) {
            rgba = raw.count == 6 ? (value << 8) | 255 : value
        }
        func channel(_ shift: Int) -> CGFloat { CGFloat((rgba >> shift) & 255) / 255 }
        return CGColor(srgbRed: channel(24), green: channel(16), blue: channel(8), alpha: channel(0))
    }

    func image(fraction: Double) -> CIImage? {
        let visible = min(count, 1 + Int(Double(count) * min(1, max(0, fraction))))
        guard visible > 0 else { return nil }
        let cacheKey = "\(key)-\(visible)" as NSString
        if let cached = Self.cache.object(forKey: cacheKey) { return cached }
        let pixels = max(2, min(1024, p.rtNumber("size", 64).rounded()))
        let stroke = max(0, min(80, p.rtNumber("strokeWidth", 2).rounded()))
        let family: String
        switch p.rtString("font") {
        case "PingFang SC Light": family = "PingFangSC-Light"
        case "PingFang SC Regular": family = "PingFangSC-Regular"
        case "Hiragino Sans GB": family = "HiraginoSansGB-W6"
        case "Songti SC": family = "STSongti-SC-Regular"
        case "Songti SC Black": family = "STSongti-SC-Black"
        case "Songti SC Light": family = "STSongti-SC-Light"
        case "Impact": family = "Impact"
        case "Avenir Heavy": family = "AvenirNext-Heavy"
        case "Georgia": family = "Georgia-Bold"
        case "Menlo": family = "Menlo-Bold"
        case "Trebuchet MS": family = "TrebuchetMS-Bold"
        case "Times New Roman": family = "TimesNewRomanPS-BoldMT"
        case "Heiti SC": family = "STHeitiSC-Medium"
        case "Arial": family = "Arial-BoldMT"
        case "Helvetica": family = "Helvetica-Bold"
        default: family = "PingFangSC-Semibold"
        }
        let font = CTFontCreateWithName(family as CFString, pixels, nil)
        let fore = NSAttributedString.Key(kCTForegroundColorAttributeName as String)
        let string = NSMutableAttributedString(string: text, attributes: [
            NSAttributedString.Key(kCTFontAttributeName as String): font,
            fore: Self.color(p.rtString("color"), 0xffffffff)])
        let accent = Self.color(p.rtString("highlightColor"), 0xffdb42ff)
        let words = p.rtString("highlight").components(separatedBy: CharacterSet(charactersIn: ",，、|\n"))
        for raw in words.prefix(64) {
            let word = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if word.isEmpty { continue }
            let value = text as NSString
            var i = 0
            while i < string.length {
                let range = value.range(of: word, options: .literal, range: NSRange(location: i, length: string.length-i))
                if range.location == NSNotFound || range.length == 0 { break }
                string.addAttribute(fore, value: accent, range: range)
                i = NSMaxRange(range)
            }
        }
        let visibleEnd = visible == count ? string.length : text.prefix(visible).utf16.count
        let setter = CTTypesetterCreateWithAttributedString(string)
        let margin = max(3, stroke + (pixels * 0.22).rounded())
        let stride = (pixels * 1.35).rounded()
        var rows: [(CTLine, Double, CTLine?)] = []
        var pos = 0, widest = 1.0
        while pos < string.length {
            let length = CTTypesetterSuggestClusterBreak(setter, pos, max(pixels, width * 0.92 - 2 * stroke))
            guard length > 0 else { break }
            let line = CTTypesetterCreateLine(setter, CFRangeMake(pos, length))
            let w = CTLineGetTypographicBounds(line, nil, nil, nil)
            // Layout is based on the complete line, even during type-on.
            let part = max(0, min(length, visibleEnd - pos))
            let run = string.attributedSubstring(from: NSRange(location: pos, length: part))
            let draw = part == length ? line : CTLineCreateWithAttributedString(run)
            var outline: CTLine?
            if stroke > 0 && part > 0 {
                // Draw the outline first so narrow strokes remain readable.
                let border = NSMutableAttributedString(attributedString: run)
                border.addAttributes([
                    NSAttributedString.Key(kCTStrokeColorAttributeName as String): Self.color(p.rtString("stroke"), 0x000000ff),
                    NSAttributedString.Key(kCTStrokeWidthAttributeName as String): 200 * stroke / pixels],
                    range: NSRange(location: 0, length: part))
                outline = CTLineCreateWithAttributedString(border)
            }
            rows.append((draw, w, outline))
            widest = max(widest, w)
            pos += length
            if stride * Double(rows.count) > height * 1.5 { return nil }
        }
        let w = Int(ceil(widest) + 2 * margin), h = Int(stride * Double(rows.count) + 2 * margin)
        guard !rows.isEmpty, w * h <= 12_000_000,
              let space = CGColorSpace(name: CGColorSpace.sRGB),
              let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
                                  space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        if (p["shadow"] as? Bool) != false {
            let d = max(1, (pixels * 0.06).rounded())
            ctx.setShadow(offset: CGSize(width: d, height: -d), blur: 0, color: CGColor(gray: 0, alpha: 0.57))
        }
        let baseline = 0.5 * (CTFontGetAscent(font) - CTFontGetDescent(font))
        for (row, item) in rows.enumerated() {
            let origin = CGPoint(x: (Double(w) - item.1) / 2,
                                 y: Double(h) - margin - stride * (Double(row) + 0.5) - baseline)
            if let outline = item.2 {
                ctx.textPosition = origin
                CTLineDraw(outline, ctx)
            }
            ctx.textPosition = origin
            CTLineDraw(item.0, ctx)
        }
        guard let bitmap = ctx.makeImage() else { return nil }
        let raster = CIImage(cgImage: bitmap)
        Self.cache.setObject(raster, forKey: cacheKey, cost: w*h*4)
        return raster
    }
}
