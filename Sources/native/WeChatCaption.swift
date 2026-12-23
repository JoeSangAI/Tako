import AppKit
import ApplicationServices
import QuartzCore

/// Some versions expose a group heading even when the window picture is
/// unavailable. Only the attached panel uses it. It is never a paste proof.
enum WeChatCaption {
    static func group(_ value: String?) -> String? {
        guard let value, value.count <= 180,
              value.rangeOfCharacter(from: .controlCharacters.union(.newlines)) == nil else { return nil }
        let text = value.trimmingCharacters(in: .whitespaces)
        guard let count = text.range(of: #"[(（]\s*[1-9]\d{0,4}\s*[)）]$"#, options: .regularExpression) else { return nil }
        let name = text[..<count.lowerBound].trimmingCharacters(in: .whitespaces)
        let key = name.filter { $0.isLetter || $0.isNumber }.lowercased()
        guard !key.isEmpty, !["微信", "wechat", "weixin", "聊天", "chats", "搜索", "search", "通讯录", "通訊錄"].contains(key),
              !name.hasSuffix("…"), !name.hasSuffix("...") else { return nil }
        return text
    }

    static func heading(_ box: CGRect, in window: CGRect) -> Bool {
        // A single-digit count and a one-character name can both be
        // narrower than a toolbar button. Neither one is a title on its own.
        window.contains(box) && box.width >= 8 && box.height >= 9 && box.height <= 40 &&
            box.minX >= window.minX + 52 && box.minY >= window.minY + 3 && box.maxY <= window.minY + 51
    }

    /// Clients expose a title as the value of a static label, the title of a
    /// control or just its accessible label. A description is only evidence
    /// when it is a complete group heading, never a fragment or a tooltip.
    static func label(value: String?, title: String?, description: String?) -> String? {
        let texts = [value, title].compactMap { $0?.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        guard texts.allSatisfy({ $0.count <= 180 && $0.rangeOfCharacter(from: .controlCharacters) == nil }),
              Set(texts).count <= 1 else { return nil }
        let named = group(description)
        if let text = texts.first {
            if let named, named != text { return nil }
            return text
        }
        return named
    }

    static func windowInfo(pid: pid_t, windowID: Int, frame: CGRect) -> (group: String?, hidden: Bool)? {
        guard windowID > 0, let id = CGWindowID(exactly: windowID),
              let info = (CGWindowListCopyWindowInfo(.optionIncludingWindow, id) as? [[String: Any]])?.first,
              info[kCGWindowOwnerPID as String] as? pid_t == pid, info[kCGWindowIsOnscreen as String] as? Bool == true,
              let bounds = info[kCGWindowBounds as String] as? NSDictionary,
              CGRect(dictionaryRepresentation: bounds) == frame else { return nil }
        return (group(info[kCGWindowName as String] as? String), info[kCGWindowSharingState as String] as? Int == 0)
    }

    /// Read one non-editable heading in the title bar. Do not enumerate any
    /// chat list or message controls, set focus, press keys or move the pointer.
    static func read(pid: pid_t, windowID: Int, frame: CGRect, hiddenOnly: Bool = false) -> String? {
        guard CGPreflightScreenCaptureAccess(), frame.width >= 240,
              NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
              let info = windowInfo(pid: pid, windowID: windowID, frame: frame),
              !hiddenOnly || info.hidden else { return nil }
        if let title = info.group { return title }
        return accessibleGroup(pid: pid, windowID: windowID, frame: frame)
    }

    static func accessibleGroup(pid: pid_t, windowID: Int, frame: CGRect) -> String? {
        guard AXIsProcessTrusted(), windowID > 0 else { return nil }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.08)
        func attr(_ node: AXUIElement, _ key: String) -> CFTypeRef? {
            var value: CFTypeRef?
            return AXUIElementCopyAttributeValue(node, key as CFString, &value) == .success ? value : nil
        }
        func ownWindow(_ node: AXUIElement) -> Bool {
            var wid: CGWindowID = 0
            return _AXUIElementGetWindow(node, &wid) == .success && Int(wid) == windowID
        }
        let window: AXUIElement
        if let focused = attr(app, kAXFocusedWindowAttribute) {
            guard CFGetTypeID(focused) == AXUIElementGetTypeID(), ownWindow(focused as! AXUIElement) else { return nil }
            window = focused as! AXUIElement
        } else {
            // Some clients omit AXFocusedWindow. The exact window number
            // still has to match. Never take the first window of the app.
            guard let windows = attr(app, kAXWindowsAttribute) as? [AXUIElement],
                  let exact = windows.first(where: ownWindow) else { return nil }
            window = exact
        }
        if let name = group(attr(window, kAXTitleAttribute) as? String) { return name }
        let strip = CGRect(x: frame.minX, y: frame.minY, width: frame.width, height: 52)
        let until = CACurrentMediaTime() + 0.16
        var labels = [WeChatHeaderLayout.Observation]()
        func bounds(_ element: AXUIElement) -> CGRect? {
            guard let origin = attr(element, kAXPositionAttribute), CFGetTypeID(origin) == AXValueGetTypeID(),
                  let extent = attr(element, kAXSizeAttribute), CFGetTypeID(extent) == AXValueGetTypeID() else { return nil }
            var point = CGPoint.zero, size = CGSize.zero
            guard AXValueGetValue(origin as! AXValue, .cgPoint, &point),
                  AXValueGetValue(extent as! AXValue, .cgSize, &size) else { return nil }
            return CGRect(origin: point, size: size)
        }
        // Don't probe a list, scroll view or editable control. Check the
        // rectangle and the exact window before asking a heading for text.
        var seen = [AXUIElement]()
        func inspect(_ element: AXUIElement, role: String) {
            guard ["AXStaticText", "AXHeading", "AXButton"].contains(role),
                  !seen.contains(where: { CFEqual($0, element) }),
                  let box = bounds(element), heading(box, in: frame),
                  let owner = attr(element, kAXWindowAttribute), CFEqual(owner, window) else { return }
            seen.append(element)
            let value = role == "AXStaticText" ? attr(element, kAXValueAttribute) as? String : nil
            guard let text = label(value: value, title: attr(element, kAXTitleAttribute) as? String,
                                   description: attr(element, kAXDescriptionAttribute) as? String) else { return }
            labels.append((box.minX - frame.minX, box.maxX - frame.minX, (box.minY - frame.minY) / 62,
                           (box.maxY - frame.minY) / 62, text, []))
        }
        var budget = 48
        func visit(_ parent: AXUIElement, depth: Int) {
            guard depth <= 4, budget > 0, CACurrentMediaTime() < until else { return }
            var raw: CFArray?
            guard AXUIElementCopyAttributeValues(parent, kAXChildrenAttribute as CFString, 0, budget, &raw) == .success,
                  let children = raw as? [AXUIElement] else { return }
            for element in children {
                guard budget > 0, CACurrentMediaTime() < until else { return }
                budget -= 1
                guard let role = attr(element, kAXRoleAttribute) as? String else { continue }
                if ["AXGroup", "AXSplitGroup", "AXToolbar"].contains(role) {
                    if let box = bounds(element), strip.intersects(box) { visit(element, depth: depth + 1) }
                    continue
                }
                inspect(element, role: role)
            }
        }
        visit(window, depth: 0)
        // Some toolkits identify the title through AXTitleUIElement without
        // listing it as a child. Others expose the label under the title bar
        // only on a point query. This is read-only and scoped to this app.
        if let raw = attr(window, kAXTitleUIElementAttribute), CFGetTypeID(raw) == AXUIElementGetTypeID() {
            let element = raw as! AXUIElement
            if let role = attr(element, kAXRoleAttribute) as? String { inspect(element, role: role) }
        }
        func inTitleBar(_ element: AXUIElement) -> Bool {
            var node = element
            for _ in 0..<8 {
                guard CACurrentMediaTime() < until, let raw = attr(node, kAXParentAttribute),
                      CFGetTypeID(raw) == AXUIElementGetTypeID() else { return false }
                node = raw as! AXUIElement
                if CFEqual(node, window) { return true }
                guard let role = attr(node, kAXRoleAttribute) as? String,
                      ["AXGroup", "AXSplitGroup", "AXToolbar"].contains(role) else { return false }
            }
            return false
        }
        if labels.isEmpty && budget > 0 {
            for fraction: CGFloat in [0.5, 0.4, 0.6, 0.3, 0.7, 0.2] {
                guard CACurrentMediaTime() < until else { return nil }
                var raw: AXUIElement?
                guard AXUIElementCopyElementAtPosition(app, Float(strip.minX + strip.width * fraction),
                                                       Float(strip.midY), &raw) == .success,
                      let element = raw, let role = attr(element, kAXRoleAttribute) as? String,
                      inTitleBar(element) else { continue }
                inspect(element, role: role)
            }
        }
        let rows = WeChatHeaderLayout.read(labels, width: frame.width, known: 0)
        let names = Set(rows.lines.compactMap(group))
        return budget > 0 && CACurrentMediaTime() < until && names.count == 1 ? names.first : nil
    }
}
