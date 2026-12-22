import AppKit
import CryptoKit

// A local conversation follows an actual file, never a title or a screen position.
// A window number remains the only destination for an in-flight action.
enum DocumentIdentity {
    static func token(pid: pid_t, id: Int, bundle: String) -> String? {
        guard id > 0, !bundle.isEmpty, bundle != "com.apple.finder",
              bundle != "com.tencent.xinWeChat", bundle != "com.alibaba.DingTalkMac" else { return nil }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.09)
        var raw: CFTypeRef?
        guard AXUIElementCopyAttributeValue(app, kAXWindowsAttribute as CFString, &raw) == .success,
              let windows = raw as? [AXUIElement] else { return nil }
        for window in windows {
            var number: CGWindowID = 0
            guard _AXUIElementGetWindow(window, &number) == .success, Int(number) == id else { continue }
            AXUIElementSetMessagingTimeout(window, 0.09)
            guard AXUIElementCopyAttributeValue(window, kAXDocumentAttribute as CFString, &raw) == .success,
                  let text = raw as? String else { return nil }
            return token(document: text, bundle: bundle)
        }
        return nil
    }

    static func token(document: String, bundle: String) -> String? {
        guard let url = document.hasPrefix("/") ? URL(fileURLWithPath: document) : URL(string: document),
              url.isFileURL, ["", "localhost"].contains(url.host ?? ""), url.path.hasPrefix("/"),
              let values = try? url.resourceValues(forKeys: [.isRegularFileKey, .volumeIsLocalKey]),
              values.isRegularFile == true, values.volumeIsLocal == true else { return nil }
        var info = stat()
        guard stat(url.path, &info) == 0, info.st_ino != 0 else { return nil }
        let born = info.st_birthtimespec
        let key = "\(bundle)|\(info.st_dev)|\(info.st_ino)|\(born.tv_sec).\(born.tv_nsec)"
        return "file-" + SHA256.hash(data: Data(key.utf8)).prefix(16).map { String(format: "%02x", $0) }.joined()
    }
}
