// Explicit local diagnostic mode. Normal launches never install this message
// handler. Exercise the release window and editor, using only the demo in RAM.
import AppKit
import WebKit
import QuartzCore

@MainActor enum PlaybackCheck {
    static var keyStart=0.0
    static var hidden=true
    static var observer:Timer?
    static var changes=[[String:Any]]()
    static var origin=0.0
    static func observe(_ window:NSWindow) {
        let state = [NSApp.isActive,window.isKeyWindow,window.occlusionState.contains(.visible),!hidden,window.styleMask.contains(.fullScreen)]
        if let prev=changes.last?["state"] as? [Bool], prev == state {return}
        changes.append(["sec":CACurrentMediaTime()-origin,"state":state])
    }
    static var output: URL?
    static var checkpoints = [[String:Any]]()
    static func write(_ row:[String:Any]) {
        guard let dest=output else { return }
        checkpoints.append(row)
        var usage = rusage()
        getrusage(RUSAGE_SELF,&usage)
        let report:[String:Any]=["visibilityColumns":["appActive","keyWindow","visible","previewLayer","fullScreen"],"changes":changes,"measurements":checkpoints,"appPeakBytes":usage.ru_maxrss,
            "version":Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "",
            "os":ProcessInfo.processInfo.operatingSystemVersionString]
        if let data=try? JSONSerialization.data(withJSONObject:report,options:[.prettyPrinted,.sortedKeys]) {
            try? data.write(to:dest,options:.atomic)
        }
    }
    static func command(_ message:Any,window:NSWindow,browser:WKWebView,reply:@escaping(Any?,String?)->Void) {
        if let record=message as? [String:Any],record["phase"] != nil {
            var row=record;row["atSec"]=CACurrentMediaTime()-origin;write(row);reply(true,nil);return
        }
        switch message as? String {
        case "space":
            window.makeFirstResponder(browser)
            keyStart=CACurrentMediaTime()
            for kind in [NSEvent.EventType.keyDown,.keyUp] {
                if let press=NSEvent.keyEvent(with:kind,location:.zero,modifierFlags:[],
                    timestamp:ProcessInfo.processInfo.systemUptime,windowNumber:window.windowNumber,
                    context:nil,characters:" ",charactersIgnoringModifiers:" ",isARepeat:false,keyCode:49) {
                    window.sendEvent(press)
                }
            }
            reply(true,nil)
        case "full","exit":
            if window.styleMask.contains(.fullScreen) != (message as? String == "full") {window.toggleFullScreen(nil)}
            reply(true,nil)
        case "window":
            let rect=window.frame
            reply(["previewHidden":hidden,"fullscreen":window.styleMask.contains(.fullScreen),"visible":window.occlusionState.contains(.visible),
                   "window":[rect.width,rect.height],"scale":window.backingScaleFactor,
                   "screen":[window.screen?.frame.width ?? 0,window.screen?.frame.height ?? 0]],nil)
        default:reply(false,nil)
        }
    }
    static func run(window:NSWindow,browser:WKWebView,root:URL) {
        let dest=root.appendingPathComponent("deliveries/realtime")
        try? FileManager.default.createDirectory(at:dest,withIntermediateDirectories:true)
        output=dest.appendingPathComponent("App-"+UUID().uuidString.prefix(8)+".json")
        origin=CACurrentMediaTime()
        observer=Timer.scheduledTimer(withTimeInterval:0.15,repeats:true) { _ in
            MainActor.assumeIsolated { observe(window) }
        }
        write(["phase":"started","date":ISO8601DateFormatter().string(from:Date())])
        window.title="shotAtlas · 实拍播放检测（临时编辑不会保存）"
        browser.callAsyncJavaScript(script, arguments:[:],in:nil,in:.page) { result in
            observer?.invalidate();observer=nil
            switch result {
            case .success(let answer):write(["phase":"finished","result":answer as? String ?? "no result"])
            case .failure(let error):write(["phase":"failed","code":(error as NSError).code])
            }
            if window.styleMask.contains(.fullScreen) { window.toggleFullScreen(nil) }
            DispatchQueue.main.asyncAfter(deadline:.now()+1.5) { NSApp.terminate(nil) }
        }
    }
    static let script = #"""
    const pause=ms=>new Promise(ok=>setTimeout(ok,ms)),q=s=>document.querySelector(s)
    const command=v=>webkit.messageHandlers.playbackTest.postMessage(v)
    const record=(phase,values={})=>command({phase,...values})
    const wait=async(test,ms=12000)=>{const end=performance.now()+ms;while(!test()){await pause(30);if(performance.now()>end)throw Error('timeout')}}
    let stage='load'
    try{
      await wait(()=>window.liveTrial && q('.tile') && q('[data-act="page 5"]'))
      const covered=()=>getComputedStyle(q('#splash')).visibility!=='hidden'&&getComputedStyle(q('#splash')).display!=='none'
      await wait(()=>!covered())
      q('[data-act="page 5"]').click()
      const app=window.liveTrial
      await wait(()=>q('#stGrid .sitem'))
      await pause(500)
      stage='prepare'
      await record(stage,app.status())
      app.prepare()
      await pause(900)
      await record('edit',{...app.status(),window:await command('window'),details:await app.stats()})
      if(q('#stMaster')||!app.status().quality.includes('实时'))throw Error('no realtime')
      const measure=async(label)=>{
       stage=label
       app.seek(0)
       await pause(450)
       const start=performance.now()
       app.change()
       await command('space')
       const editToSpace=performance.now()-start
       await wait(()=>app.status().playing,2000)
       await pause(420)
       const rect=q('#stCanvas').getBoundingClientRect()
       await record(label+'-start',{...app.status(),editToSpace,rect:[rect.width,rect.height],window:await command('window'),details:await app.stats()})
       await wait(()=>!app.status().playing,35000)
       await pause(280)
       const details=await app.stats()
       await record(label,{...app.status(),window:await command('window'),details,master:!!q('#stMaster'),position:q('#stClock').textContent})
      }
      await measure('window')
      stage='skim'
      app.seek(0)
      q('[data-tl="fit"]').click()
      await pause(480)
      const bridge=webkit.messageHandlers.atlasPlayback
      await bridge.postMessage({op:'measureSkim'})
      const lane=q('.satl-lane[data-track="v1"]'),boxes=Array.from(lane.querySelectorAll('.satl-clip'),el=>el.getBoundingClientRect())
      const first=boxes[0],last=boxes.at(-1), left=first.left,width=last.right-left
      const baseline=app.status().time
      let visible=0,count=0
      const started=performance.now()
      // Alt suppresses snapping, moving over 24 cuts, then back.
      for(let i=0;i<120;i++){
        const u=i<60?i/60:1-(i-60)/60
        const offset=started+i*1000/30-performance.now()
        if(offset>0)await pause(offset)
        lane.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,pointerType:'mouse',buttons:0,altKey:true,clientX:left+width*(.04+.8*u),clientY:first.top+8}))
        if(!q('.satl-skim').hidden)visible++
        count++
      }
      await pause(160)
      const hover=await app.stats()
      const clock=q('#stClock').textContent
      q('.satl-scroll').dispatchEvent(new PointerEvent('pointerleave',{pointerType:'mouse'}))
      await pause(300)
      await record(stage,{count,visible,hover:clock,restored:q('#stClock').textContent,start:baseline,end:app.status().time,
        yellowHidden:q('.satl-skim').hidden,details:hover})
      // No settle interval after jumping to a new pair of originals.
      for (const second of [17,4,23,9,26]) {
        stage='jump-'+second
        const before=performance.now()
        app.seek(second)
        app.change()
        await command('space')
        const editToSpace=performance.now()-before
        await wait(()=>app.status().playing,2000)
        await pause(1200)
        await command('space')
        await wait(()=>!app.status().playing,2000)
        await pause(110)
        const details=await app.stats()
        // Full hover record is already written separately.
        delete details.skim
        await record(stage,{...app.status(),editToSpace,details,master:!!q('#stMaster')})
      }
      stage='fullscreen'
      q('[data-s="full"]').click()
      await command('full');await pause(1450)
      await measure('fullscreen')
      await command('exit');await pause(1150)
      stage='languages'
      await record(stage,await app.languages())
      stage='overlay'
      await pause(220)
      q('#logoBtn').click()
      await pause(200)
      const splash=covered(),during=await command('window')
      q('#splash').click()
      await wait(()=>!covered())
      await pause(180)
      const after=await command('window')
      await record(stage,{splash,hiddenDuring:during.previewHidden,restored:!after.previewHidden})
      if(splash&&!during.previewHidden||after.previewHidden)throw Error('splash overlay')
      stage='folder'
      q('[data-s="cat:1"]').click()
      await wait(()=>q('#stLocalCount')&&q('[data-s="studioFolder"]')&&q('[data-s="studioFiles"]'))
      await record(stage,{folder:true,files:true})
      return 'complete'
    } catch(e) {
      await record('failure',{stage,message:String(e.message||e).slice(0,130),notice:q('#stNotice')?.textContent?.slice(0,110)||'',quality:q('#stQuality')?.textContent||''})
      return stage
    }
    """#
}
