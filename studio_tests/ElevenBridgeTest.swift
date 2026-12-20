#if SHOTATLAS_KEYCHAIN_TEST
import Foundation
@main struct ElevenBridgeTest {
    enum Failure: Error { case invalid, permitted }
    @MainActor static func main() async throws {
        let input = FileHandle.standardInput.readDataToEndOfFile()
        guard let message = try JSONSerialization.jsonObject(with:input) as? [String:Any],
              let port=message["port"] as? Int,let token=message["token"] as? String,
              let job=message["job"] as? [String:Any],
              let key=message["value"] as? String else { throw Failure.invalid }
        let store = ElevenKeychain(testID:UUID())
        try store.save(key)
        defer { try? store.remove() }
        let bridge=ElevenBridge(store:store)
        func run(_ payload:[String:Any]) async throws -> Any {
            try await bridge.run(payload,port:port,token:token,stillCurrent:{ true })
        }
        for bad in [["provider":"hosted"],["op":"voice.list"],["key":"dummy"],
                    ["domain":"localhost"],["mode":"foo"]] {
            do {
                _ = try await run(job.merging(bad) { _,b in b })
                throw Failure.permitted
            } catch is Failure { throw Failure.permitted }
            catch { if error.localizedDescription.contains(key) { throw Failure.invalid } }
        }
        guard let reply=try await run(job) as? [String:Any],
              let voices=reply["voices"] as? [[String:String]],voices.first?["id"]=="local_mock",
              reply["key"]==nil else {throw Failure.invalid}
        do {
            _ = try await run(job)
            throw Failure.permitted
        } catch is Failure {throw Failure.permitted}
        catch {guard error.localizedDescription.contains("授权已过期") else {throw Failure.invalid}}
        print("PASS native keychain → authenticated local voice service, provider isolation and single use")
    }
}
#endif
