// Which conversation a chat app is showing: WeChat's read off the top strip of its window, DingTalk's asked through Accessibility (DingTalk.swift).
import AppKit
import ScreenCaptureKit
import Vision
import CoreML
import QuartzCore

extension Controller {
    // MARK: which conversation is open
    //
    // Read the top strip locally. A version that exposes a group heading through
    // Accessibility can supply that heading if the strip cannot be seen. The chat itself is never captured
    // unless the owner asks it to look.
    //
    // Which chat is open has one answer, the brain's (`Chats._confirm`), for the panel, a fill's check and the promises compared here.
    // A click on the stuck chat app's window, or the app coming forward, may change it: the brain hears `looking` at once and nothing goes under the
    // chat before. Then the strip is read until two reads agree (WeChat may still be drawing the chat just clicked), at most 2.5 s; a read that already
    // names a chat the brain knows is sent straight away. Each read is one-shot and follows an event: no timer runs while nothing happens.
    // `by`: what kind of event it was. DingTalk is asked only when that may have changed its chat (`DingTalkLooks`).
    func noteHeaderActivity(switching: Bool = false, by kind: DingTalkLooks.Event = .quiet) {
        let front = NSWorkspace.shared.frontmostApplication
        guard [weChatBundle, dingTalkBundle].contains(front?.bundleIdentifier) else { return }
        entrusted.noteChatActivity(by: switching ? .switching : kind)
        guard isWeChat || isDingTalk, (goo.mode == .attached || goo.mode == .open), front?.processIdentifier == pid, !desktopPanel else { return }
        let now = CACurrentMediaTime()
        var selection = switching
        if switching {
            // A click in the conversation itself can keep a visible-only
            // session. A list selection can open a room with the same title.
            if isWeChat, kind == .switching, let target, let edge = listEnds[target.id], edge > 0, pointerOnTarget {
                selection = NSEvent.mouseLocation.x - target.frame.minX < edge
            }
            tellChat(["looking": true, "bundle": bundle, "selection": selection])
        }
        if isDingTalk {
            // DingTalk tells through Accessibility, in milliseconds: look right after the click and once more when its pane has redrawn.
            // Typing looks once when it pauses, a scroll never, and an earlier press's looks are not made (`DingTalkLooks`).
            let looks = dingTalkLooks.after(switching ? .switching : kind == .scroll ? .scroll : .quiet)
            guard !looks.isEmpty else { return }
            headerClickAt = now
            for look in looks { DispatchQueue.main.asyncAfter(deadline: .now() + look.delay) { [weak self] in self?.followDingTalk(look) } }
            return
        }
        // Typing or scrolling only starts a round when none is under way; a click starts a new one, and reads from before it don't count.
        guard switching || now >= headerUntil else { return }
        headerRecoveryIssued = false
        headerClickAt = now; headerUntil = now + WeChatHeaderRound.limit; headerRound = WeChatHeaderRound(selection: selection)
        if switching {
            // A scheduled read from the previous round can otherwise fire
            // milliseconds after this click, while the previous title is visible.
            headerLooking = true
            headerDue = 0
            headerDeferred = false
        }
        scheduleHeaderRead(after: 0.12)
    }

    /// Whether the pointer is over the window it is stuck to: a click anywhere else (the panel, another app) changes no chat.
    var pointerOnTarget: Bool {
        guard let id = target?.id else { return false }
        return NSWindow.windowNumber(at: NSEvent.mouseLocation, belowWindowWithWindowNumber: 0) == id
    }

