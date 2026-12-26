import Foundation
import QuartzCore

/// A nonactivating panel borrows the keyboard without changing the
/// frontmost application. Only the recipient can navigate a chat list.
enum ChatHeaderInput {
    case ignore, refresh, selection

    static func key(_ code: Int64, panelKey: Bool, weChat: Bool) -> Self {
        guard !panelKey else { return .ignore }
        return weChat && [36, 48, 76, 125, 126].contains(code) ? .selection : .refresh
    }

    static func pointer(onPanel: Bool, onTarget: Bool, primary: Bool) -> Self {
        guard !onPanel else { return .ignore }
        return primary && onTarget ? .selection : .refresh
    }
}

/// A closing window can strand a ScreenCaptureKit callback. Resolve the
/// waiter once, so the next selection never depends on that old window.
enum CaptureReply {
    static func within<Value>(_ seconds: TimeInterval,
                              _ request: (@escaping (Value?) -> Void) -> Void) async -> Value? {
        guard seconds > 0, !Task.isCancelled else { return nil }
        return await withCheckedContinuation { continuation in
            let lock = NSLock()
            var pending: CheckedContinuation<Value?, Never>? = continuation
            let finish: (Value?) -> Void = { value in
                lock.lock()
                let reply = pending
                pending = nil
                lock.unlock()
                reply?.resume(returning: value)
            }
            DispatchQueue.global().asyncAfter(deadline: .now() + seconds) { finish(nil) }
            request(finish)
        }
    }
}

/// Follow the controls that are present. A detached conversation has no list.
/// In some layouts the count is a second observation and the menu is three dots.
enum WeChatHeaderLayout {
    typealias Observation = (x: CGFloat, right: CGFloat, top: CGFloat, bottom: CGFloat, text: String, others: [String])

