import AppKit
import ApplicationServices
import Security

// Dedicated to the signed assistant. No AX node, label or client process comes from a tool or a prompt.
enum DesktopAI {
    private static let lane = DispatchQueue(label: "tako.desktop-assistant", qos: .userInitiated)
    private static let client = QwenClient()

    static func run(_ command: [String: Any], base: URL?) async -> [String: Any] {
        await withCheckedContinuation { resumed in
            lane.async { resumed.resume(returning: client.handle(command, base: base)) }
        }
    }
}

private struct Refusal: Error {
    let status: String
    init(_ status: String) { self.status = status }
}

private func attr(_ element: AXUIElement, _ key: String) -> CFTypeRef? {
    var result: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, key as CFString, &result) == .success else { return nil }
    return result
}

private func value(_ element: AXUIElement) -> String? { attr(element, "AXValue") as? String }
private func enabled(_ element: AXUIElement) -> Bool { attr(element, "AXEnabled") as? Bool == true }
private func button(_ element: AXUIElement, _ title: String) -> Bool {
    (attr(element, "AXTitle") as? String == title || attr(element, "AXDescription") as? String == title)
        && attr(element, "AXRole") as? String == "AXButton"
}

private struct Surface {
    let app: NSRunningApplication
    let root: AXUIElement
    let window: AXUIElement
    let identity: String
    let salt: String
    let until: Date
    var account = ""
    var fields: [AXUIElement] = []
    var submissions: [AXUIElement] = []
    var newTasks: [AXUIElement] = []
    var newIcons: [AXUIElement] = []
    var history: [DesktopTurn.Part] = []
    var stopped = false, blocked = false, login = false, home = false, attachment = false
    var pageCount = 0, nodes = 0
    var transcript: DesktopTurn { DesktopTurn(parts: history) }
    var pid: pid_t { app.processIdentifier }

    private static let requirement = #"anchor apple generic and identifier "cn.qwenwork.desktop.mac" and certificate leaf[subject.OU] = "XN6U3EV979""#

    static func official(_ pid: pid_t) -> Bool {
        let flags = SecCSFlags(rawValue: 0)
        var code: SecCode?, condition: SecRequirement?
        return SecCodeCopyGuestWithAttributes(nil, [kSecGuestAttributePid: pid] as CFDictionary, flags, &code) == errSecSuccess
            && SecRequirementCreateWithString(requirement as CFString, flags, &condition) == errSecSuccess
            && code != nil && condition != nil && SecCodeCheckValidity(code!, flags, condition) == errSecSuccess
    }

    // Only a deliberate choice in the panel may open the client. Discovery never calls this.
    static func openClient(until: Date) throws {
        let flags = SecCSFlags(rawValue: 0)
        var condition: SecRequirement?
        guard SecRequirementCreateWithString(requirement as CFString, flags, &condition) == errSecSuccess,
              let condition else { throw Refusal("identity") }
        let folders = FileManager.default.urls(for: .applicationDirectory, in: [.localDomainMask, .userDomainMask])
        for folder in folders {
            for name in ["QwenWorkCN.app", "千问办公.app"] {
                let app = folder.appendingPathComponent(name).resolvingSymlinksInPath()
                guard Date() < until,
                      app.deletingLastPathComponent().standardizedFileURL.path == folder.resolvingSymlinksInPath().path,
                      (try? app.resourceValues(forKeys: [.volumeIsLocalKey]).volumeIsLocal) == true else { continue }
                var code: SecStaticCode?
                guard SecStaticCodeCreateWithPath(app as CFURL, flags, &code) == errSecSuccess, let code,
                      SecStaticCodeCheckValidity(code, flags, condition) == errSecSuccess else { continue }
                DispatchQueue.main.async {
                    guard Date() < until else { return }
                    let config = NSWorkspace.OpenConfiguration()
                    config.activates = true
                    NSWorkspace.shared.openApplication(at: app, configuration: config) { _, _ in }
                }
                return
            }
        }
        throw Refusal("identity")
    }

