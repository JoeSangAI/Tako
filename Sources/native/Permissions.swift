// The two switches Tako needs in System Settings. The owner is asked as rarely as the system allows:
// each switch once, and nothing Tako can put right itself. Accessibility is checked the moment the list changes and every
// second until it is on; the system's own prompt comes once, when the one next step (`Ladder.next`) gets to it, never over the
// model card of a new install; after that only the panel's card asks.
// The list changing while the system still says no means its record for Tako has gone stale: Tako clears its own record by itself, so the next switch-on takes. Screen Recording only counts in a process
// started after it was switched on: a fresh copy of Tako is asked, and once it says yes, Tako restarts itself when idle.
//
// The system ties each switch to the app's designated requirement, not its name. A Tako signed with the same certificate keeps
// its switches across versions; one built ad hoc is a new app to the system every time it is built, and the switch still
// showing on belongs to the old build (GitHub issue 2). So the requirement each switch was last on under is kept:
// off now under another one, or off in an ad-hoc build, means the record is stale, and Tako clears it once for this build.
import ApplicationServices
import AppKit
import Security
import QuartzCore

let askedAccessibilityKey = "askedAccessibility"

/// Who the system takes this Tako to be: the requirement its switches are tied to, and whether it was signed ad hoc.
func signingIdentity() -> (requirement: String, adhoc: Bool) {
    var code: SecCode?, staticCode: SecStaticCode?
    guard SecCodeCopySelf([], &code) == errSecSuccess, let code, SecCodeCopyStaticCode(code, [], &staticCode) == errSecSuccess, let staticCode else { return ("", true) }
    var requirement: SecRequirement?, text: CFString?, info: CFDictionary?
    if SecCodeCopyDesignatedRequirement(staticCode, [], &requirement) == errSecSuccess, let requirement { SecRequirementCopyString(requirement, [], &text) }
    SecCodeCopySigningInformation(staticCode, SecCSFlags(rawValue: kSecCSSigningInformation), &info)
    let flags = ((info as? [String: Any])?[kSecCodeInfoFlags as String] as? NSNumber)?.uint32Value ?? 0
    return ((text as String?) ?? "", flags & 0x2 != 0)  // 0x2: kSecCodeSignatureAdhoc
}