    static func read(_ found: [Observation], width: CGFloat, known: CGFloat) -> (lines: [String], others: [String], listEnd: CGFloat) {
        let search = found.first { row in
            guard row.right < width * 0.6 else { return false }
            let label = row.text.filter { $0.isLetter || $0.isNumber }.lowercased()
            let forms = ["搜索", "搜尋", "search"]
            return forms.contains(label) || (["q", "o", "0"].contains(String(label.prefix(1))) && forms.contains(String(label.dropFirst())))
        }
        let edge = search?.right ?? (known < width ? known : 0)
        // Keep the top row only: the bottom of the strip can include part of a
        // message. Punctuation-only controls never become chat evidence.
        let right = found.filter { piece in
            let center = (piece.top + piece.bottom) / 2
            guard piece.x > edge, center < 0.78,
                  piece.text.contains(where: { $0.isLetter || $0.isNumber }) else { return false }
            // In the main window a toolbar or menu above the search row is
            // not a title. A detached chat has no search row to compare with.
            if let search, piece.bottom < search.top || piece.top > search.bottom { return false }
            if piece.x > width - 112, ["更多", "選單", "菜单", "More", "Menu"].contains(piece.text) { return false }
            return true
        }
        guard let first = right.min(by: { $0.top < $1.top }) else { return ([], [], edge) }
        let row = right.filter { ($0.top + $0.bottom) / 2 < first.bottom }.sorted { $0.x < $1.x }
        var title = [Observation]()
        for piece in row {
            let count = piece.text.range(of: #"^\s*[(（]\s*\d{1,5}\s*[)）]\s*$"#, options: .regularExpression) != nil
            if var prior = title.last, piece.x >= prior.right - 2, piece.x - prior.right < (count ? 28 : 12),
               prior.text.range(of: #"[(（]\s*\d+\s*[)）]\s*$"#, options: .regularExpression) == nil {
                // Vision can split the name at a script change and the count
                // into a third box. A fragment is never a second recipient.
                let join = count || piece.x - prior.right >= 5 ? " " : ""
                prior.text += join + piece.text
                prior.right = piece.right
                prior.others = []
                title[title.count - 1] = prior
            } else if !count {
                title.append(piece)
            }
        }
        // The left edge of the title, when visible, is a safer boundary
        // than the end of the short placeholder inside a wide search field.
        let listEnd = search != nil && !title.isEmpty ? max(edge, title[0].x - 4) : edge
        title.sort { $0.text.count > $1.text.count }
        return (title.map(\.text), title.flatMap(\.others), listEnd)
    }
}

/// Both Vision and its CPU path can pause during a system update. Bound the
/// wait, not just the preferred engine. A late callback may make a reader
/// available again, never publish pixels or a result from an expired frame.
actor HeaderRecognition {
    static let shared = HeaderRecognition()
    typealias Read = @Sendable (Bool) async -> HeaderCapture.Result?
    private struct Work {
        let id: UUID
        var reply: CheckedContinuation<HeaderCapture.Result?, Never>?
    }
    private var work: [Bool: Work] = [:]  // One in flight per device, even after a timeout.
    private var started = false
    private var missed = false
    private var refresh: (@Sendable () async -> Void)?
    private let grace, fallback: UInt64

    init(grace: UInt64 = 750_000_000, fallback: UInt64 = 1_150_000_000) {
        self.grace = grace
        self.fallback = fallback
    }

    var loading: Bool { work[false] != nil }
    var preparing: Bool { missed && !work.isEmpty }

    /// At most one preparation per launch, with the app's own label only.
    func prepare(_ label: @escaping Read) async {
        guard !started else { return }
        started = true
        _ = await attempt(false, label)
    }

    func read(_ recognize: @escaping Read) async -> HeaderCapture.Result? {
        guard !Task.isCancelled else { return nil }
        started = true
        let automatic = await attempt(false, recognize)
        guard !Task.isCancelled else { return nil }
        if let automatic { missed = false; return automatic }
        let local = await attempt(true, recognize)
        guard !Task.isCancelled else { return nil }
        missed = local == nil && !work.isEmpty
        return local
    }

    /// The panel asks only when its entire observation round was unreadable.
    /// Remember one request for a *fresh* capture, not a title or an image.
    func retryWhenAvailable(_ action: @escaping @Sendable () async -> Void) async {
        guard missed else { return }
        if work.isEmpty {
            missed = false
            await action()
        } else {
            refresh = action
        }
    }

    private func attempt(_ cpu: Bool, _ recognize: @escaping Read) async -> HeaderCapture.Result? {
        guard work[cpu] == nil else { return nil }
        let id = UUID()
        return await withCheckedContinuation { reply in
            work[cpu] = Work(id: id, reply: reply)
            Task.detached {
                let result = await recognize(cpu)
                await self.complete(cpu, result)
            }
            Task {
                try? await Task.sleep(nanoseconds: cpu ? fallback : grace)
                guard let current = work[cpu], current.id == id, let reply = current.reply else { return }
                work[cpu]?.reply = nil
                reply.resume(returning: nil)
            }
        }
    }

    private func complete(_ cpu: Bool, _ result: HeaderCapture.Result?) async {
        let done = work.removeValue(forKey: cpu)
        done?.reply?.resume(returning: result)
        if let action = refresh {
            missed = false
            refresh = nil
            await action()
        }
    }
}

/// One event, a bounded series of reads. An expired OCR result may describe
/// pixels from before a system model finished loading. Check a fresh frame once.
struct WeChatHeaderRound {
    static let limit: CFTimeInterval = 2.5
    private var previous: Int?, pending = false, retried = false
    private var beganUnchanged = false
    private var checkLatePaint: Bool
    init(selection: Bool = false) { checkLatePaint = selection }
    typealias Decision = (send: Bool, settled: Bool, unreadable: Bool, delay: CFTimeInterval?)

    // The pixel hash still decides whether Vision must run. After it runs,
    // compare the title itself. A cursor or toolbar animation can change the
    // strip on every frame even though the same title was read each time.
    static func titleStamp(_ read: HeaderCapture.Result?) -> Int? {
        guard let read, !read.lines.isEmpty else { return nil }
        return read.lines.hashValue
    }