    static func scan(salt: String, until: Date, probe: Bool = false) throws -> Surface {
        let apps = NSRunningApplication.runningApplications(withBundleIdentifier: "cn.qwenwork.desktop.mac").filter { !$0.isTerminated }
        guard let app = apps.first else { throw Refusal("closed") }
        guard apps.count == 1 else { throw Refusal("ambiguous") }
        guard AXIsProcessTrusted() else { throw Refusal("permission") }
        let pid = app.processIdentifier
        guard official(pid) else { throw Refusal("identity") }
        let root = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(root, 0.35)
        guard let windows = attr(root, "AXWindows") as? [AXUIElement], let window = windows.first else { throw Refusal("closed") }
        var id = CGWindowID(0)
        guard windows.count == 1, _AXUIElementGetWindow(window, &id) == .success, id > 0,
              (attr(window, "AXSheets") as? [AXUIElement] ?? []).isEmpty else { throw Refusal("ambiguous") }
        let identity = "\(pid)/\(id)/\(app.launchDate?.timeIntervalSince1970 ?? 0)"
        var surface = Surface(app: app, root: root, window: window, identity: identity, salt: salt, until: until)
        try surface.walk(window, depth: 0, inPage: false, probe: probe)
        if surface.pageCount == 0 && probe && Date().addingTimeInterval(0.8) < until {
            // Some Electron builds only publish their accessibility tree once a reader announces itself.
            AXUIElementSetAttributeValue(root, "AXManualAccessibility" as CFString, kCFBooleanTrue)
            Thread.sleep(forTimeInterval: 0.35)
            try surface.walk(window, depth: 0, inPage: false, probe: true)
        }
        if surface.login { throw Refusal("signed_out") }
        guard surface.pageCount == 1, !surface.account.isEmpty else { throw Refusal("incompatible") }
        guard Date() < until else { throw Refusal("unavailable") }
        return surface
    }

    mutating func walk(_ node: AXUIElement, depth: Int, inPage: Bool, probe: Bool) throws {
        nodes += 1
        guard nodes <= 1750, depth < 55, Date() < until else { throw Refusal("incompatible") }
        guard let role = attr(node, "AXRole") as? String else { throw Refusal("interrupted") }
        if ["AXSheet", "AXDialog", "AXMenu"].contains(role) { throw Refusal("ambiguous") }
        if ["AXImage", "AXCheckBox", "AXSplitter", "AXScrollBar"].contains(role) { return }
        var page = inPage
        if role == "AXWebArea" {
            guard let title = attr(node, "AXTitle") as? String, ["千问办公", "QwenWork", "QwenWorkCN"].contains(title)
            else { throw Refusal("incompatible") }
            pageCount += 1
            page = true
        }
        if page {
            if role == "AXPopUpButton" || role == "AXButton" {
                let title = attr(node, "AXTitle") as? String ?? ""
                let description = attr(node, "AXDescription") as? String ?? ""
                let label = description.isEmpty ? title : description
                if role == "AXPopUpButton", DesktopTurn.accountMenu(title) {
                    guard account.isEmpty else { throw Refusal("ambiguous") }
                    account = DesktopTurn.fingerprint([salt, title])
                }
                if ["登录/注册", "登录", "Sign in"].contains(label) { login = true }
                if ["移除附件", "移除文件", "删除附件", "取消上传", "Remove attachment", "Remove file"].contains(label) { attachment = true }
                guard role == "AXButton" else { return }
                switch label {
                case "新任务", "New task":
                    if !title.isEmpty { newTasks.append(node) } else { newIcons.append(node) }
                case "发送消息", "Send message": submissions.append(node)
                case "停止", "停止生成", "停止任务", "Stop": stopped = true
                case "确认授权", "允许本次", "始终允许", "允许一次", "同意授权", "Allow once": blocked = true
                case "通用", "通用工作台", "General": home = true
                case "复制", "Copy": history.append(.ownerEnd)
                case "处理已结束", "处理完成", "任务已完成", "Task completed": history.append(.finished)
                case "复制文本", "Copy text": history.append(.copyReply)
                default: break
                }
                return
            }
            if role == "AXTextArea" || role == "AXTextField" {
                let hint = ["AXDescription", "AXPlaceholderValue"].compactMap { attr(node, $0) as? String }
                    .first(where: { !$0.isEmpty })?.filter { !$0.isWhitespace } ?? ""
                if ["添加到队列", "Addtoqueue"].contains(hint) { stopped = true }
                if ["描述任务，输入/调用技能", "描述任务，输入/使用技能", "描述任务", "Describeatask", "Describeatask,type/forSkills"].contains(hint) {
                    var writable = DarwinBoolean(false)
                    if AXUIElementIsAttributeSettable(node, kAXValueAttribute as CFString, &writable) == .success && writable.boolValue {
                        fields.append(node)
                    }
                }
                return
            }
            if role == "AXStaticText" {
                if !probe, let text = value(node), !text.isEmpty {
                    if text == "有什么需要我搞定的？" { home = true }
                    history.append(.text(text))
                }
                return
            }
        }
        let children = attr(node, "AXChildren") as? [AXUIElement] ?? []
        // Do not enumerate previous tasks in the sidebar.
        if page && role == "AXList", let first = children.first,
           (attr(first, "AXChildren") as? [AXUIElement])?.first.flatMap({ attr($0, "AXChildren") as? [AXUIElement] })?.first
            .flatMap({ attr($0, "AXRole") as? String }) == "AXCheckBox" { return }
        for child in children { try walk(child, depth: depth + 1, inPage: page, probe: probe) }
    }

