// Compile alongside ElevenKeychain.swift using -D SHOTATLAS_KEYCHAIN_TEST.
#if SHOTATLAS_KEYCHAIN_TEST
import Foundation

@main struct ElevenKeychainTest {
    enum Failure: Error { case unexpectedResult }

    static func main() throws {
        if CommandLine.arguments.count == 2 {
            guard let id = UUID(uuidString: CommandLine.arguments[1]) else { throw Failure.unexpectedResult }
            let store = ElevenKeychain(testID: id)
            let expected = FileHandle.standardInput.readDataToEndOfFile()
            guard try store.exists(), try Data(store.read().utf8) == expected else { throw Failure.unexpectedResult }
            return
        }
        let id = UUID()
        let store = ElevenKeychain(testID: id)
        guard try !store.exists() else { throw Failure.unexpectedResult }
        defer { try? store.remove() }
        let first = UUID().uuidString
        try store.save(" \t" + first + "\n")
        guard try store.exists(), try store.read() == first else { throw Failure.unexpectedResult }
        for invalid in ["short", first + " 中", first + "\nextra", first + "é", String(repeating: "x", count: 2049)] {
            do {
                try store.save(invalid)
                throw Failure.unexpectedResult
            } catch let error as LocalizedError {
                guard !error.localizedDescription.contains(invalid) else { throw Failure.unexpectedResult }
            }
        }
        guard try store.read() == first else { throw Failure.unexpectedResult }
        let second = UUID().uuidString
        try store.save(second)
        let child = Process(), input = Pipe()
        child.executableURL = URL(fileURLWithPath: CommandLine.arguments[0])
        child.arguments = [id.uuidString]
        child.standardInput = input
        try child.run()
        input.fileHandleForWriting.write(Data(second.utf8))
        input.fileHandleForWriting.closeFile()
        child.waitUntilExit()
        guard child.terminationStatus == 0 else { throw Failure.unexpectedResult }
        try store.remove()
        guard try !store.exists() else { throw Failure.unexpectedResult }
        try store.remove()
        print("PASS isolated create, validation, rotation, read from new process, removal")
    }
}
#endif