    mutating func observe(band: Int?, sent: Int, waiting: Bool, elapsed: CFTimeInterval, duration: CFTimeInterval,
                          noSource: Bool = false, captionOnly: Bool = false) -> Decision {
        if duration >= Self.limit && !retried {
            retried = true
            return (false, false, false, 0)
        }
        guard let band, duration < Self.limit else {
            // Leave the ordinary redraw window and any provisional reading
            // alone. Never carry this decision into the next selection.
            // Let the title control settle after a switch. No previous
            // chat survives a missing heading, even when pictures are off.
            if captionOnly && band == nil && elapsed >= 0.5 {
                return (waiting || pending, true, true, nil)
            }
            if band == nil, noSource, previous == nil, !pending, duration >= 0.5, duration < Self.limit {
                return (waiting, true, true, nil)
            }
            previous = nil
            if elapsed < Self.limit { return (false, false, false, 0.2) }
            return (waiting || pending, true, true, nil)
        }
        let changed = band != sent
        if previous == nil { beganUnchanged = !changed }
        if changed { checkLatePaint = false }
        let settled = previous == band || elapsed >= Self.limit
        previous = band
        // A provisional title can be ignored by the brain. Its final reading
        // must follow even when the change was noticed during typing or scrolling.
        let send = changed || (settled && (waiting || pending))
        pending = !settled && (pending || send)
        // Count time already spent recognizing the previous frame towards the
        // interval. Always take a fresh second frame, even after a slow read.
        if !settled { return (send, false, false, max(0.06, 0.2 - duration)) }
        // A slow room can still have the old title at the first two confirmations.
        // Keep the normal confirmation fast. For a possible selection only, allow
        // one later check of that old title. No idle polling or repeat on typing.
        var tail = waiting && beganUnchanged && !changed && elapsed < 0.85 ? 0.85 - elapsed : nil
        if tail == nil && checkLatePaint && beganUnchanged && elapsed < 1.7 {
            checkLatePaint = false
            tail = 1.7 - elapsed
        }
        return (send, true, false, tail)
    }
}

/// Shared by the two automatic observers only. Window sharing can be off
/// while a title still renders. Count actual missing frames, never an empty
/// OCR result. No pixels, captions or conversation identifiers are retained.
struct WeChatPicturePolicy {
    private struct Key: Hashable { let pid: pid_t; let window: Int }
    private var failures: [Key: Int] = [:]

    mutating func permits(pid: pid_t, window: Int, hidden: Bool) -> Bool {
        let key = Key(pid: pid, window: window)
        if !hidden { failures[key] = nil }
        return failures[key, default: 0] < 2
    }

    mutating func record(pid: pid_t, window: Int, hidden: Bool, missing: Bool) {
        let key = Key(pid: pid, window: window)
        if hidden && missing {
            failures[key] = min(2, failures[key, default: 0] + 1)
        } else {
            failures[key] = nil
        }
    }

