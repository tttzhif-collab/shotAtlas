import AppKit
import CoreImage
import Metal
import QuartzCore

// Playback and the skimmer share an immutable edit plan. Only the short source
// frame window survives a change of plan. The surface never receives file paths.
private final class MovieSurface: NSView {
    override func hitTest(_ point: NSPoint) -> NSView? { nil }
    override var acceptsFirstResponder: Bool { false }
}

private final class Presentation {
    let start: Double
    var n = 0, submitted = 0, rejected = 0, late = 0, missing = 0
    var last = 0.0, first = 0.0, maxGap = 0.0, lastRequest = 0.0
    var gaps = [Double](), latencies = [Double](), indices = [Int]()
    var lastIndex = -1
    var sequence = Set<Int>()
    init(_ start: Double = CACurrentMediaTime()) { self.start = start }
    func record(_ stamp: Double, _ index: Int, _ request: Double) {
        guard stamp > 0 else { rejected += 1; return }
        if first == 0 { first = stamp }
        if last > 0 {
            let d = 1000 * (stamp - last)
            maxGap = max(maxGap,d)
            if gaps.count < 18000 { gaps.append(d) }
        }
        n += 1
        if latencies.count < 18000 { latencies.append(1000 * (stamp-request)); indices.append(index) }
        lastIndex = index
        if sequence.count < 18000 { sequence.insert(index) }
        last = stamp
    }
    func report(_ details: Bool) -> [String: Any] {
        let elapsed = last - first
        var r: [String:Any] = ["presented":n, "submitted":submitted, "dropped":rejected,
          "skipped":late, "unavailable":missing, "frame":lastIndex, "distinct":sequence.count,
          "firstMS": first > 0 ? (first-start)*1000 : -1, "maxIntervalMS":maxGap,
          "span":elapsed,"fps":elapsed > 0 ? Double(n-1)/elapsed : 0.0]
        if details {
            func p95(_ values:[Double]) -> Double { values.isEmpty ? 0 : values.sorted()[Int(Double(values.count-1)*0.95)] }
            r["over50ms"] = gaps.filter{$0>50.5}.count
            r["over100ms"] = gaps.filter{$0>100}.count
            r["p95IntervalMS"] = p95(gaps)
            r["p95ResponseMS"] = p95(latencies)
            r["maxResponseMS"] = latencies.max() ?? 0
            r["intervalMS"] = gaps.map{($0*100).rounded()/100}
            r["frames"] = indices
        }
        return r
    }
}