    func validate(_ account: String, window: String, writing: Bool) throws {
        guard self.account == account else { throw Refusal("changed") }
        guard identity == window, !app.isTerminated, Date() < until else { throw Refusal("interrupted") }
        if blocked { throw Refusal("action_required") }
        if !writing { return }
        guard !app.isActive, NSWorkspace.shared.frontmostApplication?.processIdentifier != pid else { throw Refusal("foreground") }
        guard !stopped else { throw Refusal("busy") }
        guard !attachment else { throw Refusal("draft") }
        guard fields.count == 1 && submissions.count == 1 else { throw Refusal("incompatible") }
    }

    func clean(_ account: String, window: String) throws {
        try validate(account, window: window, writing: true)
        guard value(fields[0]) == "", !enabled(submissions[0]) else { throw Refusal("draft") }
    }

    func newConversation() -> AXUIElement? {
        guard let bar = attr(root, "AXMenuBar") else { return nil }
        func children(_ parent: AXUIElement) -> [AXUIElement] {
            attr(parent, "AXChildren") as? [AXUIElement] ?? []
        }
        var result: [AXUIElement] = []
        for entry in children(bar as! AXUIElement) {
            for menu in children(entry) {
                for item in children(menu) where attr(item, "AXRole") as? String == "AXMenuItem" {
                    guard let title = attr(item, "AXTitle") as? String, ["新建对话", "新任务", "New conversation", "New task"].contains(title),
                          (attr(item, "AXMenuItemCmdChar") as? String)?.uppercased() == "N",
                          (attr(item, "AXMenuItemCmdModifiers") as? NSNumber)?.intValue == 0, enabled(item)
                    else { continue }
                    result.append(item)
                }
            }
        }
        return result.count == 1 ? result[0] : nil
    }

    func startTask() throws {
        // Some Electron builds acknowledge a sidebar press while leaving the old task in place.
        // Prefer the client's native command. Never press a second control on an uncertain result.
        let controls = newTasks.isEmpty ? newIcons : newTasks
        guard let action = newConversation() ?? (controls.count == 1 ? controls.first : nil), enabled(action),
              Date() < until, !app.isActive, !app.isTerminated, value(fields[0]) == "", !enabled(submissions[0]),
              AXUIElementPerformAction(action, kAXPressAction as CFString) == .success
        else { throw Refusal("interrupted") }
    }
}

private final class Gate {
    let token: String
    let base: URL
    let until: Date
    init(_ token: String, _ base: URL, _ until: Date) {
        self.token = token
        self.base = base
        self.until = until
    }

    private final class Result: @unchecked Sendable {
        let ready = DispatchSemaphore(value: 0)
        var ok = false
    }

    // Runs only on the serial worker. A cancelled/expired turn cannot sit in the native queue and fire later.
    func confirm(_ phase: String) throws {
        guard Date() < until, base.scheme == "http", base.host == "127.0.0.1",
              var parts = URLComponents(url: base, resolvingAgainstBaseURL: false) else { throw Refusal("interrupted") }
        parts.path = "/native/assistant-current"
        guard let url = parts.url else { throw Refusal("interrupted") }
        var request = URLRequest(url: url, timeoutInterval: 1)
        request.httpMethod = "POST"
        request.httpBody = try JSONSerialization.data(withJSONObject: ["gate": token, "phase": phase])
        let result = Result()
        let session = URLSession(configuration: .ephemeral)
        let task = session.dataTask(with: request) { data, reply, _ in
            defer { result.ready.signal() }
            if let data, (reply as? HTTPURLResponse)?.statusCode == 200,
               let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                result.ok = object["ok"] as? Bool == true
            }
        }
        task.resume()
        defer { session.invalidateAndCancel() }
        guard result.ready.wait(timeout: .now() + 1.1) == .success, result.ok, Date() < until else { throw Refusal("interrupted") }
    }
}

