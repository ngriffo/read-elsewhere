import Foundation
import CryptoKit

// Verify exactly the public key embedded in the app, independently of Keychain.
do {
    guard CommandLine.arguments.count == 4,
          let keyData = Data(base64Encoded: CommandLine.arguments[1]),
          let signature = Data(base64Encoded: CommandLine.arguments[2]) else {
        throw NSError(domain: "UpdateSignature", code: 1)
    }
    let key = try Curve25519.Signing.PublicKey(rawRepresentation: keyData)
    let payload = try Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[3]))
    guard key.isValidSignature(signature, for: payload) else {
        throw NSError(domain: "UpdateSignature", code: 2)
    }
} catch {
    fputs("Update signature verification failed.\n", stderr)
    exit(1)
}
