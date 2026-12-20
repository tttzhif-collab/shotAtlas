// Short decoded windows over immutable editing proxies. The caller checks
// admission and resolves the local cache URLs. No original video is opened.
// All source positions here are 30 Hz ticks, independent of the edit rate.
import Foundation
import AVFoundation
import CoreVideo

// Shared mutable state is lock-protected. Each reader is confined to one worker.
final class RealtimeFrames: @unchecked Sendable {
    // ShotAtlas proxies have 15-frame GOPs. Fetch and evict a whole block so a
    // hit on its first frame guarantees coverage during forward/reverse play.
    private static let gop = 15
    private static let maxBlocks = 8
    private struct Key: Hashable {
        let url: URL
        let first: Int
        init(_ url: URL, _ frame: Int) {
            self.url = url
            self.first = frame - frame % RealtimeFrames.gop
        }
    }
    private final class Block {
        var frames = [Int: CVPixelBuffer]()
        var used: UInt64 = 0
        var displayed: UInt64 = 0
    }
    private struct Work {
        let key: Key
        let urgent: Bool
        let requested: UInt64
    }
    private struct Source {
        let asset: AVURLAsset
        let track: AVAssetTrack
        let length: Int
    }

    private let lock = NSLock()
    private let workers = DispatchQueue(label: "local.shotatlas.proxy-frames",
                                        qos: .userInitiated, attributes: .concurrent)
    private var running = 0
    private var generation: UInt64 = 0
    private var recentWindow: UInt64 = 120_000_000
    private var blocks = [Key: Block]()
    private var pending = [Key: Work]()
    private var reading = Set<Key>()
    private var last = [URL: Int]()
    private var failed = [URL: UInt64]()

    init() {}

    var count: Int {
        lock.lock()
        defer { lock.unlock() }
        return blocks.values.reduce(0) { $0 + $1.frames.count }
    }

    // During a fast scrub two streams can cross an entire block in 33 ms.
    // Protecting the last 120 ms then evicts the NEXT block before use.
    func sweeping(_ fast: Bool) {
        lock.lock()
        recentWindow = fast ? 30_000_000 : 120_000_000
        lock.unlock()
    }

    func reset() {
        lock.lock()
        generation &+= 1
        last.removeAll()
        pending.removeAll()
        reading.removeAll()
        failed.removeAll()
        let stale = blocks
        blocks = [:]
        lock.unlock()
        // Releasing the final decoder surfaces can block. Keep that off the clock.
        if !stale.isEmpty { workers.async { withExtendedLifetime(stale) {} } }
    }

    func pixel(_ url: URL, frame: Int) -> CVPixelBuffer? {
        lock.lock()
        defer { lock.unlock() }
        let n = min(last[url] ?? Int.max, max(frame, 0))
        guard let hit = blocks[Key(url,n)] else { return nil }
        hit.used = DispatchTime.now().uptimeNanoseconds
        hit.displayed = hit.used
        return hit.frames[n]
    }

    func request(_ url: URL, frame: Int, through: Int, urgent: Bool) {
        guard url.isFileURL else { return }
        lock.lock()
        defer { lock.unlock() }
        let now = DispatchTime.now().uptimeNanoseconds
        if let retry = failed[url], retry > now { return }
        let end = last[url] ?? Int(Int32.max)
        let first = min(end, max(0, frame))
        let horizon = min(end, max(0, through))
        let forward = first <= horizon
        // Cap a single stream at four blocks even at very high speeds.
        let final = forward ? min(horizon, first+44) : max(horizon, first-44)
        for block in stride(from:first / Self.gop, through:final / Self.gop, by:forward ? 1 : -1) {
            let key = Key(url,block*Self.gop)
            let active = urgent && block == first / Self.gop
            if let hit = blocks[key] {
                if active { hit.displayed = now }
                hit.used = now
                continue
            }
            if reading.contains(key) { continue }
            if pending[key] == nil || active {
                pending[key] = Work(key:key, urgent:active, requested:now)
            }
        }
        // A fast scrub can cross several cuts between two reads. Keep the most
        // recent requests, including simultaneous PiP and transition inputs.
        if pending.count > 24 {
            let keep = pending.values.sorted { $0.requested > $1.requested }.prefix(16)
            pending = Dictionary(uniqueKeysWithValues: keep.map { ($0.key,$0) })
        }
        let needed = min(3 - running, pending.count)
        for _ in 0..<needed {
            running += 1
            workers.async { [weak self] in self?.worker() }
        }
    }

