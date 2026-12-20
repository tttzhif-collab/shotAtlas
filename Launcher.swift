import AppKit
import WebKit
import UniformTypeIdentifiers
import Foundation

private let standalone = Bundle.main.object(forInfoDictionaryKey: "ShotAtlasStandalonePackage") as? Bool == true
private let folder: URL = {
    if standalone {
        let root = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return root.appendingPathComponent("shotAtlas/1.4.2", isDirectory: true)
    }
    if let path = Bundle.main.object(forInfoDictionaryKey: "ShotAtlasProjectRoot") as? String,
       path.hasPrefix("/") {
        return URL(fileURLWithPath: path, isDirectory: true).resolvingSymlinksInPath()
    }
    return Bundle.main.bundleURL.deletingLastPathComponent().resolvingSymlinksInPath()
}()
// The signed bundle stays read-only. Publish the new workspace only after a full copy.
private func installStandalonePackage() throws {
    guard standalone, let resources = Bundle.main.resourceURL else { return }
    let fm = FileManager.default
    if fm.fileExists(atPath: folder.path) {
        guard fm.fileExists(atPath: folder.appendingPathComponent("server.py").path),
              fm.isExecutableFile(atPath: folder.appendingPathComponent("runtime/py/bin/python3").path) else {
            throw NSError(domain: "shotAtlas", code: 2, userInfo: [
                NSLocalizedDescriptionKey: "安装目录已经存在，但运行文件不完整。请保留数据并联系作者。"
            ])
        }
        return
    }
    let base = folder.deletingLastPathComponent()
    try fm.createDirectory(at: base, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
    let stage = base.appendingPathComponent(".install-" + UUID().uuidString)
    defer { try? fm.removeItem(at: stage) }
    try fm.copyItem(at: resources.appendingPathComponent("Workspace", isDirectory: true), to: stage)
    try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: stage.path)
    try fm.moveItem(at: stage, to: folder)
}

private let dataFolder = folder.appendingPathComponent("data", isDirectory: true)
private let sessionFile = dataFolder.appendingPathComponent("session.json")
private struct Service: Decodable, Equatable {
    let pid: Int32
    let port: Int
    let token: String
    var home: URL { URL(string: "http://127.0.0.1:\(port)")! }
    static func current() -> Service? {
        guard let data = try? Data(contentsOf: sessionFile), data.count < 16384,
              let s = try? JSONDecoder().decode(Service.self, from: data),
              s.pid > 0, (1...65535).contains(s.port), !s.token.isEmpty,
              s.token.range(of: "^[a-zA-Z0-9._~=-]+$", options: .regularExpression) != nil
        else { return nil }
        return s
    }
    func owns(_ u: URL?) -> Bool {
        u?.scheme == "http" && u?.host == "127.0.0.1" && u?.port == port && u?.user == nil && u?.password == nil
    }
}

private final class LocalRequests: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

@MainActor
private final class GalleryView: WKWebView {
    var acceptsPaths: Bool = false
    var editingTimeline = false
    // Leave native text editing and all non-editor shortcuts to AppKit.
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if editingTimeline, acceptsPaths, event.type == .keyDown,
           event.modifierFlags.contains(.command),
           !event.modifierFlags.contains(.option), !event.modifierFlags.contains(.control),
           let key = event.charactersIgnoringModifiers?.lowercased(),
           ["a","b","c","d","g","k","n","s","v","x","y","z"].contains(key) {
            callAsyncJavaScript(
                "document.dispatchEvent(new KeyboardEvent('keydown', {key, metaKey:true, shiftKey:shift, bubbles:true, cancelable:true}))",
                arguments:["key":key, "shift":event.modifierFlags.contains(.shift)],
                in:nil, in:.page, completionHandler:nil)
            return true
        }
        return super.performKeyEquivalent(with:event)
    }
    private func localDrag(_ sender: NSDraggingInfo) -> Bool {
        acceptsPaths && sender.draggingPasteboard.canReadObject(
            forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true])
    }
    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        localDrag(sender) ? .copy : super.draggingEntered(sender)
    }
    override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
        localDrag(sender) ? .copy : super.draggingUpdated(sender)
    }
    override func prepareForDragOperation(_ sender: NSDraggingInfo) -> Bool {
        localDrag(sender) || super.prepareForDragOperation(sender)
    }
    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard localDrag(sender), let files = sender.draggingPasteboard.readObjects(
            forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL], !files.isEmpty
        else { return super.performDragOperation(sender) }
        // WebKit strips local paths in HTML drops. Supply only the URLs the user actually dropped.
        var args: [String: Any] = ["paths": files.map(\.path), "image": ""]
        if files.count == 1, let f = files.first,
           let type = UTType(filenameExtension: f.pathExtension), type.conforms(to: .image),
           let mime = type.preferredMIMEType, ["image/jpeg","image/png","image/webp","image/avif"].contains(mime),
           let size = try? f.resourceValues(forKeys: [.fileSizeKey]).fileSize, size <= 20_000_000,
           let data = try? Data(contentsOf: f) {
            args["image"] = "data:\(mime);base64," + data.base64EncodedString()
        }
        callAsyncJavaScript("document.dispatchEvent(new CustomEvent('shot-drop',{detail:{paths,image}}))",
                            arguments: args, in: nil, in: .page, completionHandler: nil)
        return true
    }
}