// State is accessed only on queue. Layer geometry belongs to the main thread.
private final class PlaybackClock: @unchecked Sendable {
    let queue = DispatchQueue(label:"local.shotatlas.presentation",qos:.userInteractive)
    let surface: CAMetalLayer
    let cache: URL
    private let frames = RealtimeFrames()
    private let gpu: MTLCommandQueue
    private let ci: CIContext
    private let rgb = CGColorSpace(name: CGColorSpace.sRGB)!
    private var plan: RealtimeComposition?
    private var assets = [String:URL]()
    private var timer: DispatchSourceTimer?
    private var playbackActivity: NSObjectProtocol?
    private var time = 0.0, until = 0.0, epoch = 0.0, pendingSince = 0.0
    private var next = 0, hz = 30.0, lastPreroll = -100.0
    private var playing = false, skimming = false, dirty = false, failed = false
    private var motion = Presentation(), skim = Presentation(), still = Presentation()
    private var skimRequests = 0
    init?(_ cache: URL) {
        guard let device = MTLCreateSystemDefaultDevice(), let queue = device.makeCommandQueue() else { return nil }
        self.cache=cache
        gpu=queue
        ci = CIContext(mtlCommandQueue:queue,options:[.workingColorSpace:rgb,.cacheIntermediates:false,.name:"ShotAtlas Playback"])
        surface = CAMetalLayer()
        surface.device=device
        surface.framebufferOnly=false
        surface.pixelFormat = .bgra8Unorm
        surface.colorspace=rgb
        surface.isOpaque=true
        surface.presentsWithTransaction=false
        surface.maximumDrawableCount=3
        surface.displaySyncEnabled=true
        surface.allowsNextDrawableTimeout=true
        surface.contentsGravity = .resize
    }
    func install(_ p:[String:Any]) -> Bool {
        stop()
        plan = nil
        var urls = [String:URL]()
        guard let clips=p["clips"] as? [[String:Any]],clips.count<=5000,
              let tracks=p["tracks"] as? [[String:Any]],tracks.count<=80,
              let fps=p["fps"] as? Int, [24,25,30,50,60].contains(fps),
              cache.resolvingSymlinksInPath().path == cache.path else { return false }
        let hidden=Set(tracks.filter{$0["hidden"] as? Bool == true}.compactMap{$0["id"] as? String})
        for c in clips where !hidden.contains(c["track"] as? String ?? "") {
            if c["kind"] as? String == "image" { return false }
            if c["kind"] as? String != "video" { continue }
            guard let sha=c["sha"] as? String,sha.count==64,
                  sha.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
                  c["preview"] as? String == "/studio/cache/"+sha+"-1080.mp4" else { return false }
            let name=sha+"-1080.mp4"
            if urls[name] != nil { continue }
            let url=cache.appendingPathComponent(name)
            guard let attrs = try? FileManager.default.attributesOfItem(atPath:url.path),
                  attrs[.type] as? FileAttributeType == .typeRegular else { return false }
            urls[name]=url
        }
        guard let composition = RealtimeComposition(p) else { return false }
        plan=composition; assets=urls
        hz=Double(min(30,fps))
        failed=false
        return true
    }
    func reset() {
        stop(); plan=nil; assets.removeAll(); frames.reset()
        ci.clearCaches()
    }
    private func enable() {
        if timer != nil { return }
        let t=DispatchSource.makeTimerSource(queue:queue)
        t.schedule(deadline:.now(),repeating:.milliseconds(4),leeway:.milliseconds(1))
        t.setEventHandler { [weak self] in autoreleasepool { self?.pump() } }
        timer=t; t.resume()
    }
    private func endActivity() {
        if let activity=playbackActivity { ProcessInfo.processInfo.endActivity(activity); playbackActivity=nil }
    }
    func stop() { timer?.cancel(); timer=nil; playing=false; dirty=false; endActivity() }
    private func warm(_ t:Double, fast:Bool) {
        guard let p=plan else {return}
        if !fast && abs(lastPreroll-t)<0.045 {return}
        lastPreroll=t
        // Request a bounded number of GOPs, including those beyond a cut.
        // Distinct requests keep distant PiP regions from spanning a long file.
        var seen = [String:Set<Int>]()
        for d in 0...(fast ? 0 : 17) {
            for (key,n) in p.requests(at:t+Double(d)/hz) {
                guard let url=assets[key] else {continue}
                let block=n/15
                if d==0 || !(seen[key]?.contains(block) ?? false) {
                    frames.request(url,frame:n,through:n,urgent:d==0)
                    seen[key,default:[]].insert(block)
                }
            }
        }
    }
    func seek(_ pos:Double, hover:Bool, at stamp:Double) {
        if plan == nil { return }
        let delta = pos - time
        let sweep = hover && skimming && stamp-pendingSince < 0.1 && abs(delta) <= 1
        if hover && skimming && dirty && stamp-pendingSince>0.022 { pump() }
        endActivity()
        frames.sweeping(hover)
        playing=false; time=pos; skimming=hover
        pendingSince=stamp; dirty=true
        if hover { skimRequests += 1 }
        lastPreroll = -100
        warm(time,fast:hover)
        // Limit read-ahead to the next two samples. Never display predicted frames.
        if sweep, let p=plan {
            for t in [pos+delta, pos+2*delta] where t >= 0 {
                for (key,n) in p.requests(at:t) {
                    if let url=assets[key] { frames.request(url,frame:n,through:n,urgent:false) }
                }
            }
        }
        enable()
    }
    func start(_ pos:Double, end:Double, at stamp:Double) -> Bool {
        guard plan != nil, pos<end else { return false }
        motion=Presentation(stamp); time=pos; until=end; next=0
        if playbackActivity == nil {
            playbackActivity=ProcessInfo.processInfo.beginActivity(options:[.userInitiatedAllowingIdleSystemSleep,.idleDisplaySleepDisabled,.latencyCritical],reason:"shotAtlas 实时视频预览")
        }
        frames.sweeping(false)
        skimming=false; playing=true; dirty=false; failed=false
        lastPreroll = -100
        warm(pos,fast:false)
        epoch=CACurrentMediaTime()+0.062
        enable()
        return true
    }
    func lead() -> Double { max(0,epoch-CACurrentMediaTime()) }
    private func image(_ pos:Double) -> CIImage? {
        plan?.image(at:pos) { [self] key,n in
            guard let url=assets[key] else { return nil }
            return frames.pixel(url,frame:n)
        }
    }
    func snapshot(_ pos:Double) -> String? {
        guard let im=image(pos),let data=ci.jpegRepresentation(of:im,colorSpace:rgb,options:[:]) else {return nil}
        return "data:image/jpeg;base64,"+data.base64EncodedString()
    }
    private func pump() {
        guard plan != nil else {stop();return}
        let now=CACurrentMediaTime()
        if playing {
            let ahead=epoch+Double(next)/hz-now
            if ahead>0.047 {return}
            if ahead < -1/hz {
                let skip=Int((-ahead)*hz)
                next+=skip; motion.late+=skip
            }
            let pos=time+Double(next)/hz
            if pos >= until-0.00001 {stop();return}
            warm(pos,fast:false)
            let target=epoch+Double(next)/hz
            guard let im=image(pos) else {
                if now>target {
                    motion.missing += 1; next+=1
                    if motion.missing>=5 {failed=true;stop()}
                }
                return
            }
            if present(im,index:Int((pos*hz).rounded()),target:target,measure:motion,requested:now) {next+=1}
        } else if dirty {
            if let im=image(time) {
                if present(im,index:Int((time*hz).rounded()),target:skimming ? pendingSince + 0.021 : 0,measure:skimming ? skim : still,requested:pendingSince) {stop()}
            } else if now-pendingSince>1.1 { failed=true;stop() }
        } else {stop()}
    }
    private func present(_ im:CIImage,index:Int,target:Double,measure:Presentation,requested:Double) -> Bool {
        guard let buffer=gpu.makeCommandBuffer(),let drawable=surface.nextDrawable() else {return false}
        let w=drawable.texture.width,h=drawable.texture.height
        // The AppKit-hosted layer presents Core Image in its native coordinate system.
        ci.render(im,to:drawable.texture,commandBuffer:buffer,bounds:CGRect(x:0,y:0,width:w,height:h),colorSpace:rgb)
        measure.submitted+=1
        drawable.addPresentedHandler { [weak self] d in
            let stamp=d.presentedTime
            self?.queue.async {measure.record(stamp,index,requested)}
        }
        if target>0 {buffer.present(drawable,atTime:target)} else {buffer.present(drawable)}
        buffer.commit()
        return true
    }
    func clearSkimStats() {skim=Presentation();skimRequests=0}
    func stats(details:Bool) -> [String:Any] {
        var report=motion.report(details)
        report["skim"]=skim.report(details)
        report["skimRequests"]=skimRequests
        report["cacheFrames"]=frames.count; report["failed"]=failed
        report["playing"]=playing
        report["hz"]=hz
        report["size"]=[plan?.width ?? 0,plan?.height ?? 0]
        report["native"]=true
        return report
    }
}

