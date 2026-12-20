// From ShotAtlas:
// swiftc -swift-version 5 -target arm64-apple-macosx13.0 -parse-as-library -O RealtimeFrames.swift studio_tests/RealtimeFramesTest.swift -o /private/tmp/ShotAtlasFramesTest
// /private/tmp/ShotAtlasFramesTest
import Foundation
import AVFoundation
import CoreVideo

@main struct TestFrames {
    static let cache = RealtimeFrames()
    static func now() -> Double { Double(DispatchTime.now().uptimeNanoseconds)/1e9 }
    static func wait(_ url:URL, _ f:Int, _ to:Int) -> Double {
        let t = now()
        cache.request(url, frame:f, through:to, urgent:true)
        while cache.pixel(url,frame:f) == nil {
            if now()-t > 2 { fatalError("timeout on frame \(f) cache \(cache.count)") }
            usleep(300)
        }
        return (now()-t)*1000
    }
    // Compare actual Y and CbCr rows (without undefined IOSurface padding)
    // against a separate reader running from frame zero across block boundaries.
    static func equal(_ a:CVPixelBuffer, _ b:CVPixelBuffer) -> Bool {
        guard CVPixelBufferGetPixelFormatType(a) == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
              CVPixelBufferGetPixelFormatType(a) == CVPixelBufferGetPixelFormatType(b),
              CVPixelBufferGetWidth(a) == CVPixelBufferGetWidth(b),
              CVPixelBufferGetHeight(a) == CVPixelBufferGetHeight(b),
              CVPixelBufferLockBaseAddress(a,.readOnly) == kCVReturnSuccess else { return false }
        defer { CVPixelBufferUnlockBaseAddress(a,.readOnly) }
        guard CVPixelBufferLockBaseAddress(b,.readOnly) == kCVReturnSuccess else { return false }
        defer { CVPixelBufferUnlockBaseAddress(b,.readOnly) }
        for plane in 0..<2 {
            let bytes = CVPixelBufferGetWidth(a)
            let sa = CVPixelBufferGetBytesPerRowOfPlane(a,plane)
            let sb = CVPixelBufferGetBytesPerRowOfPlane(b,plane)
            guard let ya = CVPixelBufferGetBaseAddressOfPlane(a,plane),
                  let yb = CVPixelBufferGetBaseAddressOfPlane(b,plane) else { return false }
            for y in 0..<CVPixelBufferGetHeightOfPlane(a,plane) {
                if memcmp(ya.advanced(by:sa*y),yb.advanced(by:sb*y),bytes) != 0 { return false }
            }
        }
        return true
    }

    static func compareSequential(_ url: URL) async throws {
        let asset = AVURLAsset(url:url)
        let track = try await asset.loadTracks(withMediaType:.video)[0]
        let reader = try AVAssetReader(asset:asset)
        let output = AVAssetReaderTrackOutput(track:track,outputSettings:[
            kCVPixelBufferPixelFormatTypeKey as String:kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
        ])
        output.alwaysCopiesSampleData = false
        reader.add(output)
        precondition(reader.startReading())
        defer { reader.cancelReading() }
        let checks = Set([0,1,13,14,15,16,27,29,30,31,59,60,89,91,134,135,148,149,150,151])
        for n in 0...151 {
            guard let s = output.copyNextSampleBuffer(), let reference = CMSampleBufferGetImageBuffer(s) else {
                fatalError("sequential decode failed")
            }
            guard checks.contains(n) else { continue }
            _ = wait(url,n,n)
            guard let actual = cache.pixel(url,frame:n),equal(actual,reference) else {
                fatalError("wrong source frame \(n)")
            }
        }
        print("identical proxy frames at sequential control points",checks.count)
    }

    static func main() async throws {
        setbuf(stdout, nil)
        let root = URL(fileURLWithPath:FileManager.default.currentDirectoryPath)
        let folder = root.appendingPathComponent("data/studio/cache")
        // Only inspect the prevalidated fixture's generated editing proxies.
        let data = try Data(contentsOf:root.appendingPathComponent("deliveries/example.json"))
        let demo = try JSONSerialization.jsonObject(with:data) as! [String:Any]
        let clips = demo["clips"] as! [[String:Any]]
        let hashes = Set(clips.compactMap { c in c["track"] as? String == "v1" ? c["sha"] as? String : nil })
        let sources = try FileManager.default.contentsOfDirectory(at:folder, includingPropertiesForKeys:[.isSymbolicLinkKey])
            .filter { f in
                f.lastPathComponent.hasSuffix("-1080.mp4") &&
                hashes.contains(String(f.lastPathComponent.dropLast(9))) &&
                (try? f.resourceValues(forKeys:[.isSymbolicLinkKey]).isSymbolicLink) == false
            }.sorted { $0.path < $1.path }
        print("vetted sources",sources.count)
        precondition(sources.count >= 2)
        let url = sources[0]
        let length = Int((try await AVURLAsset(url:url).load(.duration).seconds*30).rounded())
        print("first frame",wait(url,13,38),"ms")
        let f = cache.pixel(url,frame:13)!
        print("pixel",CVPixelBufferGetWidth(f),CVPixelBufferGetHeight(f),CVPixelBufferGetDataSize(f))
        print("last frame",wait(url,length+10,length+10),"ms")
        precondition(cache.pixel(url,frame:length-1) === cache.pixel(url,frame:length+10))
        var times = [Double]()
        for n in 0..<48 {
            let src = sources[n%sources.count]
            times.append(wait(src,(n*27+5)%150,(n*27+5)%150))
        }
        print("random 48 median / P95 / max ms",times.sorted()[24],times.sorted()[45],times.max()!,"frames",cache.count)
        cache.reset()
        precondition(cache.count == 0)
        cache.request(url, frame:14, through:34, urgent:true)
        cache.request(url, frame:135, through:117, urgent:true)
        _ = wait(url,14,34)
        _ = wait(url,135,117)
        _ = wait(url,134,117)
        var misses = 0
        let t0 = now()
        for n in 0..<150 {
            let overlay = (n/30)%sources.count
            let frame = n+14, other = 135-n%30
            cache.request(url, frame:frame, through:frame+20, urgent:true)
            cache.request(sources[overlay], frame:other, through:other-18, urgent:true)
            if n%30 >= 18 { cache.request(sources[(overlay+1)%sources.count],frame:135,through:117,urgent:false) }
            if cache.pixel(url,frame:frame) == nil { if misses<8 { print("miss at",n,"main") }; misses += 1 }
            if cache.pixel(sources[overlay],frame:other) == nil { if misses<8 { print("miss at",n,"overlay",other) }; misses += 1 }
            precondition(cache.count <= 120)
            let delay = t0 + Double(n+1)/30 - now()
            if delay > 0 { usleep(useconds_t(delay*1e6)) }
        }
        print("simultaneous forward/reverse frames missed",misses,"resident frames",cache.count)
        if misses != 0 { exit(1) }
        cache.reset()
        try await compareSequential(url)
        cache.reset()
        for n in 0..<120 {
            cache.request(sources[n%sources.count],frame:n,through:n,urgent:true)
        }
        cache.reset()
        usleep(120_000)
        precondition(cache.count==0)
    }
}
