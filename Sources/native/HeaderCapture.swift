import Foundation
import QuartzCore

/// Follow the controls that are present. A detached conversation has no list.
/// In some layouts the count is a second observation and the menu is three dots.
enum WeChatHeaderLayout {
    typealias Observation = (x: CGFloat, right: CGFloat, top: CGFloat, bottom: CGFloat, text: String, others: [String])

    static func read(_ found: [Observation], width: CGFloat, known: CGFloat) -> (lines: [String], others: [String], listEnd: CGFloat) {
        let search = found.first { row in
            guard row.right < width * 0.6 else { return false }
            let label = row.text.filter { $0.isLetter || $0.isNumber }.lowercased()
            return ["搜索", "搜尋", "search", "q搜索", "q搜尋", "qsearch"].contains(label)
        }
        let edge = search?.right ?? (known < width ? known : 0)
        // Keep the top row only: the bottom of the strip can include part of a
        // message. Punctuation-only controls never become chat evidence.
        let right = found.filter {
            $0.x > edge && ($0.top + $0.bottom) / 2 < 0.78 &&
            $0.text.contains { $0.isLetter || $0.isNumber }
        }
        guard let first = right.min(by: { $0.top < $1.top }) else { return ([], [], edge) }
        let row = right.filter { ($0.top + $0.bottom) / 2 < first.bottom }.sorted { $0.x < $1.x }
        var title = [Observation]()
        for piece in row {
            if piece.text.range(of: #"^\s*[(（]\s*\d{1,5}\s*[)）]\s*$"#, options: .regularExpression) != nil {
                if let prior = title.last, piece.x >= prior.right - 2, piece.x - prior.right < 28 {
                    title[title.count - 1].text += " " + piece.text
                }
                continue
            }
            title.append(piece)
        }
        // The left edge of the title, when visible, is a safer boundary
        // than the end of the short placeholder inside a wide search field.
        let listEnd = search != nil && !title.isEmpty ? max(edge, title[0].x - 4) : edge
        title.sort { $0.text.count > $1.text.count }
        return (title.map(\.text), title.flatMap(\.others), listEnd)
    }
}

/// One event, a bounded series of reads. An expired OCR result may describe
/// pixels from before a system model finished loading. Check a fresh frame once.
struct WeChatHeaderRound {
    static let limit: CFTimeInterval = 2.5
    private var previous: Int?, pending = false, retried = false
    typealias Decision = (send: Bool, settled: Bool, unreadable: Bool, delay: CFTimeInterval?)

    mutating func observe(band: Int?, sent: Int, waiting: Bool, elapsed: CFTimeInterval, duration: CFTimeInterval) -> Decision {
        if duration >= Self.limit && !retried {
            retried = true
            return (false, false, false, 0)
        }
        guard let band, duration < Self.limit else {
            previous = nil
            if elapsed < Self.limit { return (false, false, false, 0.2) }
            return (waiting || pending, true, true, nil)
        }
        let changed = band != sent
        let settled = previous == band || elapsed >= Self.limit
        previous = band
        // A provisional title can be ignored by the brain. Its final reading
        // must follow even when the change was noticed during typing or scrolling.
        let send = changed || (settled && (waiting || pending))
        pending = !settled && (pending || send)
        if !settled { return (send, false, false, 0.2) }
        let tail = waiting && !changed && elapsed < 0.85 ? 0.85 - elapsed : nil
        return (send, true, false, tail)
    }
}

// Shares a single in-memory top-strip capture between local observers.
actor HeaderCapture {
    typealias Result = (band: Int, lines: [String], others: [String], listEnd: CGFloat)
    typealias Reader = (Int, CGFloat, Int, CGFloat, pid_t) async -> Result?
    typealias FrontCheck = (pid_t) async -> Bool
    private let reader: Reader, front: FrontCheck, maxAge: CFTimeInterval
    private var window = 0, pid: pid_t = 0, cached: Result?, at: CFTimeInterval = 0
    private var inFlight: Task<Result?, Never>?, inFlightAt: CFTimeInterval = 0

    init(reader: @escaping Reader, front: @escaping FrontCheck, maxAge: CFTimeInterval = 0.6) {
        self.reader = reader; self.front = front; self.maxAge = maxAge
    }

    /// `notBefore`: a click at that moment may have changed the strip, so a read begun before it is no answer.
    func read(windowID: Int, width: CGFloat, listEnd: CGFloat, frontPID: pid_t, notBefore: CFTimeInterval = 0) async -> Result? {
        guard await front(frontPID) else { return nil }
        if window == windowID, pid == frontPID, let cached, at >= notBefore, CACurrentMediaTime() - at < maxAge { return cached }
        if window == windowID, pid == frontPID, let inFlight, inFlightAt >= notBefore { return await inFlight.value }
        // No title is not proof. Give OCR a fresh try even if the pixels did not change.
        let prior = window == windowID && pid == frontPID && cached?.lines.isEmpty == false ? cached : nil
        let reader = reader
        let task = Task {
            let found = await reader(windowID, width, prior?.band ?? 0, prior?.listEnd ?? listEnd, frontPID)
            guard let found else { return nil as Result? }
            if let prior, found.band == prior.band { return (found.band, prior.lines, prior.others, found.listEnd) }
            return found
        }
        let started = CACurrentMediaTime()
        if window != windowID || pid != frontPID { cached = nil; at = 0 }
        window = windowID; pid = frontPID; inFlight = task; inFlightAt = started
        let result = await task.value
        // Kept as of when it began: what the window showed then, not when the reading finished.
        if window == windowID, pid == frontPID, inFlightAt == started { cached = result; at = started; inFlight = nil }
        return result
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

    var filenames: [String] { files.map { URL(fileURLWithPath: $0).lastPathComponent } }

    func alreadyPresent(in lines: [String]) -> Bool {
        if !Set(filenames).isDisjoint(with: lines) { return true }
        let wanted = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return !wanted.isEmpty && (lines.contains(wanted) || lines.joined(separator: "\n") == wanted)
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
            let wanted = text.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !wanted.isEmpty, !before.contains(wanted) else { return false }
            return ["", "\n", " "].contains { fresh.joined(separator: $0) == wanted }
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

