import Foundation
import Security

/// Local login keychain for the ad-hoc signed macOS app. Do not enable the
/// data-protection keychain, which needs a provisioned application identifier.
/// Call off the main thread; the system may request permission to access it.
struct ElevenKeychain: Sendable {
    #if SHOTATLAS_KEYCHAIN_TEST
    // A test binary can never point at the user's production item.
    private let service: String
    init(testID: UUID = UUID()) {
        service = "local.shotatlas.gallery.test." + testID.uuidString
    }
    #else
    private let service = "local.shotatlas.gallery.voice.elevenlabs"
    init() {}
    #endif

    private var item: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: "api.elevenlabs.io",
         kSecAttrSynchronizable as String: false]
    }

    private struct Failure: LocalizedError {
        let errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }

    private func check(_ status: OSStatus) throws {
        switch status {
        case errSecSuccess: return
        case errSecItemNotFound:
            throw Failure("尚未保存 ElevenLabs 密钥，请先配置。")
        case errSecUserCanceled:
            throw Failure("已取消钥匙串授权。")
        case errSecAuthFailed:
            throw Failure("钥匙串授权失败，请检查是否允许 shotAtlas 访问此项。")
        case errSecInteractionNotAllowed, errSecInteractionRequired:
            throw Failure("请解锁本机钥匙串并在 shotAtlas 中重试。")
        case errSecNotAvailable, errSecNoSuchKeychain, errSecNoDefaultKeychain, errSecInvalidKeychain:
            throw Failure("本机钥匙串不可用，请检查登录钥匙串。")
        case errSecDuplicateItem:
            throw Failure("此密钥已存在，请刷新后重试。")
        default:
            throw Failure("本机钥匙串操作失败（系统错误 \(status)）。")
        }
    }

    private func validated(_ value: String) throws -> String {
        let key = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard (12...2048).contains(key.utf8.count),
              key.utf8.allSatisfy({ (0x21...0x7e).contains($0) }) else {
            throw Failure("ElevenLabs API Key 格式无效，请核对后重新输入。")
        }
        return key
    }

    func exists() throws -> Bool {
        var query = item
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        query[kSecReturnAttributes as String] = true
        var attributes: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &attributes)
        if status == errSecItemNotFound { return false }
        try check(status)
        return true
    }

    func save(_ value: String) throws {
        let data = Data(try validated(value).utf8)
        var entry = item
        entry[kSecValueData as String] = data
        entry[kSecAttrLabel as String] = "shotAtlas · ElevenLabs API Key"
        let status = SecItemAdd(entry as CFDictionary, nil)
        if status == errSecDuplicateItem {
            // Rotate in place, retaining ACLs and the old value on failure.
            try check(SecItemUpdate(item as CFDictionary, [kSecValueData as String: data] as CFDictionary))
        } else {
            try check(status)
        }
    }

    func read() throws -> String {
        var query = item
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        query[kSecReturnData as String] = true
        var result: CFTypeRef?
        try check(SecItemCopyMatching(query as CFDictionary, &result))
        guard let data = result as? Data, let value = String(data: data, encoding: .utf8) else {
            throw Failure("无法读取 ElevenLabs 密钥，请重新配置。")
        }
        return try validated(value)
    }

    func remove() throws {
        let status = SecItemDelete(item as CFDictionary)
        if status != errSecItemNotFound { try check(status) }
    }
}