    // Opening the panel can move the list divider over the new title.
    // Let the animation finish, then look once without simulating a selection.
    func headerWidthChanged() {
        guard isWeChat, let current = target else { return }
        listEnds[current.id] = nil
        headerResize?.cancel()
        let stamp = headerClickAt
        let work = DispatchWorkItem { [weak self] in
            guard let self, self.target?.id == current.id, self.target?.frame.width == current.frame.width,
                  self.isWeChat, self.stuckOn, !self.desktopPanel, self.headerClickAt == stamp else { return }
            self.headerUntil = 0
            self.noteHeaderActivity()
        }
        headerResize = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.24, execute: work)
    }

    func scheduleHeaderRead(after delay: Double) {
        let due = CACurrentMediaTime() + delay
        guard headerDue == 0 || due < headerDue else { return }
        headerDue = due
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            guard let self, self.headerDue == due else { return }
            self.headerDue = 0
            self.headerLate = Int((CACurrentMediaTime() - due) * 1000)   // how long the main thread kept the read waiting
            self.readHeaderIfDue(title: false)
        }
    }

    /// Tells the brain which chat a chat app shows, numbered so a late answer never overrides a newer one. The reply carries the brain's answer:
    /// kept for the promises compared here, and the panel redrawn at once. No title or chat identifier is logged.
    func tellChat(_ body: [String: Any], timing: String = "") {
        headerSeq += 1
        let seq = headerSeq, window = target?.id
        let looking = body["looking"] as? Bool == true, sent = CACurrentMediaTime()
        if looking { openChat = "" }
        post(path: "/current", body: body.merging(["seq": [headerRun, seq]]) { a, _ in a }) { [weak self] data in
            let answer = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
            DispatchQueue.main.async {
                guard let self, self.headerSeq == seq, self.target?.id == window else { return }
                // Past half a second unconfirmed the panel says 正在看…; under it, it goes straight from one name to the next.
                self.web.evaluateJavaScript(looking ? "window.tickSoon && tickSoon(550)" : "window.tickSoon && tickSoon(0)", completionHandler: nil)
                if answer["looking"] as? Bool != true, let name = answer["chat"] as? String, name != self.openChat {
                    self.openChat = name
                    self.entrusted.wake()
                }
                let brainMs = answer["ms"] as? Int ?? -1
                if !timing.isEmpty {
                    let confirmed = answer["looking"] as? Bool == false && (answer["chat"] as? String)?.isEmpty == false
                    let state = body["titles"] == nil ? "" : " confirmed=\(confirmed ? 1 : 0)"
                    self.log("\(timing) brain=\(brainMs)ms total=\(Int((CACurrentMediaTime() - sent) * 1000))ms\(state)")
                }
            }
        }
    }

    /// The chat open in the DingTalk window it is stuck to; the brain hears of a change, and of a name it can't read once the pane has settled.
    func followDingTalk(_ look: DingTalkLooks.Look) {
        guard dingTalkLooks.due(look), isDingTalk, goo.mode == .attached || goo.mode == .open, !desktopPanel else { return }
        let began = CACurrentMediaTime()
        let name = DingTalk.openChat(pid: pid) ?? ""
        dingTalkReads += 1
        // The first look says a name it reads (the same one too: that settles a click inside the chat); the last one says whatever it found, nothing included.
        guard look.last || !name.isEmpty else { return }
        tellChat(["bundle": dingTalkBundle, "chat": name],
                 timing: "chat dingtalk since-click=\(Int((began - headerClickAt) * 1000))ms read=\(Int((CACurrentMediaTime() - began) * 1000))ms reads=\(dingTalkReads)")
    }

    /// Never gate a requested read or the fresh proof required before paste.
    @MainActor func automaticPicture(pid: pid_t, window: Int, frame: CGRect) -> Bool {
        guard let info = WeChatCaption.windowInfo(pid: pid, windowID: window, frame: frame) else { return false }
        return headerPictures.permits(pid: pid, window: window, hidden: info.hidden)
    }

    /// `title`: the time has come to look at an ordinary window's title again (every couple of seconds while stuck on).
    func readHeaderIfDue(title: Bool) {
        guard !desktopPanel else { return }
        // Any other window: its title is all that changes, and the system already tells us that.
        if title, !isWeChat, (goo.mode == .attached || goo.mode == .open), let id = target?.id,
           let info = (CGWindowListCopyWindowInfo(.optionIncludingWindow, CGWindowID(id)) as? [[String: Any]])?.first {
            reportStuck(title: info[kCGWindowName as String] as? String ?? "")
        }
        guard isWeChat, goo.mode == .attached || goo.mode == .open, let current = target,
              NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
            // WeChat left the front mid-round: nothing was read that says the chat changed, so the brain stops waiting.
            if headerLooking, !title { headerLooking = false; tellChat(["titles": NSNull(), "left": true]) }
            return
        }
        checkCaptureLoss()
        guard canCapture else {
            if headerLooking {
                headerLooking = false
                tellChat(["titles": [String](), "settled": true, "windowID": String(current.id)])
            }
            return
        }
        if headerBusy { headerDeferred = true; return }
        headerBusy = true
        let id = current.id, width = current.frame.width, listEnd = listEnds[current.id] ?? 0, frontPID = pid
        let capture = headerCapture, began = CACurrentMediaTime(), clickAt = headerClickAt, late = headerLate
        Task.detached { [weak self] in
            // A hidden window can still have a readable title. Ask for it
            // first, without waiting for a blank picture or a second stream.
            // Keep these labels out of the shared capture used by fillChat.
            var status = WeChatCaption.State.unavailable
            let direct = WeChatCaption.read(pid: frontPID, windowID: id, frame: current.frame, hiddenOnly: true) { status = $0 }
            let before = status
            let picture = await self?.automaticPicture(pid: frontPID, window: id, frame: current.frame) == true
            let read = direct == nil && picture ? await capture.read(windowID: id, width: width, listEnd: listEnd,
                                                          frontPID: frontPID, notBefore: max(began, clickAt)) : nil
            if picture && direct == nil && read?.lines.isEmpty != false { status = .unavailable }
            let caption = direct ?? (picture && read?.lines.isEmpty != false && !Task.isCancelled
                ? WeChatCaption.read(pid: frontPID, windowID: id, frame: current.frame) { status = $0 } : nil)
            let titles: HeaderCapture.Result? = caption.map { (0, [$0], [], listEnd) } ?? read
            let systemTitle = status
            let preparing = await HeaderRecognition.shared.preparing
            await MainActor.run { [weak self] in
                guard let self else { return }
                self.headerBusy = false
                // While Vision was busy, a later click's one-shot read may
                // already have come due. It gets a fresh frame of its own.
                if self.headerDeferred {
                    self.headerDeferred = false
                    self.scheduleHeaderRead(after: 0)
                }
                guard clickAt == self.headerClickAt else { return }
                let now = CACurrentMediaTime()
                // The goo moved to another window while this one was read: its title is not that window's.
                guard self.target?.id == id, self.isWeChat, self.pid == frontPID, !self.desktopPanel,
                      self.goo.mode == .attached || self.goo.mode == .open,
                      NSWorkspace.shared.frontmostApplication?.processIdentifier == frontPID else {
                    if self.headerLooking, self.target?.id == id { self.headerLooking = false; self.tellChat(["titles": NSNull(), "left": true]) }
                    return
                }
                guard self.target?.frame == current.frame else { self.headerWidthChanged(); return }
                let fresh = self.chatSkin.flatMap { sample in
                    sample.id == id && sample.pid == frontPID && sample.at >= began ? sample : nil
                }
                if read == nil, fresh == nil, self.chatSkin?.skin != nil {
                    self.chatSkin = nil
                    self.sampleSkin()
                }
                if let titles, titles.listEnd > 0 { self.listEnds[id] = titles.listEnd }
                let band = WeChatHeaderRound.titleStamp(titles)
                let info = band == nil ? WeChatCaption.windowInfo(pid: frontPID, windowID: id, frame: current.frame) : nil
                let noSource = WeChatCaption.noTitleSource(before: before, after: systemTitle, hidden: info?.hidden == true,
                                                          missingFrame: fresh?.missingFrame == true, preparing: preparing)
                let decision = self.headerRound.observe(band: band, sent: self.sentBand, waiting: self.headerLooking,
                                                        elapsed: now - clickAt, duration: now - began, noSource: noSource, captionOnly: !picture)
                if decision.send {
                    // Local diagnostics only. Neither pixels nor any title text.
                    let source = caption != nil ? "caption" : band != nil ? "image" : !picture ? "captionOnly" : preparing ? "loading" : read == nil ? "unavailable" : "empty"
                    let sharing: String
                    if decision.unreadable, let info {
                        sharing = info.hidden ? " sharing=hidden" : " sharing=available"
                    } else {
                        sharing = ""
                    }
                    let rows = decision.unreadable ? [] : titles.map { $0.lines + $0.others } ?? []
                    self.sentBand = decision.unreadable ? 0 : band ?? 0
                    if decision.settled { self.headerLooking = false }
                    let group = !decision.unreadable && titles?.lines.first.flatMap(WeChatCaption.group) != nil
                    self.tellChat(["titles": rows, "settled": decision.settled, "windowID": String(id),
                                   "readerLoading": decision.unreadable && preparing],
                                  timing: "chat wechat since-click=\(Int((began - clickAt) * 1000))ms wait=\(late)ms read=\(Int((now - began) * 1000))ms settled=\(decision.settled ? 1 : 0) source=\(source)\(sharing) ax=\(systemTitle.rawValue) group=\(group ? 1 : 0)")
                }
                if let delay = decision.delay { self.scheduleHeaderRead(after: delay) }
                if decision.unreadable {
                    self.retryHeaderWhenReady(window: id, frontPID: frontPID, clickAt: clickAt)
                }
            }
        }
    }

    /// When both local readers were preparing, try one fresh frame on readiness.
    /// Never wait on the main actor or reuse the title from a reader that timed out.
    func retryHeaderWhenReady(window: Int, frontPID: pid_t, clickAt: CFTimeInterval) {
        guard !headerRecoveryIssued else { return }
        headerRecoveryIssued = true
        Task { [weak self] in
            await HeaderRecognition.shared.retryWhenAvailable { [weak self] in
                await MainActor.run { [weak self] in
                    guard let self, self.headerClickAt == clickAt, self.target?.id == window,
                          self.isWeChat, !self.desktopPanel, self.stuckOn, self.pid == frontPID,
                          self.sentBand == 0, self.canCapture, CGPreflightScreenCaptureAccess(),
                          NSWorkspace.shared.frontmostApplication?.processIdentifier == frontPID else { return }
                    self.headerClickAt = CACurrentMediaTime()
                    self.headerUntil = self.headerClickAt + WeChatHeaderRound.limit
                    self.headerRound = WeChatHeaderRound()
                    self.scheduleHeaderRead(after: 0)
                }
            }
        }
    }

    /// Prepare Vision only when WeChat is already running and screen access is
    /// granted. Render our own label in memory. Never read a window to prepare.
    func prepareWeChatReader() {
        guard !readerPrepared, !selfTest, canCapture, ProcessInfo.processInfo.environment["TAKO_HOME"] == nil,
              !NSRunningApplication.runningApplications(withBundleIdentifier: weChatBundle).isEmpty else { return }
        readerPrepared = true
        Task { @MainActor in
            guard let label = Self.readerLabel() else { return }
            await HeaderRecognition.shared.prepare { _ in
                Self.recognizeHeader(label, width: 940, band: 0, known: 0, useCPU: false)
            }
        }
    }

    @MainActor static func readerLabel() -> CGImage? {
        guard let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 1880, pixelsHigh: 124,
                bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                bytesPerRow: 0, bitsPerPixel: 0) else { return nil }
        bitmap.size = CGSize(width: 940, height: 62)
        guard let context = NSGraphicsContext(bitmapImageRep: bitmap) else { return nil }
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        NSGraphicsContext.current = context
        NSColor.white.setFill()
        NSBezierPath(rect: CGRect(origin: .zero, size: bitmap.size)).fill()
        ("Tako 微信" as NSString).draw(at: CGPoint(x: 120, y: 20),
                                   withAttributes: [.font: NSFont.systemFont(ofSize: 16), .foregroundColor: NSColor.black])
        return bitmap.cgImage
    }

    static func headerTitles(windowID: Int, width: CGFloat, previous: Int, listEnd known: CGFloat, onlyFrontPid: pid_t? = nil,
                             appearance: (@MainActor (Skin?, CGRect, Bool) -> Void)? = nil) async -> HeaderCapture.Result? {
        do {
            guard CGPreflightScreenCaptureAccess() else { return nil }
            if let pid = onlyFrontPid, NSWorkspace.shared.frontmostApplication?.processIdentifier != pid { return nil }
            let available: SCShareableContent? = await CaptureReply.within(0.65) { done in
                SCShareableContent.getExcludingDesktopWindows(true, onScreenWindowsOnly: true) { content, _ in done(content) }
            }
            guard let content = available, !Task.isCancelled,
                  let window = content.windows.first(where: { Int($0.windowID) == windowID }),
                  window.owningApplication?.bundleIdentifier == weChatBundle,
                  onlyFrontPid == nil || window.owningApplication?.processID == onlyFrontPid else { return nil }
            // The app may have resized between the event and the capture.
            guard width > 0, window.frame.width == width, window.frame.height >= 62 else { return nil }
            let config = SCStreamConfiguration()
            config.sourceRect = CGRect(x: 0, y: 0, width: width, height: 62)
            config.width = Int(width * 2)
            config.height = 124
            config.pixelFormat = kCVPixelFormatType_32BGRA
            config.ignoreShadowsSingleWindow = true
            if #available(macOS 14.2, *) { config.includeChildWindows = false }
            config.showsCursor = false
            // A WeChat window closed or hidden mid-read never answers; waiting on it left every later read "busy" until a restart.
            if let pid = onlyFrontPid, NSWorkspace.shared.frontmostApplication?.processIdentifier != pid { return nil }
            let plain = await Hands.shot(SCContentFilter(desktopIndependentWindow: window), config, timeout: 0.45)
            guard !Task.isCancelled, CGPreflightScreenCaptureAccess() else { return nil }
            if let pid = onlyFrontPid, NSWorkspace.shared.frontmostApplication?.processIdentifier != pid { return nil }
            // WeChat's window can screenshot as one flat colour; the stream still shows it.
            let image = await Hands.seen(window, in: content, source: config.sourceRect, scale: 2, plain: plain, requireContent: true)
            guard !Task.isCancelled, CGPreflightScreenCaptureAccess() else { return nil }
            if let pid = onlyFrontPid, NSWorkspace.shared.frontmostApplication?.processIdentifier != pid { return nil }
            if let appearance { await appearance(image.flatMap { Skin(wechatHeader: $0) }, window.frame, image == nil) }
            guard let image else { return nil }
            return try await readHeaderImage(image, width: width, previous: previous, known: known)
        } catch {
            return nil
        }
    }

    // System text recognition can spend seconds preparing models after an
    // upgrade. Keep that synchronous work off the panel's main actor.
    nonisolated static func readHeaderImage(_ image: CGImage, width: CGFloat, previous: Int, known: CGFloat) async throws -> HeaderCapture.Result? {
        guard let bytes = image.dataProvider?.data as Data? else { return nil }
        // Data's own hash only looks at its first bytes, which never change here: hash all of it.
        let band = bytes.withUnsafeBytes { raw -> Int in
            var value: UInt64 = 14695981039346656037
            for byte in raw { value = (value ^ UInt64(byte)) &* 1099511628211 }
            return Int(truncatingIfNeeded: value)
        }
        if band == previous { return (band, [], [], known) }   // same pixels: no OCR, the caller retains its current title

        return await HeaderRecognition.shared.read { useCPU in
            recognizeHeader(image, width: width, band: band, known: known, useCPU: useCPU)
        }
    }

    nonisolated static func recognizeHeader(_ image: CGImage, width: CGFloat, band: Int, known: CGFloat, useCPU: Bool) -> HeaderCapture.Result? {
        let request = VNRecognizeTextRequest()
        request.recognitionLanguages = ["zh-Hans", "en-US"]
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false
        if useCPU { request.preferLocalCPU() }
        do { try VNImageRequestHandler(cgImage: image).perform([request]) } catch { return nil }
        let found = (request.results ?? []).compactMap { o -> WeChatHeaderLayout.Observation? in
            let guesses = o.topCandidates(3).map(\.string)
            return guesses.first.map { (o.boundingBox.minX * width, o.boundingBox.maxX * width, 1 - o.boundingBox.maxY, 1 - o.boundingBox.minY, $0, Array(guesses.dropFirst())) }
        }
        let title = WeChatHeaderLayout.read(found, width: width, known: known)
        return (band, title.lines, title.others, title.listEnd)
    }

    func setWatching(_ on: Bool) {
        if on { panelPlace = .window }
        if !on, let active = listener {  // only stop the listener attached to the window just left
            Task { @MainActor [weak self] in
                if self?.listener === active { self?.stopListening() }
            }
        }
        if on { sentBand = 0; openChat = ""; noteHeaderActivity(switching: true) }
        post(path: "/watching", body: ["on": on])
    }
}

// Use the same languages, accuracy and local Vision model on both paths.
// On systems with no selectable CPU leave the request on its supported device.
extension VNRecognizeTextRequest {
    func preferLocalCPU() {
        if let stages = try? supportedComputeStageDevices,
           let cpu = stages[.main]?.first(where: { device in
               if case .cpu = device { return true }
               return false
           }) {
            setComputeDevice(cpu, for: .main)
        }
    }
}
