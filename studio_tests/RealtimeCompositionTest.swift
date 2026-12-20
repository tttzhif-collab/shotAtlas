// From ShotAtlas: swiftc -parse-as-library -O RealtimeComposition.swift
// studio_tests/RealtimeCompositionTest.swift -o /private/tmp/shotatlas-composition-tests
// Default: synthetic pixel fixtures. Optional offline, real-demo check after
// the full 1080p proxies have finished preparing (run from ShotAtlas):
// runtime/py/bin/python3 -B -c 'from studio import *; print(dump(Gate().validate(read(ROOT/"deliveries/example.json"),True)))' | /private/tmp/shotatlas-composition-tests --admitted-json
// The optional check prints aggregate measurements, never source paths.
import Foundation
import AVFoundation
import Metal
import CoreImage

@main
private enum RealtimeCompositionTest {
    typealias Row = [String: Any]
    static let redKey = String(repeating: "a", count: 64) + "-1080.mp4"
    static let blueKey = String(repeating: "b", count: 64) + "-1080.mp4"
    static let rgb = CGColorSpace(name: CGColorSpace.sRGB)!
    static let background: Row = ["kind":"video", "track":"v1", "preview":"/studio/cache/" + redKey,
                                  "start":0, "duration":1, "in":2, "out":3]
    static let overlay: Row = ["kind":"video", "track":"v2", "preview":"/studio/cache/" + blueKey,
                               "start":0, "duration":1, "in":0, "out":1]

    static func plan(_ list: [Row], hidden: Bool = false, w: Int = 120, h: Int = 120) -> RealtimeComposition {
        let tracks: [Row] = [["id":"v1"],["id":"v2","hidden":hidden],["id":"fx"],["id":"sub"]]
        return RealtimeComposition(["tracks":tracks, "clips":list, "width":w, "height":h, "fps":30])!
    }

    static func pixel(_ blue: Bool) -> CVPixelBuffer {
        var pb: CVPixelBuffer?
        let attrs = [kCVPixelBufferMetalCompatibilityKey: true] as CFDictionary
        precondition(CVPixelBufferCreate(nil, 120, 120, kCVPixelFormatType_32BGRA, attrs, &pb) == kCVReturnSuccess)
        let v = pb!
        CVPixelBufferLockBaseAddress(v, [])
        for y in 0 ..< 120 {
            let base = CVPixelBufferGetBaseAddress(v)!.advanced(by: y*CVPixelBufferGetBytesPerRow(v))
            for x in 0 ..< 120 {
                base.storeBytes(of: UInt32(blue ? 0xff0000ff : 0xffff0000), toByteOffset: 4*x, as: UInt32.self)
            }
        }
        CVPixelBufferUnlockBaseAddress(v, [])
        return v
    }

