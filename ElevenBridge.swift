import AppKit
import Foundation

/// A native-only input and submit path. There is intentionally no "get key" action.
/// The existing Python service owns one-use approval and ElevenLabs HTTPS requests.
@MainActor
final class ElevenBridge {
    private let store: ElevenKeychain
    private var active = false
    init(store: ElevenKeychain = ElevenKeychain()) { self.store = store }

    private struct Problem: LocalizedError {
        let errorDescription: String?
        init(_ text: String) { errorDescription = text }
    }

    private func prompt(in window: NSWindow, remove: Bool, saved: Bool) async -> String? {
        let alert = NSAlert()
        alert.messageText = remove ? "从本机移除 ElevenLabs API Key？" :
                             (saved ? "更换 ElevenLabs API Key" : "配置 ElevenLabs API Key")
        alert.informativeText = remove
            ? "这会移除 shotAtlas 在本机钥匙串保存的密钥。已生成的音频会保留，ElevenLabs 账户中的密钥仍然有效。"
            : "保存到这台 Mac 的登录钥匙串，供口播配镜和剪辑台共同使用。保存时不联网。发送文案或录音前仍需确认。"
        let field = NSSecureTextField(frame: NSRect(x: 0, y: 0, width: 370, height: 28))
        if !remove {
            field.placeholderString = "粘贴 ElevenLabs API Key"
            field.setAccessibilityLabel("ElevenLabs API Key")
            field.isAutomaticTextCompletionEnabled = false
            alert.accessoryView = field
            alert.window.initialFirstResponder = field
        }
        alert.addButton(withTitle: remove ? "移除密钥" : "保存到钥匙串")
        alert.addButton(withTitle:"取消").keyEquivalent = "\u{1b}"
        if remove {
            alert.buttons[0].hasDestructiveAction = true
            alert.buttons[0].keyEquivalent = ""
        }
        defer { field.stringValue = "" }
        let choice: NSApplication.ModalResponse = await withCheckedContinuation { continuation in
            alert.beginSheetModal(for:window) { continuation.resume(returning:$0) }
        }
        return choice == .alertFirstButtonReturn ? field.stringValue : nil
    }

    func handle(_ request: [String:Any], window: NSWindow, port: Int, token: String,
                stillCurrent: @escaping () -> Bool, reply: @escaping (Any?,String?) -> Void) {
        guard !active, window.attachedSheet == nil, let action = request["action"] as? String,
              ["status","save","remove","run"].contains(action) else {
            reply(nil,"请先完成当前操作"); return
        }
        active = true
        Task {
            defer { active = false }
            do {
                let store = self.store
                if action == "run" {
                    guard let payload = request["payload"] as? [String:Any] else { throw Problem("请重新核对配音请求") }
                    let result = try await run(payload, port:port, token:token, stillCurrent:stillCurrent)
                    reply(result,nil)
                    return
                }
                let saved = try await Task.detached { try store.exists() }.value
                if action == "status" || (action == "remove" && !saved) {
                    reply(["saved":saved],nil); return
                }
                guard stillCurrent(), window.attachedSheet == nil else { throw Problem("本次会话已变化，请重新打开配音工作室") }
                guard let entry = await prompt(in:window, remove:action == "remove", saved:saved) else {
                    reply(["saved":saved,"cancelled":true],nil); return
                }
                guard stillCurrent() else { throw Problem("本次会话已变化，请重试") }
                if action == "save" { try await Task.detached { try store.save(entry) }.value }
                else { try await Task.detached { try store.remove() }.value }
                reply(["saved":action == "save"],nil)
            } catch { reply(nil,error.localizedDescription) }
        }
    }

    private final class NoRedirect: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
            completionHandler(nil)
        }
    }

    // Never accept a caller-specified operation, address or header. The same
    // server-side approval ticket is required as for one-time credentials.
    func run(_ payload: [String:Any], port: Int, token: String,
             stillCurrent: () -> Bool) async throws -> Any {
        let allowed = Set(["provider","mode","ticket","authorizeOnce","lines","asset","rights","name","start","length"])
        guard Set(payload.keys).isSubset(of:allowed), payload["provider"] as? String == "eleven",
              let mode = payload["mode"] as? String, ["tts","voices","clone"].contains(mode),
              let ticket = payload["ticket"] as? String, ticket.utf8.count == 48,
              ticket.allSatisfy({ $0.isHexDigit && $0.isASCII }),
              let auth = payload["authorizeOnce"] as? NSNumber, CFGetTypeID(auth) == CFBooleanGetTypeID(),
              auth.boolValue, (1...65535).contains(port), stillCurrent() else {
            throw Problem("请重新核对 ElevenLabs 请求")
        }
        let store = self.store
        let value = try await Task.detached { try store.read() }.value
        guard stillCurrent() else { throw Problem("本机服务已变化，请重新打开配音工作室") }
        let base = "http://127.0.0.1:\(port)"
        var request = URLRequest(url:URL(string:base + "/api/studio")!)
        request.httpMethod = "POST"
        request.setValue(base, forHTTPHeaderField:"Origin")
        request.setValue("application/json", forHTTPHeaderField:"Content-Type")
        request.setValue("1", forHTTPHeaderField:"X-ShotAtlas")
        request.setValue("atlas\(port)=\(token)", forHTTPHeaderField:"Cookie")
        var job = payload
        job["op"] = "voice.run"
        job["key"] = value
        request.httpBody = try JSONSerialization.data(withJSONObject:job)
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.urlCredentialStorage = nil
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.connectionProxyDictionary = [:]
        config.timeoutIntervalForRequest = 700
        config.timeoutIntervalForResource = 710
        let session = URLSession(configuration:config,delegate:NoRedirect(),delegateQueue:nil)
        defer { session.invalidateAndCancel() }
        guard let (data,response) = try? await session.data(for:request),
              let http = response as? HTTPURLResponse, http.url == request.url,
              data.count <= 4*1024*1024,
              let object = try? JSONSerialization.jsonObject(with:data) as? [String:Any],
              let result = try? JSONSerialization.data(withJSONObject:object,options:[.withoutEscapingSlashes]),
              result.range(of:Data(value.utf8)) == nil else {
            throw Problem("本机配音请求未完成，请核对用量后再决定是否重试。")
        }
        if http.statusCode == 400, let text = object["error"] as? String {
            throw Problem(text.contains("HTTP 401") ? "ElevenLabs 拒绝了当前密钥，请点「更换密钥」后重试。" : text)
        }
        guard http.statusCode == 200, stillCurrent(), object["key"] == nil else {
            throw Problem("会话已变化或请求未完成，请核对服务端用量")
        }
        let keep: Set<String> = mode == "tts" ? ["sound","timings"] :
                                mode == "voices" ? ["voices","more"] : ["voice","verification"]
        return object.filter { keep.contains($0.key) }
    }
}
