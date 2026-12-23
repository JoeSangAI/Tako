// Run with Sources/native/HeaderCapture.swift and SendGuard.swift. No windows, keys, clipboard, network or chat store.
import Foundation
import CoreGraphics

@main
struct TestWeChatDraft {
    static func main() {
        // Repeated hover samples from a Mac with a custom WeChat editor.
        let hover = WeChatInput(motionAge: 0.724, actionAge: 2.224, held: false)
        precondition(hover.canClick(elapsed: 0.702))
        let crossing = WeChatInput(motionAge: 0.04, actionAge: 2.224, held: false)
        precondition(!crossing.canClick(elapsed: 0.702))
        precondition(!crossing.interrupted(elapsed: 0.702))
        for age in [0, 0.16, 0.702] {
            let change = WeChatInput(motionAge: 1, actionAge: age, held: false)
            precondition(change.interrupted(elapsed: 0.702) && !change.canClick(elapsed: 0.702))
        }
        precondition(WeChatInput(motionAge: 1, actionAge: 8, held: true).interrupted(elapsed: 0.702))
        precondition(!WeChatInput.acceptsPress(age: 8.473))
        precondition(!WeChatInput.acceptsPress(age: -.infinity))
        precondition(WeChatInput.acceptsPress(age: 0.702))
        precondition(WeChatInput.clientSeries("4.2.1") == "v42")
        precondition(WeChatInput.clientSeries("4.0.6") == "v40")
        precondition(WeChatInput.clientSeries(nil) == nil)
        precondition(WeChatInput.clientSeries("微信") == nil)
        for flags: CGEventFlags in [.maskCommand, [.maskCommand, .maskShift], [.maskControl, .maskCommand, .maskAlternate]] {
            precondition(WeChatDraft.isPaste(key: "v", command: flags.contains(.maskCommand)))
        }
        precondition(!WeChatDraft.isPaste(key: "v", command: false))
        precondition(!WeChatDraft.isPaste(key: "c", command: true))
        precondition(WeChatDraft.canTypeSearch(role: "AXTextField", subrole: "AXSearchField", text: "小林"))
        precondition(WeChatDraft.canTypeSearch(role: "AXSearchField", subrole: "", text: "小林"))
        precondition(!WeChatDraft.canTypeSearch(role: "AXTextArea", subrole: "", text: "小林"))
        precondition(!WeChatDraft.canTypeSearch(role: "AXTextField", subrole: "", text: "小林"))
        precondition(!WeChatDraft.canTypeSearch(role: "AXTextField", subrole: "AXSecureTextField", text: "小林"))
        precondition(!WeChatDraft.canTypeSearch(role: "AXSearchField", subrole: "", text: "小林\n"))
        precondition(SendGuard.messagingEnter("微信", "com.tencent.xinWeChat"))
        precondition(SendGuard.button("发送") != nil && SendGuard.button("Send") != nil)
        precondition(SendGuard.weChatSendCorner(true, x: 395, y: 580, width: 400, height: 600))
        let title = ["产品讨论组 (12)"]
        precondition(WeChatDraft.sameHeader(title, title))
        for other in [[], [""], ["产品讨论组 (13)"], ["产品讨论组"], ["产品讨论组 (12)", "小林"], ["产品讨论…"]] {
            precondition(!WeChatDraft.sameHeader(title, other))
        }
        precondition(!WeChatDraft.sameHeader([], []))
        precondition(!WeChatDraft.sameHeader([" "], [" "]))
        let frame = CGRect(x: -800, y: 80, width: 800, height: 530)
        for bundle in ["com.apple.dock", "other", nil] as [String?] {
            for layer in [20, 0, 19] {
                for hit in [0, 7, 8] {
                    for full in [true, false] {
                        let allowed = WeChatDraft.passThroughDock(bundle: bundle, layer: layer, displaySized: full, hit: hit, target: 7)
                        precondition(allowed == (bundle == "com.apple.dock" && layer == 20 && full && hit == 7))
                    }
                }
            }
        }
        let spot = WeChatDraft.spot(in: frame, listEnd: 270)!
        precondition(frame.contains(spot) && spot.x > frame.minX + 270 && spot.y < frame.maxY - 48)
        precondition(WeChatDraft.spot(in: frame, listEnd: frame.width) == nil)
        precondition(WeChatDraft.spot(in: .zero, listEnd: 0) == nil)

        // Existing project assets, one batch of seven. These tests never open them.
        let names = ["characters.png", "fill.gif", "icon.png", "point.gif", "promo-cover.jpg", "promo-wait.gif", "update.png"]
        let files = names.map { URL(fileURLWithPath: "docs/assets/" + $0).path }
        precondition(files.allSatisfy { FileManager.default.fileExists(atPath: $0) })
        let text = "周三下午两点开产品评审，每人准备一页纸。"
        let old = ["发送"]
        var draft = WeChatDraft(proof: title, files: files, text: text)
        precondition(!draft.alreadyPresent(in: old))
        precondition(draft.alreadyPresent(in: [text]))
        precondition(draft.alreadyPresent(in: [names[0]]))
        precondition(draft.result(targetChanged: true)["targetChanged"] as? Bool == true)
        precondition(draft.result()["attempted"] as? Bool == false)
        precondition(!draft.verified(before: old, after: names))
        draft.filesAttempted = true
        precondition(!draft.verified(before: old, after: old + Array(names.dropLast())))
        precondition(!draft.verified(before: old, after: Array(names.dropLast()) + ["upda…png"]))
        precondition(!draft.verified(before: old + [names[0]], after: names))
        precondition(!draft.verified(before: old, after: names + [names[0]]))
        precondition(draft.verified(before: old, after: old + names.reversed()))
        let pending = draft.result(verified: true)
        precondition(pending["ok"] as? Bool == false && pending["unverified"] as? Bool == true)
        precondition(pending["filesAttempted"] as? Bool == true && pending["textAttempted"] as? Bool == false)
        precondition(pending["needsFront"] == nil)
        draft.textAttempted = true
        let withSizes = old + names + ["PNG", "GIF"]
        precondition(draft.verified(before: old, after: withSizes + [text], withFiles: withSizes))
        precondition(!draft.verified(before: old, after: [text], withFiles: withSizes))
        precondition(!draft.verified(before: old, after: names + [String(text.prefix(6))]))
        precondition(!draft.verified(before: old, after: names + [String(text.dropLast())]))
        precondition(!draft.verified(before: old, after: [text]))
        precondition(draft.verified(before: old, after: names + [String(text.prefix(6)), String(text.dropFirst(6))]))
        let done = draft.result(verified: draft.verified(before: old, after: names + [text]))
        precondition(done["ok"] as? Bool == true && done["attempted"] as? Bool == true)
        let changed = draft.result(targetChanged: true)
        precondition(changed["unverified"] as? Bool == true && changed["needsFront"] == nil)
        let textOnly = WeChatDraft(proof: title, files: [], text: text, textAttempted: true)
        precondition(textOnly.verified(before: old, after: [text]))
        precondition(!textOnly.verified(before: [text], after: [text]))
        let filesOnly = WeChatDraft(proof: title, files: files, text: "", filesAttempted: true)
        precondition(filesOnly.result(verified: filesOnly.verified(before: [], after: names))["ok"] as? Bool == true)
        print("WeChat handoff checks passed")
    }
}