@MainActor
private final class Launcher: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate,
                              WKUIDelegate, WKScriptMessageHandlerWithReply {
    private var window: NSWindow!
    private var browser: GalleryView!
    private var preview: RealtimeDisplay?
    private let eleven = ElevenBridge()
    private let measurement = CommandLine.arguments.contains("--measure-live")
    private var measured = false
    private let loading = NSStackView()
    private let message = NSTextField(wrappingLabelWithString: "正在连接 shotAtlas…")
    private let retry = NSButton()
    private let progress = NSProgressIndicator()
    private var bootstrap: Process?
    private var mediaReady = false
    private var child: Process?
    private var service: Service?
    private var worker: Task<Void, Never>?
    private var check: Timer?
    private var checking = false
    private var failures = 0
    private var stopping = false
    private var recentStarts: [Date] = []
    private let localRequests: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 2.5
        config.timeoutIntervalForResource = 3.5
        config.connectionProxyDictionary = [:]
        return URLSession(configuration: config, delegate: LocalRequests(), delegateQueue: nil)
    }()

    func applicationDidFinishLaunching(_ notification: Notification) {
        makeMenu()
        let config = WKWebViewConfiguration()
        config.mediaTypesRequiringUserActionForPlayback = []
        config.websiteDataStore = .nonPersistent()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "shotPicker")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "atlasPlayback")
        if !measurement {
            config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "atlasEleven")
        }
        if measurement {
            config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "playbackTest")
        }
        browser = GalleryView(frame: .zero, configuration: config)
        browser.uiDelegate = self
        browser.navigationDelegate = self
        browser.allowsBackForwardNavigationGestures = false
        browser.registerForDraggedTypes([.fileURL])
        browser.underPageBackgroundColor = NSColor(srgbRed: 0.953, green: 0.961, blue: 0.957, alpha: 1)
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let rect = NSRect(x: 0, y: 0, width: min(1560, screen.width * 0.95), height: min(1050, screen.height * 0.91))
        window = NSWindow(contentRect: rect, styleMask: [.titled,.closable,.miniaturizable,.resizable],
                          backing: .buffered, defer: false)
        window.delegate = self
        window.title = "shotAtlas · 智能素材剪辑工作台"
        window.appearance = NSAppearance(named: .aqua)
        window.backgroundColor = browser.underPageBackgroundColor
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 800, height: 560)
        window.center()
        window.setFrameAutosaveName("ShotAtlasMain")
        if let root = window.contentView {
            browser.frame = root.bounds
            browser.autoresizingMask = [.width,.height]
            root.addSubview(browser)
            loading.orientation = .vertical
            loading.alignment = .centerX
            loading.spacing = 18
            loading.translatesAutoresizingMaskIntoConstraints = false
            let logo = NSImageView(image: NSApp.applicationIconImage)
            logo.widthAnchor.constraint(equalToConstant: 92).isActive = true
            logo.heightAnchor.constraint(equalToConstant: 92).isActive = true
            logo.imageScaling = .scaleProportionallyUpOrDown
            progress.style = .spinning
            progress.controlSize = .small
            message.alignment = .center
            message.font = .systemFont(ofSize: 15, weight: .medium)
            message.preferredMaxLayoutWidth = 470
            retry.title = "重新连接"
            retry.bezelStyle = .rounded
            retry.target = self
            retry.action = #selector(refresh)
            [logo,message,progress,retry].forEach { loading.addArrangedSubview($0) }
            root.addSubview(loading)
            NSLayoutConstraint.activate([loading.centerXAnchor.constraint(equalTo: root.centerXAnchor),
                                         loading.centerYAnchor.constraint(equalTo: root.centerYAnchor)])
        }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        connect()
        check = Timer.scheduledTimer(withTimeInterval: 12, repeats: true) { [weak self] _ in
            Task { @MainActor in await self?.heartbeat() }
        }
    }

    private func report(_ text: String, error: Bool = false) {
        preview?.reset()
        message.stringValue = text
        loading.isHidden = false
        retry.isHidden = !error
        progress.isHidden = error
        if error { progress.stopAnimation(nil) } else { progress.startAnimation(nil) }
        browser.acceptsPaths = false
        browser.isHidden = true
    }

    private func active(_ s: Service) async -> Bool {
        guard let (data, response) = try? await localRequests.data(from: s.home.appendingPathComponent("health")),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let result = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return false }
        return result["ok"] as? Bool == true
    }

    private func heartbeat() async {
        guard !checking, !stopping, worker == nil, let s = service, loading.isHidden else { return }
        checking = true
        defer { checking = false }
        if await active(s) { failures = 0; return }
        guard service == s, !stopping else { return }
        failures += 1
        if failures >= 3 || (Service.current() != nil && Service.current() != s) {
            connect()
        }
    }

    private func launchBackend() throws {
        let python = folder.appendingPathComponent("runtime/py/bin/python3")
        let script = folder.appendingPathComponent("server.py")
        guard FileManager.default.isExecutableFile(atPath: python.path),
              FileManager.default.isReadableFile(atPath: script.path) else {
            throw NSError(domain: "ShotAtlas", code: 1, userInfo: [
                NSLocalizedDescriptionKey: "shotAtlas 找不到本机服务，请检查 \(folder.path) 下的 server.py 和 runtime 文件夹。"])
        }
        recentStarts.removeAll { Date().timeIntervalSince($0) > 60 }
        if recentStarts.count >= 3 {
            throw NSError(domain: "ShotAtlas", code: 2, userInfo: [NSLocalizedDescriptionKey:
                "本机服务多次退出。请检查 data/launcher.log，再重新连接。"])
        }
        try FileManager.default.createDirectory(at: dataFolder, withIntermediateDirectories: true)
        let proc = Process()
        proc.executableURL = python
        proc.currentDirectoryURL = folder
        proc.arguments = [script.path, "--desktop"]
        var env = ProcessInfo.processInfo.environment
        env.removeValue(forKey: "PYTHONPATH")
        env.removeValue(forKey: "PYTHONHOME")
        env.removeValue(forKey: "SHOTATLAS_DATA")
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        proc.environment = env
        proc.standardInput = FileHandle.nullDevice
        let path = dataFolder.appendingPathComponent("launcher.log")
        if !FileManager.default.fileExists(atPath: path.path) {
            FileManager.default.createFile(atPath: path.path, contents: nil, attributes: [.posixPermissions: 0o600])
        }
        let handle = try FileHandle(forWritingTo: path)
        try handle.seekToEnd()
        proc.standardOutput = handle
        proc.standardError = handle
        proc.terminationHandler = { [weak self] proc in
            Task { @MainActor in
                guard let self = self, self.child === proc else { return }
                self.child = nil
                if !self.stopping && self.worker == nil && self.service?.pid == proc.processIdentifier {
                    self.connect()
                }
            }
        }
        try proc.run()
        child = proc
        recentStarts.append(Date())
        try? handle.close()
    }

    // Run the copy off the main thread and consume progress asynchronously.
    // Neither the source checkout nor an existing library is an installation target.
    private func mediaTools(_ arguments: [String]) async throws -> (Int32, String) {
        let proc = Process(), output = Pipe()
        proc.executableURL = folder.appendingPathComponent("runtime/py/bin/python3")
        proc.arguments = ["-IBu", folder.appendingPathComponent("media_tools.py").path] + arguments
        proc.currentDirectoryURL = folder
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = output
        proc.standardError = FileHandle.nullDevice
        try proc.run()
        bootstrap = proc
        defer {
            if proc.isRunning { proc.terminate() }
            bootstrap = nil
        }
        var final = ""
        for try await line in output.fileHandleForReading.bytes.lines {
            try Task.checkCancellation()
            final = line
            if !line.hasPrefix("MISSING ") { report(line) }
        }
        while proc.isRunning { try await Task.sleep(nanoseconds: 40_000_000) }
        return (proc.terminationStatus, final)
    }

    private func prepareStandalone() async throws -> Bool {
        guard standalone, !mediaReady else { return true }
        report("正在准备 shotAtlas 本机运行环境…")
        try await Task.detached(priority: .userInitiated) { try installStandalonePackage() }.value
        try Task.checkCancellation()
        guard !stopping else { return false }
        report("正在检查本机 FFmpeg 和 FFprobe…")
        var (code, line) = try await mediaTools(["--check"])
        if code == 4 && line.hasPrefix("MISSING ") {
            let missing = line.split(separator: " ").dropFirst().map(String.init)
            var sources: [String] = []
            if missing.contains("ffmpeg") { sources.append("FFmpeg 7.1 · files.pythonhosted.org · 约 21.1 MB") }
            if missing.contains("ffprobe") { sources.append("FFprobe 7.1 · ffmpeg.martin-riedl.de · 约 27.5 MB") }
            let alert = NSAlert()
            alert.messageText = "下载缺少的视频处理工具？"
            alert.informativeText = "shotAtlas 需要这些工具读取和导出视频。\n\n" +
                sources.joined(separator: "\n") +
                "\n\n下载后会校验安装包和程序，仅安装到当前用户的 shotAtlas 目录。也可先用 Homebrew 安装 ffmpeg@7，再点「重试」。"
            alert.addButton(withTitle: "下载并安装")
            alert.addButton(withTitle: "暂不下载").keyEquivalent = "\u{1b}"
            guard await alert.beginSheetModal(for: window) == .alertFirstButtonReturn,
                  !stopping, !Task.isCancelled else {
                report("未下载视频工具。可先安装 Homebrew ffmpeg@7，或点「重试」重新选择。", error: true)
                return false
            }
            report("正在准备下载…")
            (code, line) = try await mediaTools(["--download"] + missing)
        }
        guard code == 0 else {
            report(code == 1 && !line.isEmpty ? line : "视频工具准备失败，请检查安装包后重试。", error: true)
            return false
        }
        mediaReady = true
        retry.title = "重新连接"
        return true
    }

    private func connect() {
        guard !stopping, worker == nil else { return }
        report("正在连接 shotAtlas…")
        worker = Task { [weak self] in
            guard let self = self else { return }
            defer { self.worker = nil }
            if standalone && !self.mediaReady {
                self.retry.title = "重试"
                do { guard try await self.prepareStandalone() else { return } }
                catch {
                    if !self.stopping { self.report(error.localizedDescription, error: true) }
                    return
                }
            }
            var launched = self.child?.isRunning == true
            let start = Date()
            while !self.stopping && !Task.isCancelled && Date().timeIntervalSince(start) < 55 {
                if let s = Service.current(), await self.active(s), Service.current() == s {
                    guard !self.stopping else { return }
                    self.service = s
                    self.failures = 0
                    let login = s.home.appendingPathComponent("open").appendingPathComponent(s.token)
                    self.browser.load(URLRequest(url: login, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 20))
                    return
                }
                if !launched {
                    do { try self.launchBackend(); launched = true; self.report("正在启动本地识别服务…") }
                    catch { self.report(error.localizedDescription, error: true); return }
                } else if self.child == nil && Date().timeIntervalSince(start) > 3 {
                    self.report("本机服务启动失败。请检查 data/launcher.log 或关闭占用服务的进程后重试。", error: true)
                    return
                }
                try? await Task.sleep(nanoseconds: 350_000_000)
            }
            if !self.stopping { self.report("本机服务暂未响应，请稍后重试。", error: true) }
        }
    }

    @objc private func refresh() {
        recentStarts.removeAll()
        Task {
            guard await flushDraft() else { return }
            connect()
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let s = service, let u = action.request.url, s.owns(u),
              action.targetFrame?.isMainFrame == true,
              u.path == "/" || u.path == "/open/" + s.token else {
            decisionHandler(.cancel); return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        preview?.reset()
    }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard let s = service, s.owns(webView.url), webView.url?.path == "/" else { return }
        progress.stopAnimation(nil)
        loading.isHidden = true
        browser.isHidden = false
        browser.acceptsPaths = true
        window.makeFirstResponder(browser)
        if measurement && !measured {
            measured=true
            PlaybackCheck.run(window:window,browser:browser,root:folder)
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code != NSURLErrorCancelled && !stopping {
            report("本机页面加载失败，请重新连接。", error: true)
        }
    }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        self.webView(webView, didFailProvisionalNavigation: navigation, withError: error)
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { connect() }

    private func ask(_ text: String, confirm: Bool, done: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = "shotAtlas"
        alert.informativeText = text
        alert.addButton(withTitle: "确定")
        if confirm { alert.addButton(withTitle: "取消").keyEquivalent = "\u{1b}" }
        alert.beginSheetModal(for: window) { answer in done(answer == .alertFirstButtonReturn) }
    }
    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        ask(message, confirm: true, done: completionHandler)
    }
    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        ask(message, confirm: false) { _ in completionHandler() }
    }
    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        guard frame.isMainFrame, service?.owns(frame.request.url) == true else { completionHandler(nil); return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.allowedContentTypes = [.image, .json, .plainText, UTType(filenameExtension: "srt") ?? .plainText, UTType(filenameExtension: "cube") ?? .plainText]
        panel.beginSheetModal(for: window) { response in completionHandler(response == .OK ? panel.urls : nil) }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        guard message.frameInfo.isMainFrame, service?.owns(message.frameInfo.request.url) == true
        else { replyHandler(nil, "来源无效"); return }
        if message.name == "atlasEleven" {
            guard !measurement, !stopping, let session=service, message.webView === browser,
                  session.owns(browser.url), browser.url?.path == "/", browser.acceptsPaths,
                  let request=message.body as? [String:Any] else { replyHandler(nil,"请在 shotAtlas 主窗口操作"); return }
            eleven.handle(request, window:window, port:session.port, token:session.token, stillCurrent:{ [weak self] in
                guard let self = self else { return false }
                return !self.stopping && self.service == session && Service.current() == session &&
                       session.owns(self.browser.url) && self.browser.acceptsPaths
            }, reply:replyHandler)
            return
        }
        if message.name == "atlasPlayback", let p=message.body as? [String:Any] {
            if preview == nil,let root=window.contentView {
                preview=RealtimeDisplay(root,cache:dataFolder.appendingPathComponent("studio/cache",isDirectory:true))
            }
            if let preview=preview {preview.handle(p,reply:replyHandler)}
            else { replyHandler(false,nil) }
            return
        }
        if message.name == "playbackTest" && measurement {
            PlaybackCheck.command(message.body,window:window,browser:browser,reply:replyHandler)
            return
        }
        if let payload = message.body as? [String:String], payload["kind"] == "editorKeys" {
            browser.editingTimeline = payload["on"] == "1"
            replyHandler(true,nil)
            return
        }
        if let payload = message.body as? [String:String], payload["kind"] == "theme",
           let mode = payload["mode"] {
            let dark = mode == "dark"
            window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            let bg = dark
                ? NSColor(srgbRed: 0.035, green: 0.043, blue: 0.063, alpha: 1)
                : NSColor(srgbRed: 0.953, green: 0.961, blue: 0.957, alpha: 1)
            window.backgroundColor = bg
            browser.underPageBackgroundColor = bg
            replyHandler(true, nil)
            return
        }
        if let payload = message.body as? [String:String], payload["kind"] == "saveText",
           let name = payload["name"], let text = payload["content"] {
            let dialog = NSSavePanel()
            dialog.allowedContentTypes = [.plainText]
            dialog.nameFieldStringValue = (name as NSString).lastPathComponent
            dialog.beginSheetModal(for: window) { response in
                guard response == .OK, let url = dialog.url else { replyHandler(false, nil); return }
                do { try Data(text.utf8).write(to: url, options: .withoutOverwriting); replyHandler(true,nil) }
                catch { replyHandler(nil, error.localizedDescription) }
            }
            return
        }
        guard let kind = message.body as? String, ["files","folder","audio","voice","studioFolder","studioFiles","outFolder"].contains(kind) else {
            replyHandler(nil, "请选择本机文件"); return
        }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = kind == "folder" || kind == "studioFolder" || kind == "outFolder"
        panel.canChooseFiles = !panel.canChooseDirectories
        if kind == "studioFolder" { panel.message = "导入所选文件夹及子目录中的视频、图片和音频" }
        if kind == "outFolder" { panel.message = "选择导出位置，shotAtlas 会新建文件夹并保留原件"; panel.canCreateDirectories = true }
        if kind == "studioFiles" { panel.message = "选择视频、图片或音频，可多选" }
        panel.allowsMultipleSelection = kind != "audio" && kind != "voice" && kind != "outFolder"
        if kind == "voice" { panel.allowedContentTypes = [.audio, .movie] }
        if kind == "audio" { panel.allowedContentTypes = [.audio] }
        panel.prompt = "选择"
        panel.beginSheetModal(for: window) { response in
            replyHandler(["paths": response == .OK ? panel.urls.map(\.path) : []], nil)
        }
    }

    private func flushDraft() async -> Bool {
        guard browser.acceptsPaths else { return true }
        do {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                browser.callAsyncJavaScript(
                    "if (typeof window.shotAtlasFlush === 'function') await window.shotAtlasFlush(); return true;",
                    arguments: [:], in: nil, in: .page) { result in
                        switch result {
                        case .success: continuation.resume()
                        case .failure(let error): continuation.resume(throwing: error)
                        }
                    }
            }
            return true
        } catch {
            let alert = NSAlert()
            alert.messageText = "当前草稿可能尚未保存"
            alert.informativeText = "本机服务未能确认保存。继续操作可能丢失最后几次修改。"
            alert.addButton(withTitle: "取消")
            alert.addButton(withTitle: "继续")
            return alert.runModal() == .alertSecondButtonReturn
        }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool { NSApp.terminate(nil); return false }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if stopping { return .terminateLater }
        stopping = true
        if let proc = bootstrap, proc.isRunning { proc.terminate() }
        if measurement {
            // The diagnostic only edits an in-memory copy. A JS flush here can
            // race the full-screen transition and must never persist a fixture.
            check?.invalidate()
            worker?.cancel()
            preview?.reset()
            if let proc=child,proc.isRunning { proc.terminate() }
            return .terminateNow
        }
        Task {
            guard await flushDraft() else {
                stopping = false; NSApp.reply(toApplicationShouldTerminate: false); return
            }
            preview?.reset()
            check?.invalidate()
            worker?.cancel()
            browser.stopLoading()
            if let proc = child, proc.isRunning {
                proc.terminate()
                for _ in 0..<100 {
                    if !proc.isRunning { break }
                    try? await Task.sleep(nanoseconds: 100_000_000)
                }
            }
            NSApp.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }

    private func makeMenu() {
        let bar = NSMenu()
        NSApp.mainMenu = bar
        func add(_ title: String) -> NSMenu {
            let menu = NSMenu(title: title)
            let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
            item.submenu = menu
            bar.addItem(item)
            return menu
        }
        let app = add("shotAtlas")
        app.addItem(withTitle: "关于 shotAtlas", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        app.addItem(.separator())
        app.addItem(withTitle: "隐藏 shotAtlas", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(withTitle: "显示全部", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        app.addItem(.separator())
        app.addItem(withTitle: "退出 shotAtlas", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let file = add("文件")
        for (index, item) in [("导入原片…","o"),("选片篮…","b"),("库维护…",",")].enumerated() {
            let entry = file.addItem(withTitle: item.0, action: #selector(menuAction(_:)), keyEquivalent: item.1)
            entry.target = self
            entry.tag = index
        }
        file.addItem(.separator())
        file.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        let editing = add("编辑")
        for (title, selector, key) in [("撤销","undo:","z"),("重做","redo:","Z"),("剪切","cut:","x"),
                                        ("复制","copy:","c"),("粘贴","paste:","v"),("全选","selectAll:","a")] {
            editing.addItem(withTitle: title, action: Selector(selector), keyEquivalent: key)
        }
        let view = add("显示")
        let refresh = view.addItem(withTitle: "刷新 shotAtlas", action: #selector(self.refresh), keyEquivalent: "r")
        refresh.target = self
        for (index,title) in ["镜头库","以图搜镜","口播配镜","产品档案","原片管理","剪辑台"].enumerated() {
            let entry = view.addItem(withTitle: title, action: #selector(menuAction(_:)), keyEquivalent: String(index+1))
            entry.target = self
            entry.tag = index+3
        }
        let windows = add("窗口")
        windows.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windows.addItem(withTitle: "缩放", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        NSApp.windowsMenu = windows
    }

    @objc private func menuAction(_ sender: NSMenuItem) {
        guard browser.acceptsPaths else { return }
        browser.callAsyncJavaScript("document.dispatchEvent(new CustomEvent('shot-menu',{detail:index}))",
                                    arguments: ["index": sender.tag], in: nil, in: .page, completionHandler: nil)
    }
}

@main private enum ShotAtlas {
    @MainActor static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.regular)
        let launcher = Launcher()
        app.delegate = launcher
        withExtendedLifetime(launcher) { app.run() }
    }
}
