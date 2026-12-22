import Foundation
import CryptoKit

// A transcript is only considered inside the signed client's task view.
// User text that happens to name a button can never act as a control.
struct DesktopTurn {
    enum Part: Equatable {
        case text(String), ownerEnd, finished, copyReply
    }

    // The settings menu includes a visible account label. Match a delimiter,
    // not a minimum character count (short Chinese names are valid).
    static func accountMenu(_ title: String) -> Bool {
        guard let suffix = ["Settings", "设置"].first(where: { title.hasSuffix($0) }) else { return false }
        let label = String(title.dropLast(suffix.count))
        let value = label.trimmingCharacters(in: .whitespacesAndNewlines)
        return label.last?.isWhitespace == true && !value.isEmpty
            && !["System", "General", "Model", "App", "系统", "通用", "模型", "应用"].contains(value)
    }

    static func fingerprint(_ values: [String]) -> String {
        var hash = SHA256()
        for value in values {
            hash.update(data: Data("\(value.utf8.count):".utf8))
            hash.update(data: Data(value.utf8))
        }
        return hash.finalize().map { String(format: "%02x", $0) }.joined()
    }

    static func normalized(_ text: String) -> String {
        text.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
    }

    private static func body(_ parts: ArraySlice<Part>) -> String {
        normalized(parts.compactMap { if case let .text(value) = $0 { return value }; return nil }.joined(separator: "\n"))
    }

    let parts: [Part]
    var count: Int { parts.filter { $0 == .ownerEnd }.count }
    var hasHistory: Bool { parts.contains { $0 == .ownerEnd || $0 == .finished || $0 == .copyReply } }

    struct Pair {
        var prompt: String
        var when: String
        var answer: String
        var key: String { DesktopTurn.fingerprint([prompt, when, answer]) }

        // Nothing before a prompt or after the last answer is evidence of this turn.
        func matches(_ digest: String, since start: Date) -> Bool {
            guard DesktopTurn.fingerprint([prompt]) == digest else { return false }
            let formatter = DateFormatter()
            formatter.locale = Locale(identifier: "en_US_POSIX")
            formatter.timeZone = .current
            formatter.dateFormat = "yyyy-MM-dd HH:mm:ss"
            guard let date = formatter.date(from: when) else { return false }
            return date.timeIntervalSince(start) > -8 && date.timeIntervalSinceNow < 8
        }
    }

    // Accept exactly one user block and its final answer between successive copy controls.
    // The native parser emits the user's bubble together with its timestamp as one group.
    var last: Pair? {
        guard let end = parts.lastIndex(of: .ownerEnd), end >= 2,
              case .text(let date) = parts[end-1],
              date.range(of: #"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"#, options: .regularExpression) != nil,
              case .text(let prompt) = parts[end-2],
              let done = parts[(end + 1)...].firstIndex(of: .finished),
              let copied = parts[(done + 1)...].firstIndex(of: .copyReply),
              !parts[(copied+1)...].contains(.finished), !parts[(copied+1)...].contains(.copyReply),
              !parts[(done+1)..<copied].contains(.finished) else { return nil }
        return Pair(prompt: Self.normalized(prompt), when: date, answer: Self.body(parts[(done + 1)..<copied]))
    }

    var previous: String? {
        guard let end = parts.lastIndex(of: .ownerEnd) else { return nil }
        return DesktopTurn(parts: Array(parts[..<end])).last?.key
    }
}

// One lease per model request. A completed read is deliberately repeated by the server.
struct DesktopReceipt {
    let turn: String, account: String, window: String, prior: String
    private let questionDigest: String
    let before: Int
    let submitted: Date

    init(turn: String, account: String, window: String, prior: String, question: String, before: Int, submitted: Date) {
        self.turn = turn
        self.account = account
        self.window = window
        self.prior = prior
        self.questionDigest = DesktopTurn.fingerprint([DesktopTurn.normalized(question)])
        self.before = before
        self.submitted = submitted
    }

    func read(_ page: DesktopTurn, busy: Bool, now: Date = Date()) -> [String: Any] {
        var result: [String: Any] = ["turn": turn, "status": "running"]
        guard !busy else { return result }
        guard page.count == before + 1, let last = page.last, last.matches(questionDigest, since: submitted),
              (prior.isEmpty ? before == 0 : page.previous == prior) else {
            if now.timeIntervalSince(submitted) > 12 || page.count > before + 1 {
                result["status"] = "uncertain"
            }
            return result
        }
        guard !last.answer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            result["status"] = "no_text"
            return result
        }
        return ["turn": turn, "status": "completed", "text": last.answer, "session": last.key]
    }
}