    static func main() throws {
        if CommandLine.arguments.contains("--admitted-json") {
            try compare()
            return
        }
        var a = background
        var b = overlay
        precondition(plan([a,b], hidden:true).requests(at:0).count == 1)
        precondition(plan([a]).image(at:0) { _,_ in nil } == nil)
        precondition(plan([a,b]).requests(at:0.5).map { $0.1 } == [75,15])
        b["track"] = "v1"
        b["start"] = 1
        b["props"] = ["transition":"fade"]
        let transition = plan([a,b])
        precondition(transition.requests(at:1).map { $0.1 } == [0,89])
        precondition(transition.requests(at:1.5).map { $0.1 } == [15])
        a["props"] = ["reverse":true]
        precondition(plan([a]).requests(at:0).first?.1 == 89)
        precondition(plan([a]).requests(at:29.0/30).first?.1 == 60)
        a["props"] = ["freeze":true]
        precondition(plan([a]).requests(at:0.8).first?.1 == 60)
        a["props"] = ["curve":"easeIn"]
        precondition(plan([a]).requests(at:0.5).first?.1 == 68)
        a["props"] = ["curve":"easeOut"]
        precondition(plan([a]).requests(at:0.5).first?.1 == 83)
        let red = pixel(false), blue = pixel(true)
        func get(_ key: String, _ n:Int) -> CVPixelBuffer? { key == redKey ? red : blue }
        let context = CIContext(options:[.workingColorSpace:rgb,.cacheIntermediates:false])
        func sample(_ image: CIImage, _ x:Int, _ y:Int) -> [UInt8] {
            var value = [UInt8](repeating:0,count:4)
            context.render(image, toBitmap:&value, rowBytes:4, bounds:CGRect(x:x,y:y,width:1,height:1),
                           format:.RGBA8, colorSpace:rgb)
            return value
        }
        print("timeline mapping passed")
        b = overlay
        b["props"] = ["y":-0.25, "scale":0.5, "mask":"circle"]
        let pip = plan([background,b]).image(at:0,frame:get)!
        let top = sample(pip,60,90), corner = sample(pip,31,61), bottom = sample(pip,60,30)
        print("PiP samples",top,corner,bottom)
        precondition(top[2] > 240 && corner[0] > 240 && bottom[0] > 240)
        b["props"] = ["opacity":0.5]
        let translucent = sample(plan([background,b]).image(at:0,frame:get)!,60,60)
        let halfway = sample(transition.image(at:1.0+4.0/30, frame:get)!,60,60)
        print("opacity & transition",translucent,halfway)
        for c in [translucent,halfway] {
            precondition((120...136).contains(c[0]) && (120...136).contains(c[2]))
        }
        let fx: Row = ["track":"fx","kind":"effect","start":0,"duration":1,"props":["filter":"mono"]]
        let mono = sample(plan([background,fx]).image(at:0,frame:get)!,60,60)
        precondition(abs(Int(mono[0])-Int(mono[1])) <= 2 && abs(Int(mono[1])-Int(mono[2])) <= 2)
        let text: Row = ["track":"sub","kind":"text","start":0,"duration":1,"text":"镜库\nEdit",
                         "props":["size":22,"y":0,"highlight":"库","animation":"type"]]
        let caption = plan([text])
        for t in [0.0,0.25,0.5,0.9] {
            let image = caption.image(at:t,frame:get)!
            var bytes = [UInt8](repeating:0, count:120*120*4)
            context.render(image, toBitmap:&bytes, rowBytes:120*4, bounds:image.extent, format:.RGBA8, colorSpace:rgb)
            let maximum = stride(from:0,to:bytes.count,by:4).map { bytes[$0] }.max() ?? 0
            precondition(maximum > 150)
        }
        print("composition fixtures passed")
        guard let device = MTLCreateSystemDefaultDevice(), let queue = device.makeCommandQueue() else {
            print("No Metal device available for additional orientation check")
            return
        }
        let ctx = CIContext(mtlCommandQueue:queue, options:[.workingColorSpace:rgb,.cacheIntermediates:false])
        let desc = MTLTextureDescriptor.texture2DDescriptor(pixelFormat:.bgra8Unorm,width:120,height:120,mipmapped:false)
        desc.usage = [.shaderRead,.shaderWrite,.renderTarget]
        desc.storageMode = .shared
        let texture = device.makeTexture(descriptor:desc)!
        let cmd = queue.makeCommandBuffer()!
        // Raw texture coordinates use the same bottom-left origin as the CI plan.
        ctx.render(pip, to:texture, commandBuffer:cmd, bounds:pip.extent, colorSpace:rgb)
        cmd.commit()
        cmd.waitUntilCompleted()
        precondition(cmd.status == .completed)
        var pixelBGRA = [UInt8](repeating:0,count:4)
        texture.getBytes(&pixelBGRA, bytesPerRow:4, from:MTLRegionMake2D(60,90,1,1), mipmapLevel:0)
        print("GPU native blue PiP sample, BGRA",pixelBGRA)
        precondition(pixelBGRA[0] > 240 && pixelBGRA[2] < 10)
    }