@MainActor final class RealtimeDisplay {
    private let view = MovieSurface()
    private let guide = CAShapeLayer()
    private let clock:PlaybackClock
    private weak var host:NSView?
    private var visible=false
    init?(_ host:NSView, cache:URL) {
        guard let engine=PlaybackClock(cache) else {return nil}
        self.host=host; clock=engine
        view.wantsLayer=true
        view.layer?.masksToBounds=true
        view.layer?.addSublayer(clock.surface)
        guide.fillColor=nil; guide.strokeColor=NSColor.white.withAlphaComponent(0.65).cgColor
        guide.lineDashPattern=[4,4]
        view.layer?.addSublayer(guide)
        view.isHidden=true
        host.addSubview(view,positioned:.above,relativeTo:nil)
    }
    private func layout(_ p:[String:Any]) {
        guard let host=host, let a=p["box"] as? [Double],a.count==11,
              a.allSatisfy({$0.isFinite && abs($0)<100000}),a[8]>0,a[9]>0 else {return}
        let k=host.bounds.width/a[8], h=host.bounds.height/a[9]
        func box(_ n:Int) -> CGRect {
            CGRect(x:a[n]*k,y:host.bounds.height-(a[n+1]+a[n+3])*h,width:a[n+2]*k,height:a[n+3]*h)
        }
        let full=box(0),cut=full.intersection(box(4))
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        if !cut.isEmpty && cut.width>1 && cut.height>1 {
            view.frame=cut
            let f=full.offsetBy(dx:-cut.minX,dy:-cut.minY)
            clock.surface.frame=f
            let path=CGMutablePath()
            path.addRect(f.insetBy(dx:f.width*0.07,dy:f.height*0.07))
            path.addRect(f.insetBy(dx:f.width*0.10,dy:f.height*0.13))
            guide.frame=view.bounds; guide.path=path;guide.isHidden=a[10]==0
        }
        view.isHidden = !visible || cut.isEmpty || p["obscured"] as? Bool == true
        if PlaybackCheck.output != nil {PlaybackCheck.hidden=view.isHidden}
        CATransaction.commit()
    }
    func reset() {
        visible=false;view.isHidden=true
        let c=clock
        c.queue.async { c.reset() }
    }
    func handle(_ p:[String:Any],reply:@escaping(Any?,String?)->Void) {
        guard let op=p["op"] as? String else {reply(nil,"无效请求");return}
        let c=clock,now=(op=="play" && PlaybackCheck.keyStart>0 ? PlaybackCheck.keyStart : CACurrentMediaTime())
        if op=="hide" {visible=false;view.isHidden=true;c.queue.async { c.stop() };reply(true,nil);return}
        if op=="reset" {reset();reply(true,nil);return}
        if op=="layout" { layout(p);reply(true,nil);return }
        if op=="configure" {
            guard let project=p["project"] as? [String:Any],let w=project["width"] as? Int,let h=project["height"] as? Int,
                  [1080,1350,1920].contains(w),[1080,1350,1920].contains(h) else {reply(false,nil);return}
            visible=true;layout(p)
            c.surface.drawableSize=CGSize(width:w,height:h)
            c.queue.async {
                let ok=c.install(project)
                DispatchQueue.main.async {reply(ok,nil)}
            }
            return
        }
        let pos=p["time"] as? Double ?? 0, end=p["end"] as? Double ?? 0
        guard pos.isFinite && end.isFinite && pos>=0 && pos<200000 && end<200000 else {reply(false,nil);return}
        if op=="play" || op=="seek" {visible=true;layout(p)}
        c.queue.async {
            var result:Any=true
            switch op {
            case "play":
                if c.start(pos,end:end,at:now) {result=["lead":c.lead()]} else {result=false}
            case "seek": c.seek(pos,hover:p["hover"] as? Bool == true,at:now)
            case "pause": c.stop()
            case "stats": result=c.stats(details:p["details"] as? Bool == true)
            case "measureSkim": c.clearSkimStats()
            case "snapshot": result=c.snapshot(pos) ?? ""
            default: result=false
            }
            let response=result
            DispatchQueue.main.async {reply(response,nil)}
        }
    }
}
