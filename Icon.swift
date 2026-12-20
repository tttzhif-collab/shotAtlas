import Foundation
import CoreGraphics
import ImageIO
import UniformTypeIdentifiers

// Package the user's original, unmodified square artwork for Finder and the Dock.
let iconset = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let artwork = URL(fileURLWithPath: CommandLine.arguments[2])
guard let source = CGImageSourceCreateWithURL(artwork as CFURL, nil),
      let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
      image.width == image.height, image.width >= 1024 else {
    fatalError("请使用至少 1024 × 1024 的正方形应用图标")
}
func icon(_ size: Int) -> CGImage {
    let ctx = CGContext(data:nil, width:size, height:size, bitsPerComponent:8,
                        bytesPerRow:0, space:CGColorSpace(name:CGColorSpace.sRGB)!,
                        bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)!
    let side = CGFloat(size)
    let pad = (side * 0.095).rounded()
    let frame = CGRect(x:pad, y:pad, width:side - 2*pad, height:side - 2*pad)
    let radius = frame.width * 0.224
    ctx.addPath(CGPath(roundedRect:frame,cornerWidth:radius,cornerHeight:radius,transform:nil))
    ctx.clip()
    ctx.interpolationQuality = .high
    ctx.draw(image, in:frame)
    return ctx.makeImage()!
}

for side in [16, 32, 128, 256, 512] {
    for density in [1, 2] {
        let file = "icon_\(side)x\(side)" + (density == 2 ? "@2x" : "") + ".png"
        let output = iconset.appendingPathComponent(file)
        guard let image = CGImageDestinationCreateWithURL(output as CFURL, UTType.png.identifier as CFString, 1, nil) else {
            fatalError("无法创建图标文件")
        }
        CGImageDestinationAddImage(image, icon(side * density), nil)
        if !CGImageDestinationFinalize(image) {
            fatalError("无法保存图标")
        }
    }
}