    mutating func retry(pid: pid_t, window: Int) {
        let key = Key(pid: pid, window: window)
        if failures[key] == 2 { failures[key] = 1 }
    }
}

// Shares a single in-memory top-strip capture between local observers.
actor HeaderCapture {
    typealias Result = (band: Int, lines: [String], others: [String], listEnd: CGFloat)
    typealias Reader = (Int, CGFloat, Int, CGFloat, pid_t) async -> Result?
    typealias FrontCheck = (pid_t) async -> Bool
    private let reader: Reader, front: FrontCheck, maxAge: CFTimeInterval
    private var window = 0, pid: pid_t = 0, observedWidth: CGFloat = 0, cached: Result?, at: CFTimeInterval = 0
    private var inFlight: Task<Result?, Never>?, inFlightAt: CFTimeInterval = 0

    init(reader: @escaping Reader, front: @escaping FrontCheck, maxAge: CFTimeInterval = 0.6) {
        self.reader = reader; self.front = front; self.maxAge = maxAge
    }

    private var revision = 0
    func discard() {
        revision &+= 1
        cached = nil
        inFlight?.cancel()
        inFlight = nil
        at = 0
        inFlightAt = 0
    }

    /// `notBefore`: a click at that moment may have changed the strip, so a read begun before it is no answer.
    func read(windowID: Int, width: CGFloat, listEnd: CGFloat, frontPID: pid_t, notBefore: CFTimeInterval = 0) async -> Result? {
        guard await front(frontPID) else { discard(); return nil }
        let sameWindow = window == windowID && pid == frontPID && observedWidth == width
        if !sameWindow { discard() }
        let startedIn = revision
        if sameWindow, let cached, at >= notBefore, CACurrentMediaTime() - at < maxAge { return cached }
        if sameWindow, let inFlight, inFlightAt >= notBefore {
            let found = await inFlight.value
            return revision == startedIn ? found : nil
        }
        // No title is not proof. Give OCR a fresh try even if the pixels did not change.
        let prior = sameWindow && cached?.lines.isEmpty == false ? cached : nil
        let reader = reader, front = front
        let resized = window == windowID && pid == frontPID && observedWidth != width
        let boundary = resized ? 0 : prior?.listEnd ?? listEnd
        let task = Task {
            let found = await reader(windowID, width, prior?.band ?? 0, boundary, frontPID)
            guard let found, !Task.isCancelled, await front(frontPID) else { return nil as Result? }
            if let prior, found.band == prior.band { return (found.band, prior.lines, prior.others, found.listEnd) }
            return found
        }
        let started = CACurrentMediaTime()
        window = windowID; pid = frontPID; observedWidth = width; inFlight = task; inFlightAt = started
        let result = await task.value
        guard revision == startedIn else { return nil }
        // Kept as of when it began: what the window showed then, not when the reading finished.
        if window == windowID, pid == frontPID, inFlightAt == started { cached = result; at = started; inFlight = nil }
        return result
    }
}

/// A passive hover can delay taking the pointer. It cannot change keyboard focus
/// on its own. A press, drag, wheel, modifier or keystroke invalidates the entire
/// operation, including a pending paste after the original composer click.
struct WeChatInput {
    let motionAge: TimeInterval
    let actionAge: TimeInterval
    let held: Bool

    func interrupted(elapsed: TimeInterval) -> Bool {
        held || !elapsed.isFinite || elapsed < 0 || !(actionAge > elapsed)
    }

    func canClick(elapsed: TimeInterval) -> Bool {
        !interrupted(elapsed: elapsed) && motionAge >= 0.18
    }

    static func acceptsPress(age: TimeInterval) -> Bool {
        age.isFinite && age >= 0 && age < 5
    }

    // Only a fixed compatibility family may leave the native process.
    static func clientSeries(_ version: String?) -> String? {
        guard let parts = version?.split(separator: ".", omittingEmptySubsequences: false),
              parts.count >= 2, let major = Int(parts[0]), let minor = Int(parts[1]), minor >= 0 else { return nil }
        switch (major, minor) {
        case (3, _): return "v3"
        case (4, 0): return "v40"
        case (4, 1): return "v41"
        case (4, 2): return "v42"
        default: return major >= 4 ? "newer" : nil
        }
    }
}

/// A read-back is evidence only in the same editor, relative to what it already held.
/// The proof is the row the brain actually checked, not a name to match approximately.
struct WeChatDraft {
    let proof: [String]
    let files: [String]
    let text: String
    var filesAttempted = false
    var textAttempted = false

    // Other modifiers do not turn a paste shortcut into a safe key.
    static func isPaste(key: String, command: Bool) -> Bool { command && key == "v" }