    private static func source(_ url: URL) async -> Source? {
        let asset = AVURLAsset(url:url)
        guard let track = try? await asset.loadTracks(withMediaType:.video).first,
              let span = try? await track.load(.timeRange) else { return nil }
        let count = CMTimeConvertScale(span.duration, timescale:30, method:.roundHalfAwayFromZero)
        guard count.isNumeric && count.value > 0 && count.value <= Int32.max else { return nil }
        return Source(asset:asset, track:track, length:Int(count.value))
    }

    private func worker() {
        lock.lock()
        let run = generation
        guard let job = pending.values.max(by: { a,b in
            if a.urgent != b.urgent { return b.urgent }
            return a.requested < b.requested
        }) else {
            running -= 1
            lock.unlock()
            return
        }
        let key = job.key
        pending[key] = nil
        reading.insert(key)
        lock.unlock()
        Task(priority:.userInitiated) {
            let src = await Self.source(key.url)
            workers.async { [self] in
                let ok = autoreleasepool { src.map { read(key, $0, run) } ?? false }
                lock.lock()
                if run == generation {
                    reading.remove(key)
                    if !ok {
                        failed[key.url] = DispatchTime.now().uptimeNanoseconds + 500_000_000
                        pending = pending.filter { $0.key.url != key.url }
                    }
                }
                lock.unlock()
                worker()
            }
        }
    }

    private func read(_ requested: Key, _ source: Source, _ run: UInt64) -> Bool {
        let length = source.length
        let key = Key(requested.url, min(requested.first, length-1))
        lock.lock()
        guard run == generation else { lock.unlock(); return false }
        last[key.url] = length-1
        if key != requested {
            // A first query beyond EOF was queued before duration was known.
            guard blocks[key] == nil && !reading.contains(key) else { lock.unlock(); return true }
            pending[key] = nil
            reading.insert(key)
        }
        lock.unlock()
        defer {
            if key != requested {
                lock.lock()
                if run == generation { reading.remove(key) }
                lock.unlock()
            }
        }
        let start = key.first, stop = min(length, start + Self.gop)
        guard let reader = try? AVAssetReader(asset:source.asset) else { return false }
        let settings: [String:Any] = [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
            kCVPixelBufferMetalCompatibilityKey as String: true,
            kCVPixelBufferIOSurfacePropertiesKey as String: [:] as [String:Any]
        ]
        let output = AVAssetReaderTrackOutput(track:source.track, outputSettings:settings)
        output.alwaysCopiesSampleData = false
        guard reader.canAdd(output) else { return false }
        reader.add(output)
        reader.timeRange = CMTimeRange(start:CMTime(value:Int64(start),timescale:30),
                                       end:CMTime(value:Int64(stop),timescale:30))
        guard reader.startReading() else { return false }
        defer { reader.cancelReading() }
        let page = Block()
        var retired: Block?
        while let sample = output.copyNextSampleBuffer() {
            guard let image = CMSampleBufferGetImageBuffer(sample) else { continue }
            let pts = CMTimeConvertScale(CMSampleBufferGetPresentationTimeStamp(sample),
                                         timescale:30, method:.roundHalfAwayFromZero)
            guard pts.isNumeric && pts.value >= start && pts.value < stop else { continue }
            lock.lock()
            guard run == generation else { lock.unlock(); return false }
            let now = DispatchTime.now().uptimeNanoseconds
            if page.frames.isEmpty {
                if blocks.count >= Self.maxBlocks {
                    let cutoff = now - min(now,recentWindow)
                    // Preserve in-flight reads and recently presented frames.
                    if let victim = blocks.filter({ !reading.contains($0.key) }).min(by: { a,b in
                        let pa = a.value.displayed >= cutoff
                        let pb = b.value.displayed >= cutoff
                        return pa == pb ? a.value.used < b.value.used : pb
                    }) { retired = blocks.removeValue(forKey:victim.key) }
                }
                blocks[key] = page
            }
            page.used = now
            page.frames[Int(pts.value)] = image
            lock.unlock()
            withExtendedLifetime(retired) {}
            retired = nil
        }
        let complete = page.frames.count == stop-start
        if !complete {
            lock.lock()
            if run == generation { blocks[key] = nil }
            lock.unlock()
        }
        return complete
    }
}