private extension Surface {
    func currentField(_ field: AXUIElement, _ expected: String, focused: Bool = false) -> Bool {
        guard Date() < until, !app.isActive, !app.isTerminated,
              NSWorkspace.shared.frontmostApplication?.processIdentifier != pid,
              let win = attr(field, "AXWindow"), CFEqual(win, window),
              value(field) == expected else { return false }
        if !focused { return true }
        // Background Electron windows can expose the focused field without an app-level focused element.
        if let current = attr(root, "AXFocusedUIElement") { return CFEqual(current, field) }
        return attr(field, "AXFocused") as? Bool == true
    }

    // Electron can update AXValue before its editor's input event. A balanced space and
    // backspace, only on this field and addressed only to the verified process, wakes the editor.
    // No clipboard, global event, focus change or Enter key.
    func key(_ code: CGKeyCode, _ field: AXUIElement, _ expected: String) throws {
        guard [124, 49, 51].contains(code), currentField(field, expected, focused: true),
              let down = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: true),
              let up = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: false) else { throw Refusal("interrupted") }
        down.flags = []; up.flags = []
        down.postToPid(pid); up.postToPid(pid)
        Thread.sleep(forTimeInterval: 0.045)
    }

    /// Poll only while this editor still belongs to the same background task.
    private func wait(_ seconds: Double, until ready: () -> Bool) -> Bool {
        let end = min(until, Date().addingTimeInterval(seconds))
        repeat {
            if ready() { return true }
            Thread.sleep(forTimeInterval: 0.035)
        } while Date() < end && !app.isActive && !app.isTerminated
        return false
    }

    func write(_ text: String) throws {
        let field = fields[0], send = submissions[0]
        guard currentField(field, ""), !enabled(send) else { throw Refusal("draft") }
        if !currentField(field, "", focused: true) {
            // This editor's local insertion point only. Never activate the application or window.
            AXUIElementSetAttributeValue(field, kAXFocusedAttribute as CFString, kCFBooleanTrue)
        }
        guard wait(0.6, until: { currentField(field, "", focused: true) }), !enabled(send)
        else { throw Refusal("interrupted") }
        // Some Electron versions acknowledge AXSelectedText without inserting anything.
        // Set the empty field once. Never retry a delayed response with a second insertion.
        let attribute = kAXValueAttribute as CFString
        guard currentField(field, "", focused: true), !enabled(send) else { throw Refusal("interrupted") }
        let wrote = AXUIElementSetAttributeValue(field, attribute, text as CFString)
        var owned = text
        var ready = false
        defer { if !ready { clearOwnDraft(owned) } }
        guard wrote == .success, wait(0.95, until: { currentField(field, text, focused: true) })
        else { throw Refusal("interrupted") }
        if wait(0.22, until: { currentField(field, text) && enabled(send) }) { ready = true; return }
        try key(124, field, text)
        if enabled(send), currentField(field, text) { ready = true; return }
        try key(49, field, text)
        guard wait(0.9, until: { value(field) != text }), let edited = value(field),
              edited.utf16.count == text.utf16.count + 1 else { throw Refusal("interrupted") }
        let offset = zip(edited.utf16, text.utf16).enumerated().first(where: { $0.element.0 != $0.element.1 })?.offset ?? text.utf16.count
        let range = NSRange(location: offset, length: 1)
        guard (edited as NSString).substring(with: range) == " ",
              (edited as NSString).replacingCharacters(in: range, with: "") == text else { throw Refusal("interrupted") }
        owned = edited
        try key(51, field, edited)
        guard wait(0.9, until: { currentField(field, text) }) else { throw Refusal("interrupted") }
        owned = text
        guard wait(0.8, until: { currentField(field, text) && enabled(send) }) else { throw Refusal("interrupted") }
        ready = true
    }

    func clearOwnDraft(_ text: String) {
        guard let field = fields.first, fields.count == 1, submissions.count == 1,
              !text.isEmpty, currentField(field, text), !attachment,
              AXUIElementSetAttributeValue(field, kAXValueAttribute as CFString, "" as CFString) == .success
        else { return }
        let send = submissions[0]
        if wait(0.22, until: { currentField(field, "") && !enabled(send) }) { return }
        // Chromium may still hold the cleared value internally. Resync only an empty field we own.
        guard currentField(field, "", focused: true), enabled(send), (try? key(49, field, "")) != nil,
              wait(0.6, until: { currentField(field, " ", focused: true) }),
              (try? key(51, field, " ")) != nil else { return }
        _ = wait(0.6, until: { !enabled(send) && (value(field) == "" || value(field) == "\n") })
        if currentField(field, "\n", focused: true), !enabled(send) {
            AXUIElementSetAttributeValue(field, kAXValueAttribute as CFString, "" as CFString)
        }
    }
}

