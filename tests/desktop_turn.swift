// Offline contract for the observed desktop task view. Never starts a model.
import Foundation

@main
struct CheckTask {
    static func main() throws {
        precondition(DesktopTurn.accountMenu("Tako Settings"))
        precondition(DesktopTurn.accountMenu("小林 设置"))
        for control in ["Settings", "设置", "系统 设置", "General Settings", "更多设置", "Model Settings"] {
            precondition(!DesktopTurn.accountMenu(control))
        }
        let root = URL(fileURLWithPath: CommandLine.arguments[1])
        let intro = try String(contentsOf: root.appendingPathComponent("README.md"), encoding: .utf8)
        let prompt = String(intro.split(separator: "\n").first { $0.hasPrefix("## ") }!)
        let reply = "你在哪个窗口干活，AI 就跟到哪个窗口搭把手。"
        let clock = DateFormatter()
        clock.locale = Locale(identifier: "en_US_POSIX")
        clock.timeZone = .current
        clock.dateFormat = "yyyy-MM-dd HH:mm:ss"
        let now = Date()
        typealias Part = DesktopTurn.Part
        func block(_ text: String, _ when: Date, _ answer: [String]) -> [Part] {
            [.text(text), .text(clock.string(from: when)), .ownerEnd, .finished] + answer.map(Part.text) + [.copyReply]
        }
        let first = block(prompt, now, [reply])
        let page = DesktopTurn(parts: first)
        let account = UUID().uuidString
        let receipt = DesktopReceipt(turn: UUID().uuidString, account: account, window: UUID().uuidString, prior: "",
                                     question: prompt, before: 0, submitted: now)
        func status(_ parts: [Part], busy: Bool = false) -> String {
            receipt.read(DesktopTurn(parts: parts), busy: busy, now: now.addingTimeInterval(25))["status"] as! String
        }
        precondition(receipt.read(page, busy: false)["text"] as? String == reply)
        precondition(status(first, busy: true) == "running")
        precondition(status(Array(first.dropLast())) == "uncertain")
        precondition(status(block(reply, now, [prompt])) == "uncertain")
        precondition(status(block(prompt, now.addingTimeInterval(-60), [reply])) == "uncertain")
        precondition(status(first + first) == "uncertain")
        precondition(status(first + [.finished, .copyReply]) == "uncertain")
        precondition(status(first.map { $0 == .finished ? .text("处理已结束") : $0 }) == "uncertain")
        precondition(status(block(prompt, now, [])) == "no_text")
        let follow = DesktopReceipt(turn: UUID().uuidString, account: account, window: receipt.window, prior: page.last!.key,
                                    question: reply, before: 1, submitted: now)
        let next = block(reply, now, [reply, prompt])
        let full = follow.read(DesktopTurn(parts: first + next), busy: false)
        precondition(full["text"] as? String == reply + "\n" + prompt)
        let displaced = DesktopTurn(parts: next + next)
        precondition(follow.read(displaced, busy: false, now: now.addingTimeInterval(20))["text"] == nil)
        precondition(!String(reflecting: receipt).contains(prompt))
        print("desktop transcript verified")
    }
}