extension Controller {
    /// At launch: only looking. The system's prompt waits for its turn (`askSwitch`).
    func checkTrustAtLaunch() {
        (signedAs, adhocSigned) = signingIdentity()
        trusted = AXIsProcessTrusted()
        log("accessibility trusted=\(trusted) signing=\(adhocSigned ? "adhoc" : "certificate")\(trusted ? "" : " record=\(staleRecord("accessibility") ? "stale" : "current")")")
        if trusted {
            remember("accessibility")
        } else if staleRecord("accessibility"), repairOnce("accessibility") {
            repairedOnce = true    // the list changes when the record goes: that notice must not clear it a second time
            repairAccessibility()  // the switch on screen belongs to another build: clear it, so one switch-on takes
        }
        // The system tells everyone when the list of trusted apps changes; the timer covers a notice that never came.
        DistributedNotificationCenter.default().addObserver(forName: NSNotification.Name("com.apple.accessibility.api"), object: nil, queue: .main) { [weak self] _ in
            // The new answer takes a moment to reach this process. Still no after that: the switch the owner moved didn't take.
            for delay in [0.2, 1.0] { DispatchQueue.main.asyncAfter(deadline: .now() + delay) { self?.recheckTrust() } }
            DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
                guard let self, !self.trusted, !self.repairedOnce else { return }
                self.repairedOnce = true
                self.repairAccessibility()
            }
        }
        lookAtSwitchesSoon()
    }

    /// The switches looked at again: every second while Accessibility is off, every two while Screen Recording is (the screen is
    /// asked for as soon as Accessibility is settled, one question at a time), and once both are on, every half minute to
    /// notice one being switched off.
    func lookAtSwitchesSoon() {
        trustTimer?.invalidate()
        let every: TimeInterval = !trusted ? 1 : !canCapture ? 2 : 30
        trustTimer = Timer.scheduledTimer(withTimeInterval: every, repeats: false) { [weak self] _ in
            guard let self else { return }
            self.recheckTrust()
            self.checkCaptureLoss()
            if !self.canCapture { self.checkCapture() }
            if self.trusted, !self.canCapture, self.captureAsked { self.restartOnceScreenIsOn() }
            self.lookAtSwitchesSoon()
        }
        trustTimer?.tolerance = every * 0.1
    }

    /// The one next step is a switch (`Teaching.nextStep`): the system's own prompt, once ever for each. Screen Recording is asked
    /// by the switches' own timer (`checkCapture`) once it is its turn; the panel's card says the rest.
    func askSwitch(_ which: String) {
        if which == "accessibility", !trusted, !UserDefaults.standard.bool(forKey: askedAccessibilityKey) {
            UserDefaults.standard.set(true, forKey: askedAccessibilityKey)
            trusted = AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt": true] as CFDictionary)
        }
        if which == "screen", !screenTurn {
            screenTurn = true
            checkCapture()
        }
    }

    func recheckTrust() {
        let now = AXIsProcessTrusted()
        guard now != trusted else {
            if now {
                if let pointTap, !CFMachPortIsValid(pointTap) { self.pointTap = nil }
                if pointTap == nil { installPointing() }
            }
            return
        }
        if !now { repairedOnce = true }  // A live revocation is a preference, not a stale signature.
        trusted = now
        log("accessibility trusted=\(now)")
        web?.evaluateJavaScript("setCanMove(\(now))")
        if now {
            remember("accessibility")
            makeRoom(animated: true)
            installPointing()
            teaching.nextStep(lines: false)   // the next step may be the screen now
            if canCapture && isWeChat { noteHeaderActivity(switching: true) }
        } else if let pointTap {
            CFMachPortInvalidate(pointTap)
            self.pointTap = nil
            gesture = nil
        }
    }

    /// Notice a revoked grant too. Do not request it again or change the system switch.
    func checkCaptureLoss() {
        guard canCapture, !CGPreflightScreenCaptureAccess() else { return }
        canCapture = false
        screenTurn = false
        captureAsked = false
        screenWhy = "off"
        log("screen capture trusted=false")
        web?.evaluateJavaScript("setCanRead(false)")
        tellPermissions()
        if isWeChat, stuckOn, !desktopPanel, let id = target?.id {
            chatSkin = nil
            sampleSkin()
            headerClickAt = CACurrentMediaTime()
            headerLooking = false
            headerDue = 0
            headerDeferred = false
            sentBand = 0
            openChat = ""
            tellChat(["titles": [String](), "settled": true, "windowID": String(id)])
        }
        headerPictures = WeChatPicturePolicy()
        Task { await headerCapture.discard() }
    }

    /// Every couple of seconds until Screen Recording is on. The first no says which of three it is: the record belongs to another
    /// build (`identity`), or it is simply off (`off`); a fresh process saying yes later makes it `restart`.
    func checkCapture() {
        let wasGranted = canCapture
        canCapture = CGPreflightScreenCaptureAccess()
        if canCapture {
            log("screen capture trusted=true")
            remember("screen")
            screenWhy = ""
            web.evaluateJavaScript("setCanRead(true)")
            tellPermissions()
            if !wasGranted { prepareWeChatReader() }
            if !wasGranted && isWeChat && stuckOn { noteHeaderActivity(switching: true) }
            return
        }
        guard trusted, screenTurn, !captureAsked else { return }
        captureAsked = true
        let stale = staleRecord("screen")
        screenWhy = stale ? "identity" : "off"
        log("screen capture trusted=false signing=\(adhocSigned ? "adhoc" : "certificate") record=\(stale ? "stale" : "current")")
        if stale, repairOnce("screen") {
            repairScreen()
        } else if !UserDefaults.standard.bool(forKey: "askedScreenCapture") {
            // The system's prompt once ever; after that the panel's card asks, with a restart in it.
            UserDefaults.standard.set(true, forKey: "askedScreenCapture")
            _ = CGRequestScreenCaptureAccess()
        }
        tellPermissions()
    }

    /// The panel's card says which it is, and so does panel.log: that is where to look when the switch is on and the card stays.
    func tellPermissions() {
        func js(_ value: Bool?) -> String { value.map { "\($0)" } ?? "null" }
        web?.evaluateJavaScript("setPermissionState({screen: '\(screenWhy)', adhoc: \(adhocSigned), screenRepaired: \(js(screenRepaired)), accessRepaired: \(js(accessRepaired))})")
    }

    // MARK: whose switch it is

    /// The switch was on under this very requirement: a later build signed the same way keeps it.
    func remember(_ which: String) {
        guard !signedAs.isEmpty else { return }
        UserDefaults.standard.set(signedAs, forKey: "grantedUnder.\(which)")
    }

    /// Off, and the record the system holds is for some other build: on under another requirement before, or this build is ad hoc,
    /// which the system knows by its exact bytes, so nothing it was given before can be for this one.
    func staleRecord(_ which: String) -> Bool {
        let was = UserDefaults.standard.string(forKey: "grantedUnder.\(which)")
        return !signedAs.isEmpty && was != signedAs && (was != nil || adhocSigned)
    }

    /// Clearing is done once per build: after that the record is this build's own, and an off switch really is off.
    func repairOnce(_ which: String) -> Bool {
        let key = "repairedFor.\(which)"
        guard UserDefaults.standard.string(forKey: key) != signedAs else { return false }
        UserDefaults.standard.set(signedAs, forKey: key)
        return true
    }

    /// Only Tako's own line in the list, never anyone else's. Works without an administrator on macOS 15.
    func clearRecord(_ service: String) -> Bool {
        let id = Bundle.main.bundleIdentifier ?? "com.joesang.tako"
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/usr/bin/tccutil")
        task.arguments = ["reset", service, id]
        task.standardOutput = FileHandle.nullDevice
        task.standardError = FileHandle.nullDevice
        guard (try? task.run()) != nil else { return false }
        task.waitUntilExit()
        return task.terminationStatus == 0
    }

    /// The switch is on and the system still says no: clear Tako's own line in the list, then ask again, so one more switch-on takes.
    func repairAccessibility() {
        let cleared = clearRecord("Accessibility")
        log("accessibility repair cleared=\(cleared)")
        accessRepaired = cleared
        web?.evaluateJavaScript("setRepaired(\(cleared))")
        tellPermissions()
        // The system's own prompt puts Tako back in the list, switched off, ready for the one switch-on.
        _ = AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt": true] as CFDictionary)
        openPrivacy("Privacy_Accessibility")
    }

    /// The same for Screen Recording. The system's request puts this build back in the list, switched off.
    func repairScreen() {
        let cleared = clearRecord("ScreenCapture")
        log("screen capture repair cleared=\(cleared)")
        screenRepaired = cleared
        UserDefaults.standard.set(true, forKey: "askedScreenCapture")
        _ = CGRequestScreenCaptureAccess()
        tellPermissions()
    }

    /// The owner is on their way to the Screen Recording list: make sure Tako is in it first. The system lists an app only when
    /// it asks, and takes one ask per process, so a fresh copy asks; a record gone since the first start (the list cleared, a
    /// reinstall, a system update) left the card pointing at a list with no Tako in it. Already listed, nothing shows.
    func openScreenRecordingList() {
        guard !canCapture, let binary = Bundle.main.executableURL else { return openPrivacy("Privacy_ScreenCapture") }
        DispatchQueue.global().async { [weak self] in
            let task = Process()
            task.executableURL = binary
            task.arguments = ["--list-for-capture"]
            task.standardOutput = FileHandle.nullDevice
            task.standardError = FileHandle.nullDevice
            let ran = (try? task.run()) != nil
            if ran {
                // The request answers at once; two seconds is for a Mac too busy to start it.
                let done = DispatchSemaphore(value: 0)
                DispatchQueue.global().async { task.waitUntilExit(); done.signal() }
                if done.wait(timeout: .now() + 2) == .timedOut { task.terminate() }
            }
            DispatchQueue.main.async {
                self?.log("screen capture listed by a fresh process ran=\(ran)")
                self?.openPrivacy("Privacy_ScreenCapture")
            }
        }
    }

    func openPrivacy(_ pane: String) {
        if let page = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(pane)") { NSWorkspace.shared.open(page) }
    }

    /// A fresh copy of Tako says whether Screen Recording is on now; if it is, restart into it, but never in the middle of a job.
    func restartOnceScreenIsOn() {
        guard !askingFresh, let binary = Bundle.main.executableURL else { return }
        askingFresh = true
        DispatchQueue.global().async { [weak self] in
            let task = Process(), out = Pipe()
            task.executableURL = binary
            task.arguments = ["--can-capture"]
            task.standardOutput = out
            task.standardError = FileHandle.nullDevice
            var yes = false
            if (try? task.run()) != nil {
                task.waitUntilExit()
                yes = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8)?.hasPrefix("yes") == true
            }
            DispatchQueue.main.async {
                guard let self else { return }
                self.askingFresh = false
                if self.screenFresh != yes {
                    // Asked by this Tako, the answer is this Tako's: one asked from Terminal answers for Terminal.
                    self.screenFresh = yes
                    self.log("screen capture fresh process=\(yes ? "yes" : "no")")
                }
                guard !self.canCapture else { return }
                let why = yes ? "restart" : (self.screenWhy == "restart" ? "off" : self.screenWhy)
                if why != self.screenWhy { self.screenWhy = why; self.tellPermissions() }
                guard yes, !self.operating, self.gesture == nil, self.listener == nil, !self.jobUnderWay() else { return }
                self.relaunch()
            }
        }
    }

    /// Screen Recording counts only for a process started after it was switched on: start this one again, where it was.
    func relaunch() {
        let script = """
        #!/bin/sh
        for _ in $(seq 1 100); do kill -0 "$1" 2>/dev/null || break; sleep 0.1; done
        open "$2"
        """
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/bin/sh")
        task.arguments = ["-c", script, "relaunch", "\(getpid())", Bundle.main.bundleURL.path]
        task.standardInput = FileHandle.nullDevice
        task.standardOutput = FileHandle.nullDevice
        task.standardError = FileHandle.nullDevice
        guard (try? task.run()) != nil else { return }
        log("relaunching for screen recording")
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { [weak self] in self?.quit() }
    }

    /// A job the owner started since this Tako began and not yet ended (records.py lists them): a restart would cut it off.
    func jobUnderWay() -> Bool {
        let file = takoHome.appendingPathComponent("working.json")
        guard let data = try? Data(contentsOf: file), let jobs = try? JSONSerialization.jsonObject(with: data) as? [Double] else { return false }
        let since = launchedAt.timeIntervalSince1970 - 5
        return jobs.contains { $0 > since }
    }
}