private final class QwenClient {
    private var receipt: DesktopReceipt?

    func handle(_ command: [String: Any], base: URL?) -> [String: Any] {
        do {
            guard command["provider"] as? String == "qwenwork",
                  ProcessInfo.processInfo.environment["TAKO_HOME"] == nil,
                  let op = command["operation"] as? String, ["probe", "submit", "read", "open"].contains(op),
                  let salt = command["salt"] as? String, salt.count == 64,
                  let epoch = command["until"] as? Double else { throw Refusal("unavailable") }
            let until = Date(timeIntervalSince1970: epoch)
            guard until > Date(), until.timeIntervalSinceNow <= 15 else { throw Refusal("unavailable") }
            if op == "open" {
                try Surface.openClient(until: until)
                return ["status": "opening"]
            }
            if let previous = receipt, Date().timeIntervalSince(previous.submitted) > 840 { receipt = nil }
            var surface = try Surface.scan(salt: salt, until: until, probe: op == "probe")
            if op == "probe" {
                guard surface.stopped || (surface.fields.count == 1 && surface.submissions.count == 1)
                else { throw Refusal("incompatible") }
                return ["status": "ready", "account": surface.account]
            }
            guard let account = command["account"] as? String,
                  let turn = command["turn"] as? String, turn.count == 32 else { throw Refusal("changed") }
            if op == "read" {
                guard let receipt, receipt.turn == turn, receipt.account == account else { throw Refusal("uncertain") }
                try surface.validate(account, window: receipt.window, writing: false)
                return receipt.read(surface.transcript, busy: surface.stopped)
            }
            guard let base, let permit = command["gate"] as? String, permit.count == 64,
                  let prior = command["session"] as? String, prior.isEmpty || prior.count == 64,
                  let text = command["text"] as? String, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  text.utf16.count <= 32000, !text.utf8.contains(0), receipt?.turn != turn else { throw Refusal("interrupted") }

            let gate = Gate(permit, base, until), identity = surface.identity
            try surface.clean(account, window: identity)
            try gate.confirm("prepare")
            if prior.isEmpty {
                // Do not reuse a conversation belonging to the owner or a different Tako window.
                if surface.transcript.hasHistory {
                    guard surface.transcript.last != nil else { throw Refusal("busy") }
                    try surface.startTask()
                    for _ in 0..<14 {
                        Thread.sleep(forTimeInterval: 0.15)
                        guard Date() < until else { throw Refusal("interrupted") }
                        guard let fresh = try? Surface.scan(salt: salt, until: until) else { continue }
                        surface = fresh
                        if surface.home && !surface.transcript.hasHistory && surface.fields.count == 1 { break }
                    }
                }
                guard surface.home, !surface.transcript.hasHistory else { throw Refusal("incompatible") }
            } else if surface.transcript.last?.key != prior {
                throw Refusal("expired")
            }

            try surface.clean(account, window: identity)
            let before = surface.transcript.count
            try gate.confirm("write")
            var attempted = false
            try surface.write(text)
            defer { if !attempted { surface.clearOwnDraft(text) } }
            let final = try Surface.scan(salt: salt, until: until)
            try final.validate(account, window: identity, writing: true)
            guard CFEqual(final.fields[0], surface.fields[0]), CFEqual(final.submissions[0], surface.submissions[0]),
                  final.transcript.count == before, prior.isEmpty ? !final.transcript.hasHistory : final.transcript.last?.key == prior
            else { throw Refusal("interrupted") }
            let field = final.fields[0], send = final.submissions[0]
            guard final.currentField(field, text), enabled(send), button(send, "发送消息") || button(send, "Send message")
            else { throw Refusal("interrupted") }
            try gate.confirm("commit")
            guard final.currentField(field, text), enabled(send) else { throw Refusal("interrupted") }
            attempted = true
            receipt = DesktopReceipt(turn: turn, account: account, window: identity, prior: prior, question: text,
                                     before: before, submitted: Date())
            guard AXUIElementPerformAction(send, kAXPressAction as CFString) == .success else { throw Refusal("uncertain") }
            return ["status": "accepted", "turn": turn]
        } catch let refusal as Refusal {
            return ["status": refusal.status, "turn": command["turn"] as? String ?? ""]
        } catch {
            return ["status": "unavailable"]
        }
    }
}