    static func canTypeSearch(role: String, subrole: String, text: String) -> Bool {
        guard role == "AXSearchField" || (role == "AXTextField" && subrole == "AXSearchField") else { return false }
        return !text.isEmpty && text.rangeOfCharacter(from: .controlCharacters.union(.newlines)) == nil
    }

    static func sameHeader(_ proof: [String], _ current: [String]) -> Bool {
        !proof.isEmpty && proof == current && proof.allSatisfy { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    }

    static func ownsFocus(window: Int, focused: Int?, first: @autoclosure () -> Int?) -> Bool {
        window > 0 && (focused ?? first()) == window
    }

    // Only the non-interactive, display-sized Dock surface observed on macOS.
    // A matching process alone is not evidence: the actual hit must be the original window.
    static func passThroughDock(bundle: String?, layer: Int?, displaySized: Bool, hit: Int, target: Int) -> Bool {
        bundle == "com.apple.dock" && layer == 20 && displaySized && target > 0 && hit == target
    }

    static func spot(in frame: CGRect, listEnd: CGFloat) -> CGPoint? {
        guard frame.width >= 320, frame.height >= 260 else { return nil }
        let x = frame.width - min(200, frame.width / 3)
        guard x > listEnd else { return nil }
        return CGPoint(x: frame.minX + x, y: frame.maxY - 76)
    }

    /// Some clients expose only a custom view. When a real text field is
    /// exposed, never paste into a selection, sibling, search or password box.
    static func editor(role: String, subrole: String, box: CGRect?, in window: CGRect, at spot: CGPoint,
                       selection: CFRange?) -> Bool {
        guard !["AXSecureTextField", "AXSearchField"].contains(subrole) else { return false }
        if ["AXWindow", "AXGroup", "AXUnknown", "AXScrollArea"].contains(role) { return true }
        guard ["AXTextArea", "AXTextField"].contains(role), let box, box.contains(spot),
              window.contains(box), box.height < window.height * 0.65 else { return false }
        if let selection { return selection.location >= 0 && selection.length == 0 }
        return true
    }

    var filenames: [String] { files.map { URL(fileURLWithPath: $0).lastPathComponent } }

    /// Vision splits a long line at the editor width. AX reports logical
    /// lines instead. Only a row boundary can stand for a space or newline.
    /// Keep punctuation, digits and every character inside the row intact.
    private func matchesText(_ rows: [String], whole: Bool) -> Bool {
        let wanted = text.replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !wanted.isEmpty else { return false }
        for start in rows.indices {
            if whole && start != 0 { break }
            var rest = wanted[...]
            for index in start..<rows.count {
                let row = rows[index]
                guard !row.isEmpty else { break }
                if index > start, !rest.hasPrefix(row), rest.first == "\n" || rest.first == " " {
                    rest.removeFirst()
                }
                guard rest.hasPrefix(row) else { break }
                rest.removeFirst(row.count)
                if rest.isEmpty { return !whole || index == rows.count - 1 }
            }
        }
        return false
    }

    func alreadyPresent(in lines: [String]) -> Bool {
        !Set(filenames).isDisjoint(with: lines) || matchesText(lines, whole: false)
    }

    /// Never treat a short prefix, a truncated filename or something already visible as a receipt.
    func verified(before: [String], after: [String], withFiles: [String]? = nil) -> Bool {
        guard filesAttempted || textAttempted else { return false }
        let names = filenames
        var fresh = after
        for line in before {
            if let index = fresh.firstIndex(of: line) { fresh.remove(at: index) }
        }
        if filesAttempted {
            guard !names.isEmpty, Set(names).count == names.count else { return false }
            for name in names {
                guard !before.contains(name), fresh.filter({ $0 == name }).count == 1 else { return false }
                fresh.removeAll { $0 == name }
            }
        }
        if textAttempted {
            // Sizes or icons that appeared with the files are not part of the caption.
            // Still require every attachment to be present after the caption lands.
            if filesAttempted, let withFiles {
                fresh = after
                for line in withFiles {
                    if let index = fresh.firstIndex(of: line) { fresh.remove(at: index) }
                }
            }
            // A wrap is harmless, losing punctuation, a number, or the end of the message is not.
            return !matchesText(before, whole: false) && matchesText(fresh, whole: true)
        }
        return true
    }

    func result(verified: Bool = false, targetChanged: Bool = false) -> [String: Any] {
        let attempted = filesAttempted || textAttempted
        guard attempted else {
            return ["ok": false, "attempted": false, "targetChanged": targetChanged,
                    "error": targetChanged ? "微信窗口或对话已变化，未粘贴。" : "未能安全粘贴，已停下。"]
        }
        let complete = verified && (files.isEmpty || filesAttempted) && (text.isEmpty || textAttempted)
        var reply: [String: Any] = ["ok": complete, "attempted": true, "filesAttempted": filesAttempted, "textAttempted": textAttempted]
        if complete {
            reply["message"] = "已核对填入的内容，没有发送。"
        } else {
            reply["unverified"] = true
            reply["targetChanged"] = targetChanged
            reply["error"] = filesAttempted && !textAttempted && !text.isEmpty
                ? "已尝试放入 \(files.count) 个文件，未核实齐全，配文还没放。请核对微信，未发送。"
                : "已尝试粘贴，未能核实全部内容。请核对输入框，未发送。"
        }
        return reply
    }
}

/// A chat's name the way the brain compares them (`guards.same_chat`, without its near-letter allowance): the same letters and digits, or a short name the
/// title goes on from after a break (小林 is 小林-市场 助理), never a name merely inside another (小林妈妈), nor one of the names a group nobody named is titled with.
func sameChatName(_ word: String, _ chat: String) -> Bool {
    func letters(_ text: String) -> String {
        let plain = text.precomposedStringWithCompatibilityMapping.replacingOccurrences(of: #"\s*[(（]\s*\d+\s*[)）].*$"#, with: "", options: .regularExpression)
        return String(plain.filter { $0.isLetter || $0.isNumber }).lowercased()
    }
    let key = letters(word)
    guard !key.isEmpty, !chat.isEmpty else { return false }
    if letters(chat) == key { return true }
    let start = word.precomposedStringWithCompatibilityMapping.trimmingCharacters(in: .whitespaces).lowercased()
    let whole = chat.precomposedStringWithCompatibilityMapping.trimmingCharacters(in: .whitespaces).lowercased()
    guard !start.isEmpty, whole.hasPrefix(start), whole.count > start.count, !whole.contains("、") else { return false }
    let next = whole[whole.index(whole.startIndex, offsetBy: start.count)]
    return !(next.isLetter || next.isNumber)
}

/// The second of three: a group chat that concerns a thing without being the person's own chat. Small enough (the head
/// count WeChat puts after the title), and titled with the person or with the thing's project. Their own chat is the
/// first (a bubble); a big group is the third (nothing). No count to read: only a project's name in the title counts.
let smallGroup = 20
func groupConcerns(_ place: [String: String], chat: String) -> Bool {
    guard !chat.isEmpty else { return false }
    func lines(_ text: String?) -> [String] { (text ?? "").split(separator: "\n").map { String($0).lowercased() }.filter { $0.count >= 2 } }
    let people = lines([place["chat"] ?? "", place["names"] ?? ""].joined(separator: "\n"))
    if people.contains(where: { sameChatName($0, chat) }) { return false }
    let plain = chat.precomposedStringWithCompatibilityMapping.lowercased()
    let tail = plain.range(of: #"[(（]\s*\d+\s*[)）]\s*$"#, options: .regularExpression)
    let count = tail.flatMap { Int(plain[$0].filter(\.isNumber)) }
    let title = tail.map { String(plain[..<$0.lowerBound]) } ?? plain
    if let count, count > smallGroup { return false }
    if lines(place["project"]).contains(where: { title.contains($0) }) { return true }
    return count != nil && people.contains { title.contains($0) }
}

