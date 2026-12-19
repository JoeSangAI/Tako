// The one exception to working behind the owner's back: the app the owner named in
// their own words this turn may come to the front for a step that cannot be done behind them, once their hands have rested
// five seconds, and the app that was in front gets it back when the turn ends or as soon as they move. Nothing else here
// brings an app forward.
import AppKit
import ApplicationServices
/// The one app the owner named this turn, brought to the front for a step that cannot be done behind their back. `from` gets the front back when the turn is done, fails, or the owner's hands move.
struct FrontLoan {
    let from: NSRunningApplication?, to: pid_t, bundle: String, at: CFTimeInterval
}

extension Controller {
    /// How long the owner's keyboard and mouse have been still (hardware only: what Tako posts does not count).
    static func ownerStillFor() -> Double {
        CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: CGEventType(rawValue: ~0)!)
    }

    /// Only this window's own app, only the app named (the brain passes its bundle), and only once the owner's hands have rested
    /// `still` seconds: then that app comes to the front. Never anything else.
    @MainActor
    func borrowFront(_ win: Win, bundle: String, still: Double, within: Double = 30) async -> [String: Any] {
        let still = max(5, still)
        guard !bundle.isEmpty, win.bundle == bundle, win.pid != ProcessInfo.processInfo.processIdentifier,
              NSRunningApplication(processIdentifier: win.pid)?.bundleIdentifier == bundle,
              !blockedOwners.contains(win.app), !askFirstBundles.contains(win.bundle) else {
            return ["ok": false, "error": "不是点名的那个应用的窗口，没有切"]
        }
        if isFront(win) && !coveredByItsOwn(win) { return ["ok": true, "already": true] }
        let began = CACurrentMediaTime()
        while Controller.ownerStillFor() < still {
            if CACurrentMediaTime() - began > within { return ["ok": false, "error": "用户的手一直在动，没有切到 \(win.app)"] }
            try? await Task.sleep(nanoseconds: 250_000_000)
        }
        let before = NSWorkspace.shared.frontmostApplication
        let from = before?.processIdentifier == win.pid ? frontLoan?.from : before
        frontLoan = FrontLoan(from: from, to: win.pid, bundle: bundle, at: CACurrentMediaTime())
        NSRunningApplication(processIdentifier: win.pid)?.activate()
        if let window = axWindow(pid: win.pid, frame: win.frame, id: win.id) { AXUIElementPerformAction(window, kAXRaiseAction as CFString) }
        try? await Task.sleep(nanoseconds: 400_000_000)
        log("front lent: \(bundle) (from \(from?.bundleIdentifier ?? "-"))")
        watchFrontLoan(since: CACurrentMediaTime())
        return ["ok": true, "front": isFront(win)]
    }

    /// The owner's hands move while the app is lent: it goes back at once. Two minutes at most, should the turn never say it is done.
    private func watchFrontLoan(since: CFTimeInterval) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            guard let self, let loan = self.frontLoan, loan.at <= since else { return }
            let moved = Controller.ownerStillFor() < CACurrentMediaTime() - since
            if moved || CACurrentMediaTime() - since > 120 { _ = self.giveFrontBack(why: moved ? "owner_moved" : "timeout"); return }
            self.watchFrontLoan(since: since)
        }
    }

    /// Back to the app that was in front, if the lent one still is: an owner who went somewhere else themselves keeps it.
    func giveFrontBack(why: String) -> [String: Any] {
        guard let loan = frontLoan else { return ["ok": true, "lent": false] }
        frontLoan = nil
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == loan.to,
              let from = loan.from, !from.isTerminated else { return ["ok": true, "lent": true, "restored": false] }
        from.activate()
        log("front given back (\(why)): \(from.bundleIdentifier ?? "-")")
        return ["ok": true, "lent": true, "restored": true]
    }
}