    // Optional: parent passes the Gate.validate(..., True) example as JSON on
    // stdin. Only the approved per-source proxies and local reference are read.
    static func decode(_ url: URL, _ n:Int) -> CVPixelBuffer? {
        let asset = AVURLAsset(url:url)
        guard let reader = try? AVAssetReader(asset:asset),
              let track = asset.tracks(withMediaType:.video).first else { return nil }
        let output = AVAssetReaderTrackOutput(track:track,outputSettings:[
            kCVPixelBufferPixelFormatTypeKey as String:kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange])
        output.alwaysCopiesSampleData=false
        reader.add(output)
        reader.timeRange = CMTimeRange(start:CMTime(value:Int64(n),timescale:30),duration:CMTime(value:2,timescale:30))
        guard reader.startReading() else { return nil }
        defer { reader.cancelReading() }
        while let sample = output.copyNextSampleBuffer() {
            let tick = Int((CMSampleBufferGetPresentationTimeStamp(sample).seconds * 30).rounded())
            if tick == n { return CMSampleBufferGetImageBuffer(sample) }
        }
        return nil
    }

    static func compare() throws {
        let input = FileHandle.standardInput.readDataToEndOfFile()
        let document = try JSONSerialization.jsonObject(with:input) as! Row
        guard let composition = RealtimeComposition(document) else { throw CocoaError(.fileReadCorruptFile) }
        let root = URL(fileURLWithPath:FileManager.default.currentDirectoryPath)
        let cache = root.appendingPathComponent("data/studio/cache")
        let sample = root.appendingPathComponent("deliveries/ShotAtlas-1080.mp4")
        let context = CIContext(options:[.workingColorSpace:rgb, .cacheIntermediates:false])
        let width=270, height=480
        func bytes(_ im:CIImage) -> [UInt8] {
            var pixels=[UInt8](repeating:0,count:width*height*4)
            let scaled=im.transformed(by:CGAffineTransform(scaleX:0.25,y:0.25))
            context.render(scaled,toBitmap:&pixels,rowBytes:width*4,bounds:scaled.extent,format:.RGBA8,colorSpace:rgb)
            return pixels
        }
        let ticks=[0,13,39,72,147,150,153,162,237,303,453,603,633,648,735,753,768,838,897]
        var rows=[Row]()
        for n in ticks {
            let row:Row = try autoreleasepool {
                let t = Double(n)/30
                guard let preview = composition.image(at:t,frame:{ key,tick in
                    decode(cache.appendingPathComponent(key),tick)
                }), let ref = decode(sample,n) else { throw CocoaError(.fileReadCorruptFile) }
                let a=bytes(preview), b=bytes(CIImage(cvPixelBuffer:ref))
                var same=0, flipped=0, maeMax=0
                for y in 0..<height {
                    for x in 0..<width {
                        for channel in 0..<3 {
                            let value=Int(a[(y*width+x)*4+channel])
                            let diff=abs(value-Int(b[(y*width+x)*4+channel]))
                            same+=diff
                            maeMax=max(diff,maeMax)
                            flipped+=abs(value-Int(b[((height-1-y)*width+x)*4+channel]))
                        }
                    }
                }
                let size=Double(width*height*3)
                return ["frame":n,"rgbMAE":Double(same)/size,"upsideDownRGBMAE":Double(flipped)/size,
                        "maxComponentError":maeMax,"videoLayers":composition.requests(at:t).count]
            }
            rows.append(row)
        }
        let result:Row=["source":"1080p Gate-validated editing proxies, native CI composite",
                        "reference":"ShotAtlas-1080.mp4","measurementSize":[width,height],
                        "units":"8-bit sRGB","samples":rows]
        let data=try JSONSerialization.data(withJSONObject:result, options:[.prettyPrinted,.sortedKeys])
        FileHandle.standardOutput.write(data)
    }
}
