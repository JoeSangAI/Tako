// What TAKO can do to a window on request from the server: fill its input, point at something, run a
// script in its app, reopen a document, and take on its look. Filling only ever pastes; it never
// posts Return and never clicks a send button: that is the owner's. General operation is in Operate.swift.
import ApplicationServices
import AppKit
import ScreenCaptureKit
import CoreMedia
import CoreImage
import Vision
import WebKit

/// The side window's web view, which also takes files dropped on it, by path.
final class TakoWeb: WKWebView {
    weak var owner: Controller?
    // The panel never activates its app, so a press on it is often the "first" one. It must not be spent on nothing.
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        guard sender.draggingPasteboard.canReadObject(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) else {
            return super.draggingEntered(sender)
        }
        evaluateJavaScript("setDropping(true)")
        return .copy
    }
    override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
        sender.draggingPasteboard.canReadObject(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) ? .copy : super.draggingUpdated(sender)
    }
    override func draggingExited(_ sender: NSDraggingInfo?) {
        evaluateJavaScript("setDropping(false)")
        super.draggingExited(sender)
    }
    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        evaluateJavaScript("setDropping(false)")
        return owner?.takeFiles(sender) ?? false
    }
}

enum Hands {
    /// The bearer token and the native command queue belong only to the local brain.
    static let localSession: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.connectionProxyDictionary = [:]
        config.urlCache = nil
        config.httpCookieStorage = nil
        return URLSession(configuration: config)
    }()

    static func capture(windowID: Int, size: CGSize, scale: CGFloat, source: CGRect? = nil) async -> CGImage? {
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            guard let window = content.windows.first(where: { Int($0.windowID) == windowID }) else { return nil }
            let config = SCStreamConfiguration()
            if let source { config.sourceRect = source }
            // The window's size now, not the one asked for: it may have just been resized, and the rest of the picture would come out black.
            let area = source?.size ?? window.frame.size
            config.width = Int(area.width * scale)
            config.height = Int(area.height * scale)
            config.showsCursor = false
            let plain = await shot(SCContentFilter(desktopIndependentWindow: window), config)
            return await seen(window, in: content, source: source ?? CGRect(origin: .zero, size: window.frame.size), scale: scale, plain: plain)
        } catch {
            return nil
        }
    }

    /// ScreenCaptureKit never answers for a minimized window or a hidden app's, and the whole tool call would wait for it.
    static func shot(_ filter: SCContentFilter, _ config: SCStreamConfiguration, timeout: TimeInterval = 3) async -> CGImage? {
        await CaptureReply.within(timeout) { answer in
            SCScreenshotManager.captureImage(contentFilter: filter, configuration: config) { image, _ in answer(image) }
        }
    }

    static func flat(_ image: CGImage) -> Bool {
        WindowPixels(image)?.hasContent != true
    }

    /// A static, single-window stream may only draw once. The display-based
    /// fallback instead needs a real filter change, as in 0.3.7. Start it
    /// with an empty allowlist, then select only the requested window.
    static func streamed(display: SCDisplay, windows: [SCWindow], area: CGRect, scale: CGFloat,
                         independent: Bool = false, titleOnly: Bool = false) async -> CGImage? {
        guard !windows.isEmpty, area.width > 0, area.height > 0, !Task.isCancelled else { return nil }
        if independent {
            guard titleOnly, windows.count == 1, area.origin == .zero, area.height <= 62,
                  area.width <= windows[0].frame.width, area.height <= windows[0].frame.height else { return nil }
        }
        final class Frames: NSObject, SCStreamOutput {
            let context = CIContext()
            let lock = NSLock()
            var latest: CGImage?
            var cutoff: CMTime = .invalid
            func begin() {
                lock.lock()
                latest = nil
                cutoff = CMClockGetTime(CMClockGetHostTimeClock())
                lock.unlock()
            }
            func end() {
                lock.lock()
                latest = nil
                cutoff = .invalid
                lock.unlock()
            }
            func stream(_ stream: SCStream, didOutputSampleBuffer buffer: CMSampleBuffer, of type: SCStreamOutputType) {
                guard type == .screen, buffer.isValid,
                      let attachments = CMSampleBufferGetSampleAttachmentsArray(buffer, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
                      let raw = attachments.first?[.status] as? Int, SCFrameStatus(rawValue: raw) == .complete else { return }
                let timestamp = CMSampleBufferGetPresentationTimeStamp(buffer)
                guard timestamp.isNumeric else { return }
                lock.lock()
                let fresh = cutoff.isValid && CMTimeCompare(timestamp, cutoff) >= 0
                lock.unlock()
                guard fresh, let pixel = CMSampleBufferGetImageBuffer(buffer) else { return }
                let picture = CIImage(cvPixelBuffer: pixel)
                guard let image = context.createCGImage(picture, from: picture.extent) else { return }
                lock.lock()
                if cutoff.isNumeric && CMTimeCompare(timestamp, cutoff) >= 0 { latest = image }
                lock.unlock()
            }
            func take() -> CGImage? {
                lock.lock()
                defer { lock.unlock() }
                let value = latest
                latest = nil
                return value
            }
        }
        let config = SCStreamConfiguration()
        config.sourceRect = area
        config.width = Int(area.width * scale)
        config.height = Int(area.height * scale)
        config.pixelFormat = kCVPixelFormatType_32BGRA
        config.showsCursor = false
        config.capturesAudio = false
        if titleOnly {
            config.ignoreShadowsSingleWindow = true
            config.ignoreShadowsDisplay = true
            if #available(macOS 14.2, *) { config.includeChildWindows = false }
        }
        config.minimumFrameInterval = CMTime(value: 1, timescale: 10)
        let frames = Frames()
        func targetOnly() -> SCContentFilter {
            if independent { return SCContentFilter(desktopIndependentWindow: windows[0]) }
            return SCContentFilter(display: display, including: windows)
        }
        let switchToTitle = titleOnly && !independent
        let initial = switchToTitle
            ? SCContentFilter(display: display, including: [SCRunningApplication](), exceptingWindows: [])
            : targetOnly()
        let stream = SCStream(filter: initial, configuration: config, delegate: nil)
        let deadline = CACurrentMediaTime() + (titleOnly ? 1.15 : 3.5)
        func selectTarget() async -> Bool {
            let changed: Bool? = await CaptureReply.within(deadline - CACurrentMediaTime()) { done in
                stream.updateContentFilter(targetOnly()) { error in done(error == nil) }
            }
            return changed == true && !Task.isCancelled
        }
        do {
            try stream.addStreamOutput(frames, type: .screen, sampleHandlerQueue: DispatchQueue(label: "tako.streamed"))
            defer {
                frames.end()
                stream.stopCapture(completionHandler: { _ in })
            }
            if independent { frames.begin() }
            let started: Bool? = await CaptureReply.within(deadline - CACurrentMediaTime()) { done in
                stream.startCapture { error in done(error == nil) }
            }
            guard started == true, !Task.isCancelled else { return nil }
            if switchToTitle {
                try await Task.sleep(nanoseconds: 50_000_000)
                // Ignore all startup frames, including those queued before the
                // system confirmed the switch. Never sample the desktop.
                guard await selectTarget() else { return nil }
                frames.begin()
            } else if !titleOnly {
                try await Task.sleep(nanoseconds: 100_000_000)
            }
            for attempt in 0..<2 {
                try Task.checkCancellation()
                if !titleOnly || attempt > 0 {
                    // A slow compositor may still be changing filters. Drop
                    // the transition and ask for a fresh target-only frame.
                    frames.begin()
                    guard await selectTarget() else { return nil }
                }
                let waits = titleOnly ? 3 : (attempt == 0 ? 6 : 8)
                for _ in 0..<waits {
                    try await Task.sleep(nanoseconds: 75_000_000)
                    guard CACurrentMediaTime() <= deadline else { return nil }
                    if let image = frames.take(), image.width == config.width, image.height == config.height, !flat(image) {
                        return image
                    }
                }
            }
            return nil
        } catch {
            return nil
        }
    }

    /// A screenshot of this area of an on-screen window, by the stream when the plain one comes back flat.
    static func seen(_ window: SCWindow, in content: SCShareableContent, source: CGRect, scale: CGFloat, plain: CGImage?,
                     requireContent: Bool = false) async -> CGImage? {
        if let plain, plain.width == Int(source.width * scale), plain.height == Int(source.height * scale), !flat(plain) { return plain }
        // A genuinely empty editor can be a valid before-image. A blank
        // title strip is never evidence of a conversation or its appearance.
        let fallback = requireContent ? nil : plain
        guard window.isOnScreen,
              let display = content.displays.first(where: { $0.frame.contains(CGPoint(x: window.frame.midX, y: window.frame.midY)) }) else { return fallback }
        let area = source.offsetBy(dx: window.frame.minX - display.frame.minX, dy: window.frame.minY - display.frame.minY)
        if requireContent, source.origin == .zero, source.height <= 62 {
            // A single-window stream uses local coordinates, including when
            // the title bar straddles two displays. Only use this alternative
            // for a shareable window, with the same crop as the one-shot.
            if let pid = window.owningApplication?.processID,
               WeChatCaption.windowInfo(pid: pid, windowID: Int(window.windowID), frame: window.frame)?.hidden == false,
               let image = await streamed(display: display, windows: [window], area: source, scale: scale,
                                          independent: true, titleOnly: true) { return image }
            guard !Task.isCancelled else { return nil }
            return await streamed(display: display, windows: [window], area: area, scale: scale, titleOnly: true)
        }
        return await streamed(display: display, windows: [window], area: area, scale: scale) ?? fallback
    }

    /// The window as it looks with its own menus and pop-ups, which are separate windows; other apps don't get in the picture.
    static func captureLive(_ win: Win, scale: CGFloat, source: CGRect? = nil) async -> CGImage? {
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
            if let only = content.windows.first(where: { Int($0.windowID) == win.id }), !only.isOnScreen {
                // On another desktop or hidden: this window alone can still be drawn.
                let area = source ?? CGRect(origin: .zero, size: win.frame.size)
                let config = SCStreamConfiguration()
                config.sourceRect = area
                config.width = Int(area.width * scale)
                config.height = Int(area.height * scale)
                config.showsCursor = false
                return await shot(SCContentFilter(desktopIndependentWindow: only), config)
            }
            // Its own menus and sheets, not the app's other windows, which may lie in front of this one.
            let windows = content.windows.filter {
                $0.owningApplication?.processID == win.pid && $0.isOnScreen && (Int($0.windowID) == win.id || $0.windowLayer != 0 || win.frame.contains($0.frame) && $0.frame.size != win.frame.size)
            }
            guard !windows.isEmpty, let display = content.displays.first(where: { $0.frame.contains(CGPoint(x: win.frame.midX, y: win.frame.midY)) }) ?? content.displays.first else { return nil }
            let area = source ?? CGRect(origin: .zero, size: win.frame.size)
            let config = SCStreamConfiguration()
            config.sourceRect = area.offsetBy(dx: win.frame.minX - display.frame.minX, dy: win.frame.minY - display.frame.minY)
            config.width = Int(area.width * scale)
            config.height = Int(area.height * scale)
            config.showsCursor = false
            let plain = await shot(SCContentFilter(display: display, including: windows), config)
            if let plain, !flat(plain) { return plain }
            return await streamed(display: display, windows: windows, area: config.sourceRect, scale: scale) ?? plain
        } catch {
            return nil
        }
    }

    /// Text and where it is, with the box in window coordinates (y down).
    static func recognize(_ image: CGImage, size: CGSize, preferCPU: Bool = false) -> [(text: String, box: CGRect)] {
        let request = VNRecognizeTextRequest()
        request.recognitionLanguages = ["zh-Hans", "en-US"]
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false
        if preferCPU { request.preferLocalCPU() }
        try? VNImageRequestHandler(cgImage: image).perform([request])
        return (request.results ?? []).compactMap { o in
            guard let top = o.topCandidates(1).first else { return nil }
            let b = o.boundingBox
            return (top.string, CGRect(x: b.minX * size.width, y: (1 - b.maxY) * size.height, width: b.width * size.width, height: b.height * size.height))
        }.sorted { abs($0.box.minY - $1.box.minY) < 6 ? $0.box.minX < $1.box.minX : $0.box.minY < $1.box.minY }
    }

    static func jpeg(_ image: CGImage, scale: CGFloat = 1, quality: CGFloat) -> String? {
        var picture = image
        if scale < 1, let context = CGContext(data: nil, width: Int(CGFloat(image.width) * scale), height: Int(CGFloat(image.height) * scale),
                bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) {
            context.interpolationQuality = .high
            context.draw(image, in: CGRect(x: 0, y: 0, width: context.width, height: context.height))
            picture = context.makeImage() ?? image
        }
        return NSBitmapImageRep(cgImage: picture).representation(using: .jpeg, properties: [.compressionFactor: quality])?.base64EncodedString()
    }

    /// Where these words are among lines read off a picture: inside one line, or running over a few. `forgiving` lets about one character in five differ, never a number.
    static func place(of text: String, in lines: [(text: String, box: CGRect)], forgiving: Bool = false) -> CGRect? {
        let want = normalize(text)
        guard !want.isEmpty else { return nil }
        let plain = lines.map { normalize($0.text) }
        // Ending as early and starting as late as it can: the ring goes round these words, not the lines above them.
        for end in lines.indices {
            var joined = "", box = lines[end].box
            for start in stride(from: end, through: max(0, end - 5), by: -1) {
                joined = plain[start] + joined
                box = box.union(lines[start].box)
                guard forgiving ? (want.count >= 4 && closeEnough(want, within: joined)) : joined.contains(want) else { continue }
                // One line and only part of it: narrow down to about where the words sit.
                if start == end, let range = lines[end].text.range(of: text), lines[end].text.count > text.count {
                    let total = CGFloat(lines[end].text.count), before = CGFloat(lines[end].text.distance(from: lines[end].text.startIndex, to: range.lowerBound))
                    return CGRect(x: box.minX + box.width * before / total - 4, y: box.minY, width: box.width * CGFloat(text.count) / total + 8, height: box.height)
                }
                return box
            }
        }
        // Asked about a whole passage, and the picture shows a line of it.
        return forgiving ? nil : zip(plain, lines).filter { $0.0.count >= 4 && want.contains($0.0) }.max { $0.0.count < $1.0.count }?.1.box
    }

    /// Whether the words appear somewhere in the text with few enough differences (the smallest edit distance to any stretch of it), their numbers intact.
    static func closeEnough(_ want: String, within text: String) -> Bool {
        let digits = { (words: String) in words.filter(\.isNumber) }
        guard digits(text).contains(digits(want)) || digits(want).isEmpty else { return false }
        let a = Array(want), b = Array(text)
        var column = Array(0...a.count)
        var best = column[a.count]
        for character in b {
            var previous = column[0]
            column[0] = 0
            for i in 1...a.count {
                let held = column[i]
                column[i] = min(held + 1, column[i - 1] + 1, previous + (a[i - 1] == character ? 0 : 1))
                previous = held
            }
            best = min(best, column[a.count])
        }
        return best * 5 <= a.count
    }

    /// The lines most like what was asked for, for saying what is there instead.
    static func nearest(to want: String, in lines: [(text: String, box: CGRect)]) -> [String] {
        let wanted = Set(want)
        let scored: [(text: String, shared: Int)] = lines.map { ($0.text, Set(normalize($0.text)).intersection(wanted).count) }
        let likely = scored.filter { $0.shared * 2 >= min(wanted.count, 8) }.sorted { $0.shared > $1.shared }
        return likely.prefix(3).map { String($0.text.prefix(40)) }
    }

    /// A chat by its full name or its short one: 小林 is 小林-市场 助理, because the name stops at a break there, but it is not 小林妈妈.
    static func sameChat(_ want: String, _ line: String) -> Bool {
        sameChatName(want, line)
    }

    /// A name WeChat cut short to fit: what is left ends in an ellipsis (often read as a dot or two) and is how the name begins.
    static func cutShort(_ want: String, _ line: String) -> Bool {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        guard let last = trimmed.last, "…⋯.。".contains(last) else { return false }
        let start = normalize(trimmed), whole = normalize(want)
        return start.count >= 4 && start.count < whole.count && whole.hasPrefix(start)
    }

    static func normalize(_ text: String) -> String {
        String(text.precomposedStringWithCompatibilityMapping.filter { $0.isLetter || $0.isNumber }).lowercased()
    }
}

extension Controller {
    func takeFiles(_ sender: NSDraggingInfo) -> Bool {
        let urls = sender.draggingPasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL] ?? []
        return attach(urls.map(\.path))
    }

    @discardableResult
    func attach(_ paths: [String], context: String? = nil) -> Bool {
        guard !paths.isEmpty, let data = try? JSONSerialization.data(withJSONObject: paths),
              let json = String(data: data, encoding: .utf8) else { return false }
        if let context {
            web.callAsyncJavaScript("return window.addFiles(paths, context)", arguments: ["paths": paths, "context": context],
                                    in: nil, in: .page, completionHandler: nil)
        } else {
            web.evaluateJavaScript("addFiles(\(json))")
        }
        return true
    }

    /// The + in the panel. The open panel needs TAKO in front for a moment; the owner's app comes back after.
    func pickFiles(context: String? = nil) {
        let before = NSWorkspace.shared.frontmostApplication
        let open = NSOpenPanel()
        open.allowsMultipleSelection = true
        open.canChooseDirectories = true
        open.prompt = "添加"
        NSApp.activate(ignoringOtherApps: true)
        open.begin { [weak self] answer in
            before?.activate()
            guard let self else { return }
            self.side.makeKey()
            if answer == .OK { self.attach(open.urls.map(\.path), context: context) }
        }
    }

    /// 换位置… in 历史: the owner picks where Tako's folder goes; the panel then asks whether the old one comes along.
    func chooseFolder(from now: String) {
        let before = NSWorkspace.shared.frontmostApplication
        let open = NSOpenPanel()
        open.canChooseFiles = false
        open.canChooseDirectories = true
        open.canCreateDirectories = true
        open.prompt = "放在这里"
        open.message = "Tako 的对话记录和做出的文件放在哪个文件夹"
        if !now.isEmpty { open.directoryURL = URL(fileURLWithPath: now).deletingLastPathComponent() }
        NSApp.activate(ignoringOtherApps: true)
        open.begin { [weak self] answer in
            before?.activate()
            guard let self else { return }
            self.side.makeKey()
            guard answer == .OK, let chosen = open.url?.path,
                  let data = try? JSONSerialization.data(withJSONObject: [chosen]), let text = String(data: data, encoding: .utf8) else { return }
            self.web.evaluateJavaScript("folderChosen(\(text)[0])", completionHandler: nil)
        }
    }

    func openFile(_ path: String) {
        // A click on a file in the panel opens documents; nothing the model names gets to run.
        let url = URL(fileURLWithPath: path)
        let running: Set<String> = ["app", "command", "tool", "sh", "zsh", "bash", "pkg", "mpkg", "dmg", "terminal", "scpt", "scptd", "applescript", "workflow", "py", "jar", "action"]
        if running.contains(url.pathExtension.lowercased()) || FileManager.default.isExecutableFile(atPath: path) && url.pathExtension.isEmpty {
            NSWorkspace.shared.activateFileViewerSelecting([url])
        } else {
            NSWorkspace.shared.open(url)
        }
    }

    func post(path: String, body: [String: Any]?, done: ((Data?) -> Void)? = nil) {
        guard let url, url.host == "127.0.0.1", var parts = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return }
        parts.path = path
        guard let endpoint = parts.url else { return }
        var request = URLRequest(url: endpoint, timeoutInterval: 40)
        if let body {
            request.httpMethod = "POST"
            request.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        Hands.localSession.dataTask(with: request) { data, _, _ in done?(data) }.resume()
    }

    func reportStuck(title: String) {
        guard !desktopPanel else { return }
        side.level = .normal
        let id = target?.id ?? 0
        let document = trusted && !isWeChat && !isDingTalk ? DocumentIdentity.token(pid: pid, id: id, bundle: bundle) ?? "" : ""
        let key = "\(id)|\(title)|\(document)"
        guard key != lastReported else { return }
        lastReported = key
        post(path: "/stuck", body: ["app": appName, "bundle": bundle, "title": title, "id": "\(id)", "documentKey": document])
    }

    // MARK: commands from the server

    func pollCommands() {
        post(path: "/native/next", body: nil) { [weak self] data in
            let command = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
            DispatchQueue.main.async {
                guard let self else { return }
                if let id = command["id"] as? String {
                    Task { @MainActor in
                        let result = await self.run(command)
                        self.post(path: "/native/result", body: ["id": id, "result": result])
                    }
                }
                // A failed poll means the server is restarting: don't spin.
                DispatchQueue.main.asyncAfter(deadline: .now() + (data == nil ? 1 : 0.01)) { self.pollCommands() }
            }
        }
    }

    @MainActor
    func run(_ command: [String: Any]) async -> [String: Any] {
        let name = command["command"] as? String
        if name == "arrivalWatching" { arrivalWatching = command["on"] as? Bool ?? false; return ["ok": true] }
        if name == "entrustedSync" {
            entrusted.wakeAt = command["wake"] as? Double
            if let line = command["teach"] as? String, !line.isEmpty { teaching.firstTry(line, tries: 600) }  // the first try's next step (`ladder.py`)
            return await entrusted.sync(command["items"] as? [[String: Any]] ?? [], revision: command["revision"] as? Double ?? 0, ask: true,
                                        recent: command["recently_put_down"] as? [[String: Any]])
        }
        if name == "filePermission" {
            if !filePermissionExplained {
                filePermissionExplained = true
                web.evaluateJavaScript("setFilePermissionNeeded(true)", completionHandler: nil)
            }
            return ["ok": true]
        }
        if name == "entrustedWake" { entrusted.wake(); return ["ok": true] }
        if name == "refreshSystemSources" { systemSources.refresh(force: true); return ["ok": true] }
        if name == "windows" { return listWindows() }
        if name == "endSteps" { endSteps(); return ["ok": true] }
        if name == "followDone" { followDone(); return ["ok": true] }
        if name == "giveFrontBack" { return giveFrontBack(why: command["why"] as? String ?? "done") }
        if name == "listenStop" { await stopListening()?.value; return ["ok": true, "flushed": true] }
        if name == "closeDocument" { return await closeDocument(command["document"] as? String ?? "", onlyIfHeld: command["held"] as? Bool ?? false) }
        if name == "openDocument" { return openDocument(command["document"] as? String ?? "", in: command["app"] as? String) }
        if name == "desktopAI" { return await DesktopAI.run(command, base: url) }
        let window = command["window"] as? String ?? (command["window"] as? Int).map(String.init)
        guard let win = await resolve(window) else {
            if name == "fill", command["chatProof"] != nil {
                return ["ok": false, "stage": "window", "attempted": false, "targetChanged": true, "error": "原微信窗口已关闭，未粘贴。"]
            }
            return ["ok": false, "error": window.map { "没找到窗口“\($0)”，它可能没打开" } ?? "TAKO 现在没有粘在窗口上"]
        }
        switch name {
        case "about": return await about(win)
        case "resolve":
            let frame = ["x": win.frame.minX, "y": win.frame.minY, "w": win.frame.width, "h": win.frame.height]
            let document = trusted && command["identity"] as? Bool == true ? DocumentIdentity.token(pid: win.pid, id: win.id, bundle: win.bundle) ?? "" : ""
            return ["ok": true, "id": win.id, "app": win.app, "bundle": win.bundle, "title": win.title, "frame": frame, "stuck": win.id == target?.id, "documentKey": document]
        case "textSelectionOnly":
            var raw: CFTypeRef?, role: CFTypeRef?
            guard win.bundle == "com.apple.TextEdit", win.id == target?.id, window == String(win.id),
                  let field = verifiedEditor(win),
                  AXUIElementCopyAttributeValue(field, kAXRoleAttribute as CFString, &role) == .success,
                  role as? String == "AXTextArea",
                  AXUIElementCopyAttributeValue(field, kAXSelectedTextAttribute as CFString, &raw) == .success,
                  let selection = raw as? String, !selection.isEmpty, selection.utf16.count <= 400 else {
                return ["ok": false]
            }
            return ["ok": true, "text": selection]
        case "look": return await look(win)
        case "listenStart": return await startListening(win)
        case "titles": return await titles(win)
        case "chatMessages":
            // Asked only when the owner speaks on DingTalk: the open chat and what its window shows, whose each line is. Nothing else reads them.
            guard win.bundle == dingTalkBundle, let read = DingTalk.read(pid: win.pid, messages: true) else { return ["ok": false] }
            var answer: [String: Any] = ["ok": true, "chat": read.chat, "about": read.about, "rows": read.messages.map { ["me": $0.me, "who": $0.who, "time": $0.time, "text": $0.text] }]
            if let latest = read.latest { answer["latest"] = ["time": latest.time, "text": latest.text] }
            return answer
        case "fill":
            let proof = command["chatProof"] as? [String] ?? []
            if win.isWeChat || command["chatProof"] != nil {
                guard win.isWeChat, !proof.isEmpty, window == String(win.id) else {
                    return ["ok": false, "stage": "window", "attempted": false, "targetChanged": true, "error": "微信目标窗口或标题未确认，未粘贴。"]
                }
            }
            let panelStarted = command["panelStarted"] as? Double
            if let panelStarted {
                guard win.isWeChat, win.id == target?.id, !proof.isEmpty,
                      WeChatInput.acceptsPress(age: CACurrentMediaTime() - panelStarted) else {
                    return ["ok": false, "stage": "cancelled", "attempted": false, "targetChanged": true,
                            "error": "这次填入已过期，未粘贴。请确认原聊天后再试。"]
                }
            }
            var result = await fill(win, text: command["text"] as? String ?? "", files: command["files"] as? [String] ?? [],
                                    proof: proof, commandID: command["id"] as? String ?? "", panelStarted: panelStarted)
            if win.isWeChat, let app = NSRunningApplication(processIdentifier: win.pid),
               app.bundleIdentifier == weChatBundle, let url = app.bundleURL,
               let series = WeChatInput.clientSeries(Bundle(url: url)?.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String) {
                result["clientSeries"] = series
            }
            return result
        case "point": return await point(win, at: command["text"] as? String ?? "")
        case "script": return await script(command["script"] as? String ?? "", to: command["bundle"] as? String, within: command["within"] as? Double ?? 80)
        case "closeFileChooser": return closeFileChooser(win)
        case "openChat":
            if let wait = waitingOnSibling(win) { return wait }
            return await openChat(command["name"] as? String ?? "", in: win)
        case "isBack":
            // Their words going into the panel: the input box is about to be clicked out from under them.
            let typing = side.isKeyWindow && CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: .keyDown) < 3
            // How long since the owner last clicked or held ⌘/⌃ (⌘Tab): typing on is not going anywhere. Hardware only, so what Tako posts to an app doesn't count.
            let input = min(CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: .leftMouseDown), CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: .flagsChanged))
            // `still`: how long their hands must have rested first (a queued hand-over waits 3 seconds, a step left for them longer).
            let still = max(1, min(60, command["still"] as? Double ?? 1))
            let front = isFront(win) && !coveredByItsOwn(win) && waitingOnSibling(win) == nil
            return ["ok": front && !typing && ownerIsAway(from: win, still: still), "front": front, "app": win.app, "input": input]
        case "followTo": return followTo(win)
        case "borrowFront": return await borrowFront(win, bundle: command["bundle"] as? String ?? "", still: command["still"] as? Double ?? 5)
        case "bringForward":
            // Only ever for a button the owner pressed: everything else works without being in front.
            if let started = command["panelStarted"] as? Double {
                let age = CACurrentMediaTime() - started
                guard win.isWeChat, win.id == target?.id, window == String(win.id),
                      WeChatInput.acceptsPress(age: age) else {
                    return ["ok": false, "stage": "cancelled", "attempted": false,
                            "error": "原窗口已变化或这次填入已过期，未粘贴。"]
                }
                guard !weChatInput().interrupted(elapsed: age) else {
                    return ["ok": false, "stage": "interrupted", "attempted": false,
                            "error": "检测到新的操作，未切换窗口或粘贴。"]
                }
                if isFront(win), let wait = waitingOnSibling(win) {
                    return ["ok": false, "stage": "sibling", "attempted": false,
                            "error": wait["error"] ?? "当前是另一个微信窗口，未粘贴。"]
                }
            }
            NSRunningApplication(processIdentifier: win.pid)?.activate()
            if let window = axWindow(pid: win.pid, frame: win.frame, id: win.id) { AXUIElementPerformAction(window, kAXRaiseAction as CFString) }
            try? await Task.sleep(nanoseconds: 300_000_000)
            return ["ok": true]
        case "step": return await step(command["step"] as? [String: Any] ?? [:], in: win, confirmed: command["confirmed"] as? Bool ?? false)
        default: return ["ok": false, "error": "unknown command"]
        }
    }

    // MARK: looking

    /// The file this window has open: the app says so, or the title names a file the app holds open.
    @MainActor
    func documentPath(_ win: Win) async -> String? {
        if win.bundle == "com.apple.finder" {
            // A Finder window only shows a folder's name; two folders can share it, so the path has to come from Finder.
            let title = currentTitle(id: win.id).replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"")
            // By where it sits too: two windows can show folders of one name. Short: the first time this is the system asking the owner, and nothing waits for that.
            let result = await script("tell application \"Finder\"\nrepeat with i from 1 to count of Finder windows\nset w to Finder window i\nset b to bounds of w\nif name of w is \"\(title)\" and item 1 of b is \(Int(win.frame.minX)) and item 2 of b is \(Int(win.frame.minY)) then return POSIX path of (target of w as alias)\nend repeat\nend tell", within: 3)
            let path = (result["output"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if path.hasPrefix("/") { return path }
            // Finder said no (nobody has allowed Tako to ask it). Spotlight knows folders by name without that, and what the window lists tells apart folders of one name.
            let listed = Controller.finderRows(win, axWindow(pid: win.pid, frame: win.frame, id: win.id)).map(\.name)
            return await Task.detached { Controller.onlyFolder(named: title, listing: listed) }.value
        }
        if trusted, let window = axWindow(pid: win.pid, frame: win.frame, id: win.id) {
            var value: CFTypeRef?
            if AXUIElementCopyAttributeValue(window, kAXDocumentAttribute as CFString, &value) == .success,
               let text = value as? String, let found = URL(string: text)?.path ?? Optional(text), found.hasPrefix("/") {
                return found
            }
        }
        // WPS says "[只读]" in front of a file it opened read-only; the name of the file is what's after it.
        let title = currentTitle(id: win.id).replacingOccurrences(of: "[只读]", with: "")
        guard !title.isEmpty, title.contains(".") else { return nil }
        // A browser tab named after a website gets here too; lsof can take a while and the goo must keep moving.
        let pid = win.pid
        return await Task.detached { Controller.openFile(of: pid, named: title) }.value
    }

    /// What a Finder window lists, and which of that the owner has selected; the sidebar is the outline before it. Asked of Accessibility: it needs no permission beyond that and never disturbs them.
    static func finderRows(_ win: Win, _ window: AXUIElement?) -> [(name: String, selected: Bool)] {
        guard let window else { return [] }
        func value(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
            var found: CFTypeRef?
            return AXUIElementCopyAttributeValue(element, name as CFString, &found) == .success ? found : nil
        }
        func children(_ element: AXUIElement) -> [AXUIElement] { value(element, kAXChildrenAttribute) as? [AXUIElement] ?? [] }
        func name(of element: AXUIElement, _ depth: Int = 0) -> String? {
            if ["AXStaticText", "AXTextField"].contains(value(element, kAXRoleAttribute) as? String ?? ""), let text = value(element, kAXValueAttribute) as? String, !text.isEmpty { return text }
            guard depth < 4 else { return nil }
            return children(element).lazy.compactMap { name(of: $0, depth + 1) }.first
        }
        var content: AXUIElement?, visited = 0
        func walk(_ element: AXUIElement, _ depth: Int) {
            guard depth < 10, visited < 400 else { return }
            visited += 1
            if ["AXOutline", "AXTable", "AXList"].contains(value(element, kAXRoleAttribute) as? String ?? "") { content = element; return }
            children(element).forEach { walk($0, depth + 1) }
        }
        walk(window, 0)
        guard let content else { return [] }
        return children(content).prefix(400).compactMap { row in
            // Rows opened out under a folder are that folder's, not this one's.
            guard ["AXRow", "AXImage", "AXGroup"].contains(value(row, kAXRoleAttribute) as? String ?? ""), (value(row, "AXDisclosureLevel") as? Int ?? 0) == 0, let found = name(of: row) else { return nil }
            return (found, value(row, kAXSelectedAttribute) as? Bool ?? false)
        }
    }

    /// The folder behind a Finder window, and what is selected in it. Anything else has nothing to say here.
    @MainActor
    func about(_ win: Win) async -> [String: Any] {
        guard win.bundle == "com.apple.finder" else { return ["ok": true] }
        var result: [String: Any] = ["ok": true]
        if let folder = await documentPath(win) { result["folder"] = folder }
        result["selected"] = Controller.finderRows(win, axWindow(pid: win.pid, frame: win.frame, id: win.id)).filter(\.selected).map(\.name)
        return result
    }

    nonisolated static func onlyFolder(named quoted: String, listing listed: [String] = []) -> String? {
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/usr/bin/mdfind")
        task.arguments = ["kMDItemFSName == \"\(quoted)\" && kMDItemContentType == \"public.folder\""]
        let pipe = Pipe()
        task.standardOutput = pipe
        task.standardError = FileHandle.nullDevice
        guard (try? task.run()) != nil else { return nil }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        task.waitUntilExit()
        let found = String(decoding: data, as: UTF8.self).split(separator: "\n").map(String.init).filter { $0.hasPrefix("/") }
        if found.count < 2 { return found.first }
        // Several by that name: the one holding what the window lists (nearly: Finder can hide an extension). Nothing listed, or more than one fits, is no answer.
        guard !listed.isEmpty else { return nil }
        let some = listed.prefix(30)
        let fits = found.filter { path in some.filter { FileManager.default.fileExists(atPath: path + "/" + $0) }.count * 5 >= some.count * 4 }
        return fits.count == 1 ? fits[0] : nil
    }

    nonisolated static func openFile(of pid: pid_t, named title: String) -> String? {
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
        task.arguments = ["-p", "\(pid)", "-Fn"]
        let pipe = Pipe()
        task.standardOutput = pipe
        task.standardError = FileHandle.nullDevice
        guard (try? task.run()) != nil else { return nil }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        task.waitUntilExit()
        // lsof spells anything outside ASCII as \xHH.
        var bytes: [UInt8] = []
        var i = data.startIndex
        while i < data.endIndex {
            if data[i] == 0x5C, i + 3 < data.endIndex, data[i + 1] == 0x78,
               let value = UInt8(String(decoding: data[(i + 2)...(i + 3)], as: UTF8.self), radix: 16) {
                bytes.append(value)
                i += 4
            } else {
                bytes.append(data[i])
                i += 1
            }
        }
        let lines = String(decoding: bytes, as: UTF8.self).split(separator: "\n")
        return lines.first { $0.hasPrefix("n/") && $0.hasSuffix("/" + title) }.map { String($0.dropFirst()) }
    }

    // MARK: filling

    /// Reads what conversation a chat app shows right now: DingTalk through Accessibility, WeChat off a picture of its window.
    @MainActor
    func titles(_ win: Win) async -> [String: Any] {
        if win.bundle == dingTalkBundle {
            let name = DingTalk.openChat(pid: win.pid)
            return ["ok": name != nil, "lines": name.map { [$0] } ?? [], "others": []]
        }
        let edge = listEnds[win.id] ?? 0
        let found: HeaderCapture.Result?
        if win.isWeChat && isFront(win) {
            // The foreground observers can share recognition, never pixels
            // from before this check. A fresh frame is required for a paste.
            found = await headerCapture.read(windowID: win.id, width: win.frame.width, listEnd: edge,
                                             frontPID: win.pid, notBefore: CACurrentMediaTime())
        } else {
            found = await Controller.headerTitles(windowID: win.id, width: win.frame.width, previous: 0, listEnd: edge)
        }
        // The reader's second guesses too: the fill decides which chat is open the same way the panel follows it.
        if win.isWeChat, found == nil, await HeaderRecognition.shared.preparing {
            return ["ok": false, "readerLoading": true, "lines": [String](), "others": [String]()]
        }
        if win.isWeChat, found == nil, isFront(win),
           WeChatCaption.windowInfo(pid: win.pid, windowID: win.id, frame: win.frame)?.hidden == true {
            return ["ok": false, "pictureUnavailable": true, "lines": [String](), "others": [String]()]
        }
        return ["ok": found != nil, "lines": found?.lines ?? [], "others": found?.others ?? []]
    }

    /// The Python side can cancel or replace a hand-over while an OCR request is in flight.
    @MainActor
    private func fillCurrent(_ id: String) async -> Bool {
        guard !id.isEmpty, let base = url, base.host == "127.0.0.1", !Task.isCancelled,
              var parts = URLComponents(url: base, resolvingAgainstBaseURL: false) else { return false }
        parts.path = "/native/current"
        guard let endpoint = parts.url else { return false }
        var request = URLRequest(url: endpoint, timeoutInterval: 1)
        request.httpMethod = "POST"
        request.httpBody = try? JSONSerialization.data(withJSONObject: ["id": id])
        guard let (bytes, response) = try? await Hands.localSession.data(for: request),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let answer = try? JSONSerialization.jsonObject(with: bytes) as? [String: Any] else { return false }
        return answer["ok"] as? Bool == true
    }

    /// Two detached chats can both be fully visible. The app being in front
    /// doesn't mean the owner has returned to the one awaiting a hand-over.
    @MainActor
    private func waitingOnSibling(_ win: Win) -> [String: Any]? {
        guard win.isWeChat, isFront(win) else { return nil }
        var focus: CFTypeRef?, id: CGWindowID = 0
        if trusted, AXUIElementCopyAttributeValue(AXUIElementCreateApplication(win.pid), kAXFocusedWindowAttribute as CFString, &focus) == .success,
           let focus, CFGetTypeID(focus) == AXUIElementGetTypeID() {
            _ = _AXUIElementGetWindow(focus as! AXUIElement, &id)
        }
        func firstWindow() -> Int? {
            let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]
            let first = list?.first {
                $0[kCGWindowOwnerPID as String] as? Int == Int(win.pid) && $0[kCGWindowLayer as String] as? Int == 0
            }
            return first?[kCGWindowNumber as String] as? Int
        }
        guard !WeChatDraft.ownsFocus(window: win.id, focused: id > 0 ? Int(id) : nil, first: firstWindow()) else { return nil }
        var wait = waitForFront(win)
        wait["why"] = "sibling"
        wait["attempted"] = false
        wait["error"] = "当前在另一个微信窗口，等原窗口回到前台。"
        return wait
    }

    /// Only idle times, never key values or pointer coordinates. Hardware events
    /// distinguish the owner's actions from the single click made by this hand.
    @MainActor
    private func weChatInput() -> WeChatInput {
        let actions: [CGEventType] = [.leftMouseDown, .leftMouseDragged, .rightMouseDown, .rightMouseDragged,
                                     .otherMouseDown, .otherMouseDragged, .scrollWheel, .keyDown, .flagsChanged]
        let actionAge = actions.map { CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: $0) }.min() ?? 0
        let held = NSEvent.pressedMouseButtons != 0 ||
            !NSEvent.modifierFlags.intersection([.command, .control, .option, .shift]).isEmpty
        return WeChatInput(motionAge: CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: .mouseMoved),
                           actionAge: actionAge, held: held)
    }

    /// Real clicks and keys cannot be addressed to a window. Check the original window,
    /// not merely its app. A sibling, a sheet or an intervening owner gesture stops the hand.
    @MainActor
    private func chatReady(_ win: Win, at spot: CGPoint, since began: CFTimeInterval, focused: Bool) -> Bool {
        // Before the click (`focused` false) the panel may still hold the keyboard: the real click into WeChat's input hands it
        // over. From then on (`focused`) it must not be.
        guard !Task.isCancelled, trusted, !cardsShown, !focused || !side.isKeyWindow, isFront(win),
              let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]],
              let index = list.firstIndex(where: { $0[kCGWindowNumber as String] as? Int == win.id }),
              list[index][kCGWindowOwnerPID as String] as? Int == Int(win.pid),
              let bounds = list[index][kCGWindowBounds as String] as? NSDictionary,
              CGRect(dictionaryRepresentation: bounds) == win.frame else { return false }
        for info in list.prefix(index) {
            guard let raw = info[kCGWindowBounds as String] as? NSDictionary, let frame = CGRect(dictionaryRepresentation: raw),
                  let pid = info[kCGWindowOwnerPID as String] as? Int, pid != ProcessInfo.processInfo.processIdentifier else { continue }
            if pid == Int(win.pid) && frame.intersects(win.frame) { return false }
            guard frame.contains(spot) else { continue }
            guard let primary = NSScreen.screens.first, let owner = pid_t(exactly: pid) else { return false }
            let point = NSPoint(x: spot.x, y: primary.frame.maxY - spot.y)
            let displaySized = NSScreen.screens.contains { screen in
                let rect = screen.frame
                return rect.contains(point) && frame == CGRect(x: rect.minX, y: primary.frame.maxY - rect.maxY,
                                                             width: rect.width, height: rect.height)
            }
            guard WeChatDraft.passThroughDock(bundle: NSRunningApplication(processIdentifier: owner)?.bundleIdentifier,
                    layer: info[kCGWindowLayer as String] as? Int, displaySized: displaySized,
                    hit: NSWindow.windowNumber(at: point, belowWindowWithWindowNumber: 0), target: win.id) else { return false }
        }
        let app = AXUIElementCreateApplication(win.pid)
        var window: CFTypeRef?, value: CFTypeRef?
        if AXUIElementCopyAttributeValue(app, kAXFocusedWindowAttribute as CFString, &window) == .success, let window {
            let focusedWindow = window as! AXUIElement
            var number: CGWindowID = 0
            guard _AXUIElementGetWindow(focusedWindow, &number) == .success, Int(number) == win.id else { return false }
            if AXUIElementCopyAttributeValue(focusedWindow, kAXModalAttribute as CFString, &value) == .success,
               value as? Bool == true { return false }
            if AXUIElementCopyAttributeValue(focusedWindow, kAXSubroleAttribute as CFString, &value) == .success,
               ["AXDialog", "AXSystemDialog"].contains(value as? String ?? "") { return false }
            if AXUIElementCopyAttributeValue(focusedWindow, kAXChildrenAttribute as CFString, &value) == .success,
               let children = value as? [AXUIElement], children.contains(where: { child in
                   var role: CFTypeRef?
                   return AXUIElementCopyAttributeValue(child, kAXRoleAttribute as CFString, &role) == .success && role as? String == "AXSheet"
               }) { return false }
        } else {
            // Some WeChat versions expose no focused AX window. Only an unambiguous
            // frontmost regular window of this app can stand in for it.
            if list.prefix(index).contains(where: { info in
                info[kCGWindowOwnerPID as String] as? Int == Int(win.pid) && info[kCGWindowLayer as String] as? Int == 0
            }) { return false }
        }
        if focused {
            // WeChat can expose just a custom view. Never accept a search box,
            // another known text field, or a focused button as the composer.
            let status = AXUIElementCopyAttributeValue(app, kAXFocusedUIElementAttribute as CFString, &value)
            if status == .success {
                guard let value, CFGetTypeID(value) == AXUIElementGetTypeID() else { return false }
                let field = value as! AXUIElement
                var role: CFTypeRef?, subrole: CFTypeRef?, owner: CGWindowID = 0
                if _AXUIElementGetWindow(field, &owner) == .success, owner != 0, Int(owner) != win.id { return false }
                AXUIElementCopyAttributeValue(field, kAXRoleAttribute as CFString, &role)
                AXUIElementCopyAttributeValue(field, kAXSubroleAttribute as CFString, &subrole)
                let name = role as? String ?? "AXUnknown"
                let text = name == "AXTextArea" || name == "AXTextField"
                guard WeChatDraft.editor(role: name, subrole: subrole as? String ?? "", box: text ? frame(of: field) : nil,
                                         in: win.frame, at: spot, selection: text ? selectionRange(field) : nil) else { return false }
            } else if status != .attributeUnsupported && status != .noValue { return false }
        } else if let hit = element(at: spot, in: win) {
            if AXUIElementCopyAttributeValue(hit, kAXRoleAttribute as CFString, &value) == .success,
               ["AXButton", "AXLink", "AXMenuItem", "AXSearchField", "AXSecureTextField"].contains(value as? String ?? "") { return false }
            if AXUIElementCopyAttributeValue(hit, kAXSubroleAttribute as CFString, &value) == .success,
               ["AXSearchField", "AXSecureTextField"].contains(value as? String ?? "") { return false }
        }
        return isFront(win) && !weChatInput().interrupted(elapsed: CACurrentMediaTime() - began)
    }

    /// On builds exposing a text editor, its own attachment objects can still
    /// name files scrolled out of view. Never crawl the message list or a dialog.
    @MainActor
    private func composer(_ win: Win, at spot: CGPoint, files: [String]) -> (area: CGRect, lines: [String], empty: Bool)? {
        func attribute(_ node: AXUIElement, _ name: String) -> CFTypeRef? {
            var value: CFTypeRef?
            return AXUIElementCopyAttributeValue(node, name as CFString, &value) == .success ? value : nil
        }
        let app = AXUIElementCreateApplication(win.pid)
        guard let focus = attribute(app, kAXFocusedUIElementAttribute), CFGetTypeID(focus) == AXUIElementGetTypeID() else { return nil }
        let field = focus as! AXUIElement
        let selection = selectionRange(field)
        guard let role = attribute(field, kAXRoleAttribute) as? String, ["AXTextArea", "AXTextField"].contains(role),
              let box = frame(of: field), WeChatDraft.editor(role: role, subrole: attribute(field, kAXSubroleAttribute) as? String ?? "",
                                                           box: box, in: win.frame, at: spot, selection: selection) else { return nil }
        let value = attribute(field, kAXValueAttribute) as? String
        let empty = value == "" && selection?.location == 0 && attribute(field, kAXNumberOfCharactersAttribute) as? Int == 0
        let text = (value ?? "").replacingOccurrences(of: "\u{fffc}", with: "")
        var rows = text.components(separatedBy: .newlines).filter { !$0.isEmpty }
        if !files.isEmpty {
            for child in (attribute(field, kAXChildrenAttribute) as? [AXUIElement] ?? []).prefix(64) {
                if let url = attribute(child, kAXURLAttribute) as? URL, url.isFileURL, files.contains(url.path) {
                    rows.append(url.lastPathComponent)
                } else if let title = attribute(child, kAXTitleAttribute) as? String, !title.isEmpty {
                    rows.append(title)
                }
            }
        }
        return (box.offsetBy(dx: -win.frame.minX, dy: -win.frame.minY), rows, empty)
    }

    @MainActor
    private func fillChat(_ win: Win, draft initial: WeChatDraft, commandID: String,
                          panelStarted: CFTimeInterval? = nil) async -> [String: Any] {
        var draft = initial
        let frame = win.frame, edge = listEnds[win.id] ?? 0
        guard let spot = WeChatDraft.spot(in: frame, listEnd: edge),
              !draft.proof.isEmpty, !SendGuard.weChatSendCorner(true, x: spot.x - frame.minX, y: spot.y - frame.minY,
                                                               width: frame.width, height: frame.height) else {
            return ["ok": false, "stage": "window", "attempted": false, "targetChanged": true,
                    "error": "未确认微信输入区域，未粘贴。请展开聊天窗口。"]
        }
        guard (!draft.files.isEmpty || !draft.text.isEmpty),
              Set(draft.filenames).count == draft.files.count,
              draft.files.allSatisfy({ $0.hasPrefix("/") && FileManager.default.isReadableFile(atPath: $0) }) else {
            return ["ok": false, "stage": "payload", "attempted": false, "error": "内容为空、文件重复或不可读，未粘贴。"]
        }
        let began = panelStarted ?? CACurrentMediaTime()
        var clicked = false, usedFocus = false
        func receipt(verified: Bool = false, targetChanged: Bool = false) -> [String: Any] {
            var result = draft.result(verified: verified, targetChanged: targetChanged)
            if clicked || usedFocus { result["editorPath"] = clicked ? "clicked" : "focused" }
            return result
        }
        func ready(_ focused: Bool) -> Bool { chatReady(win, at: spot, since: began, focused: focused) }
        func freshPress() -> Bool {
            panelStarted == nil || draft.filesAttempted || draft.textAttempted ||
                WeChatInput.acceptsPress(age: CACurrentMediaTime() - began)
        }
        func sameChat() async -> Bool {
            guard isFront(win), let header = await headerCapture.read(windowID: win.id, width: frame.width, listEnd: edge,
                                                frontPID: win.pid, notBefore: CACurrentMediaTime()) else { return false }
            return WeChatDraft.sameHeader(initial.proof, header.lines)
        }
        // Prefer the focused editor. Older clients expose only a custom view.
        // Never send its pixels, previous draft or filenames back to the model.
        let fallback = CGRect(x: edge, y: frame.height - 200, width: frame.width - edge, height: 152)
        func editor(blank: Bool = false) async -> [String]? {
            guard ready(true) else { return nil }
            let field = composer(win, at: spot, files: draft.files)
            // Empty pixels can cost a full stream timeout. An empty value,
            // empty selection and zero character count already establish it.
            if blank, draft.files.isEmpty, field?.empty == true { return [] }
            if let lines = field?.lines, !lines.isEmpty,
               (draft.files.isEmpty || Set(draft.filenames).isSubset(of: lines) || (blank && draft.alreadyPresent(in: lines))) {
                return lines
            }
            let area = field?.area ?? fallback
            guard let image = await Hands.capture(windowID: win.id, size: frame.size, scale: 2, source: area),
                  blank || !Hands.flat(image) else { return nil }
            let useCPU = await HeaderRecognition.shared.loading
            let lines = await Task.detached { Hands.recognize(image, size: area.size, preferCPU: useCPU).map(\.text) }.value
            guard !lines.contains(where: { ["确认发送", "取消", "发送给", "选择联系人", "Cancel", "Send", "发送"].contains($0) }) else { return nil }
            return lines
        }

        func stopped(_ stage: String, _ message: String) -> [String: Any] {
            var reply = receipt(targetChanged: true)
            reply["clicked"] = clicked
            reply["stage"] = stage
            if !draft.textAttempted && !draft.filesAttempted { reply["error"] = message }
            return reply
        }
        // A physical gesture invalidates this request. Only passive hover before
        // the first click can be retried. A second focus click is never safe.
        func interrupted() -> [String: Any]? {
            guard weChatInput().interrupted(elapsed: CACurrentMediaTime() - began) else { return nil }
            return stopped("interrupted", "检测到新的操作，未粘贴。请确认聊天后再试。")
        }
        guard await sameChat() else { return stopped("header", "没能再次确认微信对话，未粘贴。请核对聊天对象。") }
        guard ready(false) else { return interrupted() ?? stopped("window", "微信窗口未就绪或被遮挡，未粘贴。请检查弹窗。") }
        guard await fillCurrent(commandID) else { return stopped("header", "原任务或微信对话已变化，未粘贴。") }
        guard ready(false) else { return interrupted() ?? stopped("window", "微信窗口状态变化，未粘贴。") }
        // If the real composer already owns the keyboard, keep the pointer and cursor in place.
        // A custom view, a search box or a selection is not a proven insertion point.
        let focusedEditor = ready(true) && composer(win, at: spot, files: []) != nil && hasInsertionPoint(win)
        usedFocus = focusedEditor
        if !focusedEditor {
            if !freshPress() {
                return stopped("cancelled", "这次填入已过期，未粘贴。")
            }
            guard ready(false) else { return interrupted() ?? stopped("window", "微信窗口状态变化，未粘贴。") }
            guard weChatInput().canClick(elapsed: CACurrentMediaTime() - began) else {
                if let stop = interrupted() { return stop }
                var waiting = waitForFront(win)
                waiting["why"] = "hand_moving"
                waiting["attempted"] = false
                return waiting
            }
            let home = cursor()
            clicked = true
            click(at: spot, composer: true)
            if hypot(cursor().x - spot.x, cursor().y - spot.y) <= 6 { CGWarpMouseCursorPosition(home) }
        }
        // One click only. Allow focus to leave the panel without a second click or paste.
        var snapshot: [String]?
        for delay: UInt64 in [focusedEditor ? 0 : 150_000_000, 140_000_000, 280_000_000, 380_000_000] {
            do { try await Task.sleep(nanoseconds: delay) } catch { return stopped("cancelled", "这次填入已取消。") }
            guard isFront(win), !cardsShown, !Task.isCancelled else { break }
            if ready(true) {
                snapshot = await editor(blank: true)
                break  // an ambiguous editor or confirmation dialog is not a slow focus transfer
            }
            // Focus can briefly be between the panel and the editor. Wait
            // only while the original target is still safe, never click twice.
            guard side.isKeyWindow || ready(false) else { break }
        }
        guard let before = snapshot else { return interrupted() ?? stopped("editor", "未确认微信输入框，未粘贴。请点一下输入框再试。") }
        guard !draft.alreadyPresent(in: before) else {
            return ["ok": false, "stage": "duplicate", "error": "输入框里已有相同内容，未重复粘贴或发送。"]
        }
        var withFiles: [String]?
        // Never mix types on the pasteboard. Paste every URL together, and only then
        // paste the message if every filename was actually seen in this same editor.
        for files in [true, false] {
            if files ? draft.files.isEmpty : draft.text.isEmpty { continue }
            guard await sameChat() else { return stopped("header", "微信对话核对不一致，未粘贴。") }
            guard ready(true) else { return interrupted() ?? stopped("focus", "微信输入框已失去焦点，未粘贴。") }
            guard await fillCurrent(commandID) else { return stopped("header", "原任务或微信对话已变化，未粘贴。") }
            guard freshPress() else { return stopped("cancelled", "这次填入已过期，未粘贴。") }
            let checked = CACurrentMediaTime()
            guard await paste(files ? "" : draft.text, files: files ? draft.files : [], whileSafe: {
                ready(true) && freshPress() && CACurrentMediaTime() - checked < 1
            }) else {
                if let stop = interrupted() { return stop }
                if !freshPress() { return stopped("cancelled", "这次填入已过期，未粘贴。") }
                if !ready(true) { return stopped("focus", "微信输入框已失去焦点，未粘贴。") }
                return stopped("clipboard", "剪贴板刚有变化，未粘贴。请核对后再试。")
            }
            if files { draft.filesAttempted = true } else { draft.textAttempted = true }
            // Large attachments render asynchronously. Re-read only; never paste again.
            var verified: [String]?
            for delay: UInt64 in [0, 320_000_000, 700_000_000] {
                if delay > 0 { try? await Task.sleep(nanoseconds: delay) }
                guard ready(true) else { return interrupted() ?? stopped("focus", "微信输入框已失去焦点。") }
                if let after = await editor(), draft.verified(before: before, after: after, withFiles: withFiles) {
                    verified = after
                    break
                }
            }
            guard let verified else { return receipt() }
            guard await sameChat() else { return stopped("header", "微信对话已变化。") }
            guard ready(true) else { return interrupted() ?? stopped("focus", "微信输入框已失去焦点。") }
            if files { withFiles = verified }
        }
        return receipt(verified: true)
    }

    /// Never overwrite selected text on the fast path.
    @MainActor
    private func hasInsertionPoint(_ win: Win) -> Bool {
        var focus: CFTypeRef?
        guard AXUIElementCopyAttributeValue(AXUIElementCreateApplication(win.pid), kAXFocusedUIElementAttribute as CFString, &focus) == .success,
              let focus, CFGetTypeID(focus) == AXUIElementGetTypeID(),
              let range = selectionRange(focus as! AXUIElement) else { return false }
        return range.length == 0 && range.location >= 0
    }

    private func selectionRange(_ field: AXUIElement) -> CFRange? {
        var selection: CFTypeRef?, range = CFRange()
        guard AXUIElementCopyAttributeValue(field, kAXSelectedTextRangeAttribute as CFString, &selection) == .success,
              let selection, CFGetTypeID(selection) == AXValueGetTypeID(),
              AXValueGetValue(selection as! AXValue, .cfRange, &range) else { return nil }
        return range
    }

    /// Into the window's input, the cursor left there; nothing is sent.
    @MainActor
    func fill(_ win: Win, text: String, files: [String], proof: [String], commandID: String,
              panelStarted: CFTimeInterval? = nil) async -> [String: Any] {
        guard trusted else { return ["ok": false, "stage": "permission", "attempted": false, "error": "没有辅助功能权限，填不进去"] }
        guard !blockedOwners.contains(win.app) else { return ["ok": false, "error": "这个应用不能操作"] }
        // A paste into a terminal can run what is pasted; these tools go step by step through operate_window, where the owner approves each one.
        guard !askFirstBundles.contains(win.bundle) else { return ["ok": false, "refused": true, "error": "\(win.app) 里不直接填，要用 operate_window 一步步来，用户 会逐步批准"] }
        let here = win.id == target?.id
        if here {
            goo.state = "working"
            enchant.setMood("working")
        } else {
            flash(win)
        }
        defer { web.evaluateJavaScript("gooState = ''") }
        let frame = win.frame
        let spot = CGPoint(x: frame.maxX - 200, y: frame.maxY - 76)
        // The limb gets there first; then the words land.
        if here {
            goo.reachGoal = win.isWeChat ? V(spot.x, spot.y) : V(frame.maxX - 60, frame.maxY - 70)
            goo.armArrived = false
        }
        if isPasswordField(of: win) {
            goo.reachGoal = nil
            return ["ok": false, "refused": true, "error": "这是密码框，密码由用户自己输入"]
        }
        if !win.isWeChat, typingInto[win.id] == nil, let role = focusedRole(win.pid), !["AXTextArea", "AXTextField", "AXComboBox", "AXWebArea", "AXGroup", "AXScrollArea", "AXSearchField"].contains(role) {
            goo.reachGoal = nil
            if here { goo.fumble() }
            return ["ok": false, "error": "这个窗口的光标不在输入框里，先点一下输入框"]
        }
        if panelStarted == nil { await letTheOwnerFinishTyping(in: win) }
        var receipt: [String: Any]?
        var inserted = false
        if !win.isWeChat, files.isEmpty { inserted = await insertBehindTheOwner(text, in: win) }
        // Nothing but the page itself has the keyboard: the words would go nowhere, in front or not, and saying they went in is the one thing this must not do.
        if !inserted, !win.isWeChat, files.isEmpty, typingInto[win.id] == nil, [nil, "AXWebArea"].contains(focusedRole(win.pid)) {
            goo.reachGoal = nil
            if here { goo.fumble() }
            return ["ok": false, "error": "这个窗口的光标不在输入框里，没有填。先用 operate_window 点一下输入框，再填一次"]
        }
        if !inserted {
            if let panelStarted {
                // A tap on the panel is a one-time request. Unlike a background
                // task, it need not wait for a full second without any hover.
                guard here, win.isWeChat, isFront(win), !coveredByItsOwn(win) else {
                    goo.reachGoal = nil
                    var waiting = waitForFront(win)
                    waiting["attempted"] = false
                    return waiting
                }
                guard !weChatInput().interrupted(elapsed: CACurrentMediaTime() - panelStarted) else {
                    goo.reachGoal = nil
                    return ["ok": false, "stage": "interrupted", "attempted": false,
                            "error": "检测到新的操作，未粘贴。请确认聊天后再试。"]
                }
            } else if await !ownerSettles(on: win) {
                goo.reachGoal = nil
                return waitForFront(win)
            }
            if let wait = waitingOnSibling(win) {
                goo.reachGoal = nil
                return wait
            }
            await withRealPointer(restoreCursor: !win.isWeChat) {
                if win.isWeChat {
                    let draft = WeChatDraft(proof: proof, files: files, text: text)
                    receipt = await fillChat(win, draft: draft, commandID: commandID, panelStarted: panelStarted)
                } else {
                    try? await Task.sleep(nanoseconds: 260_000_000)
                    if await !paste(text, files: files) { receipt = ["ok": false, "error": "无法写入剪贴板，未粘贴。"] }
                }
            }
            if let receipt, receipt["ok"] as? Bool != true {
                goo.reachGoal = nil
                if here { goo.fumble() }
                return receipt
            }
        }
        if here {
            goo.spray(at: goo.reachGoal ?? goo.c, 4, speed: 90, along: V(0, 1))
            goo.reachGoal = nil
            goo.celebrate()
        }
        return receipt ?? ["ok": true, "message": "已填入，没有发送，等 用户 自己发。"]
    }

    func focusedRole(_ pid: pid_t) -> String? {
        let app = AXUIElementCreateApplication(pid)
        var focused: CFTypeRef?
        guard AXUIElementCopyAttributeValue(app, kAXFocusedUIElementAttribute as CFString, &focused) == .success, let element = focused else { return nil }
        var role: CFTypeRef?
        // swiftlint:disable:next force_cast
        guard AXUIElementCopyAttributeValue(element as! AXUIElement, kAXRoleAttribute as CFString, &role) == .success else { return nil }
        return role as? String
    }

    // MARK: pointing

    @MainActor
    func point(_ win: Win, at text: String) async -> [String: Any] {
        let want = Hands.normalize(text)
        guard !want.isEmpty else { return ["ok": false, "error": "没有要找的文字"] }
        guard CGPreflightScreenCaptureAccess() else { return ["ok": false, "error": "没有屏幕录制权限，看不到窗口"] }
        let size = win.frame.size
        func onThePicture() async -> [(text: String, box: CGRect)] {
            guard let image = await Hands.captureLive(win, scale: 2) else { return [] }
            return await Task.detached { Hands.recognize(image, size: size) }.value
        }
        var lines = await onThePicture()
        var box = Hands.place(of: text, in: lines)
        // Not on the picture: a page knows the words it holds further down, and can bring them into view without touching the owner's pointer.
        var heldBack = false
        if box == nil, trusted, let window = axWindow(pid: win.pid, frame: win.frame, id: win.id) {
            await askForAccessibleContent(win)
            let origin = win.frame.origin
            var inPage = await Task.detached(operation: { Controller.wordsInPage(text, under: window) }).value
            // Asked for the first time, Chrome hands over the page's frame before its words.
            if drawsLikeChrome(win.pid) {
                for _ in 0..<4 where inPage == nil {
                    try? await Task.sleep(nanoseconds: 500_000_000)
                    inPage = await Task.detached(operation: { Controller.wordsInPage(text, under: window) }).value
                }
            }
            if let found = inPage {
                let view = found.page ?? CGRect(origin: origin, size: size)
                let shown = { (place: CGRect) in place.height >= 1 && view.contains(CGPoint(x: place.midX, y: place.midY)) }
                // A run taller than the page comes up a stretch at a time: asking again goes further, and so does scrolling.
                for _ in 0..<10 where !shown(Controller.bounds(of: found)) {
                    AXUIElementPerformAction(found.element, "AXScrollToVisible" as CFString)
                    try? await Task.sleep(nanoseconds: 350_000_000)
                    let now = Controller.bounds(of: found)
                    if shown(now) { break }
                    _ = await scrollBehindTheOwner(at: CGPoint(x: view.midX, y: view.midY), lines: now.midY > view.midY ? -10 : 10, in: win)
                    try? await Task.sleep(nanoseconds: 250_000_000)
                }
                let place = Controller.bounds(of: found)
                if shown(place) {
                    lines = await onThePicture()
                    box = found.exact ? place.offsetBy(dx: -origin.x, dy: -origin.y) : Hands.place(of: text, in: lines) ?? place.offsetBy(dx: -origin.x, dy: -origin.y)
                } else {
                    heldBack = true
                }
            }
        }
        if heldBack { return ["ok": false, "error": "页面里有这段字，但滚不到它那里，没有标。用文字告诉 用户 它在页面的哪一部分"] }
        // The model read this off the same picture and may have put a misread character right.
        box = box ?? Hands.place(of: text, in: lines, forgiving: true)
        guard let box else {
            if lines.isEmpty { return ["ok": false, "error": "这个窗口现在截不到，没有标"] }
            let near = Hands.nearest(to: want, in: lines).map { "“\($0)”" }.joined(separator: "、")
            return ["ok": false, "error": "这段字不在这个窗口里，没有标" + (near.isEmpty ? "。" : "。最接近的是 \(near)，要标的是其中一句就照原样再标一次；都不是就") + "用文字告诉 用户 在哪"]
        }
        let rect = box.offsetBy(dx: win.frame.minX, dy: win.frame.minY)
        guard win.id == target?.id else {
            flash(win)
            inkFlash.tap(at: CGPoint(x: rect.midX, y: rect.midY), over: win)
            return ["ok": true, "seen": isFront(win), "at": [box.minX, box.minY, box.width, box.height]]
        }
        enchant.circle(rect)
        goo.reachGoal = V(rect.maxX + 14, rect.midY)
        goo.armArrived = false
        DispatchQueue.main.asyncAfter(deadline: .now() + 4.5) { [weak self] in self?.goo.reachGoal = nil }
        return ["ok": true, "seen": isFront(win), "at": [box.minX, box.minY, box.width, box.height]]
    }

    /// The first run of a page's text holding these words, wherever on the page it is. A page splits a sentence at every link and bold word, so a few runs in a row count as one.
    nonisolated static func wordsInPage(_ text: String, under window: AXUIElement) -> (element: AXUIElement, location: Int, length: Int, exact: Bool, page: CGRect?)? {
        func value(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
            var found: CFTypeRef?
            return AXUIElementCopyAttributeValue(element, name as CFString, &found) == .success ? found : nil
        }
        let want = Hands.normalize(text)
        var runs: [(element: AXUIElement, raw: String, plain: String)] = [], visited = 0, page: CGRect?
        func walk(_ element: AXUIElement, _ depth: Int) {
            guard depth < 40, visited < 6000 else { return }
            visited += 1
            let role = value(element, kAXRoleAttribute) as? String
            if role == "AXWebArea", page == nil {
                var at = CGPoint.zero, dimension = CGSize.zero
                if let position = value(element, kAXPositionAttribute), let extent = value(element, kAXSizeAttribute) {
                    AXValueGetValue(position as! AXValue, .cgPoint, &at)
                    AXValueGetValue(extent as! AXValue, .cgSize, &dimension)
                    page = CGRect(origin: at, size: dimension)
                }
            }
            if role == "AXStaticText", let raw = value(element, kAXValueAttribute) as? String {
                let plain = Hands.normalize(raw)
                if !plain.isEmpty { runs.append((element, raw, plain)) }
            }
            (value(element, kAXChildrenAttribute) as? [AXUIElement] ?? []).forEach { walk($0, depth + 1) }
        }
        walk(window, 0)
        for end in runs.indices {
            var joined = ""
            for start in stride(from: end, through: max(0, end - 7), by: -1) {
                joined = runs[start].plain + joined
                guard joined.contains(want) else { continue }
                let run = runs[start]
                // Asked of the words themselves where the text says them just so: nothing narrower to go on otherwise than the whole run.
                if start == end, let range = run.raw.range(of: text, options: .caseInsensitive) {
                    return (run.element, run.raw.utf16.distance(from: run.raw.startIndex, to: range.lowerBound), text.utf16.count, true, page)
                }
                return (run.element, 0, run.raw.utf16.count, false, page)
            }
        }
        return nil
    }

    /// Where these characters really are. A run's own frame won't say: Chrome cuts it down to what shows of it, so a long paragraph with its first lines on screen
    /// looks on screen whatever part of it is meant, and what is out of view lies flat against the page's edge.
    nonisolated static func bounds(of found: (element: AXUIElement, location: Int, length: Int, exact: Bool, page: CGRect?)) -> CGRect {
        var range = CFRange(location: found.location, length: found.length), answer: CFTypeRef?, box = CGRect.zero
        if let asked = AXValueCreate(.cfRange, &range),
           AXUIElementCopyParameterizedAttributeValue(found.element, kAXBoundsForRangeParameterizedAttribute as CFString, asked, &answer) == .success, let answer {
            AXValueGetValue(answer as! AXValue, .cgRect, &box)
            if box.height >= 1 { return box }
        }
        var position: CFTypeRef?, extent: CFTypeRef?
        var at = CGPoint.zero, dimension = CGSize.zero
        guard AXUIElementCopyAttributeValue(found.element, kAXPositionAttribute as CFString, &position) == .success,
              AXUIElementCopyAttributeValue(found.element, kAXSizeAttribute as CFString, &extent) == .success else { return .zero }
        AXValueGetValue(position as! AXValue, .cgPoint, &at)
        AXValueGetValue(extent as! AXValue, .cgSize, &dimension)
        return CGRect(origin: at, size: dimension)
    }

    // MARK: documents

    /// Runs AppleScript with osascript, so a hung app can't freeze the goo. The server has checked what it talks to.
    /// The first script to an app blocks while the system asks the owner for permission.
    /// Checking first lets the permission prompt appear while the job gets an immediate response.
    func script(_ source: String, to bundle: String? = nil, within limit: Double = 80) async -> [String: Any] {
        await Task.detached { () -> [String: Any] in
            if let bundle {
                switch Controller.mayControl(bundle, asking: false) {
                case OSStatus(errAEEventWouldRequireUserConsent):
                    Controller.askToControl(bundle)
                    return ["ok": false, "consent": true, "error": "系统正在问能不能让 TAKO 控制这个应用，点了允许才行"]
                case OSStatus(errAEEventNotPermitted):
                    return ["ok": false, "denied": true, "error": "系统设置里没允许 TAKO 控制这个应用（隐私与安全性 › 自动化）"]
                default: break
                }
            }
            let task = Process()
            task.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
            // A file handed to a page goes in pieces of about 2 MB, more than one argument may hold: those come in on standard input.
            let large = source.utf8.count > 100_000
            task.arguments = large ? [] : ["-e", source]
            let out = Pipe(), err = Pipe(), input = Pipe()
            task.standardOutput = out
            task.standardError = err
            if large { task.standardInput = input }
            guard (try? task.run()) != nil else { return ["ok": false, "error": "osascript 启动失败"] }
            if large {
                input.fileHandleForWriting.write(Data(source.utf8))
                try? input.fileHandleForWriting.close()
            }
            let killer = DispatchWorkItem { task.terminate() }
            DispatchQueue.global().asyncAfter(deadline: .now() + limit, execute: killer)
            let output = out.fileHandleForReading.readDataToEndOfFile(), problem = err.fileHandleForReading.readDataToEndOfFile()
            task.waitUntilExit()
            killer.cancel()
            if task.terminationStatus == 0 { return ["ok": true, "output": String(decoding: output, as: UTF8.self)] }
            return ["ok": false, "error": String(decoding: problem, as: UTF8.self)]
        }.value
    }

    /// The system's file chooser over a browser window (an upload button was clicked) can't be worked behind the owner's back, and
    /// Tako hands the page its files another way. It is closed with its own Cancel button, so nothing is chosen.
    @MainActor
    func closeFileChooser(_ win: Win) -> [String: Any] {
        func attribute(_ e: AXUIElement, _ name: String) -> CFTypeRef? { var v: CFTypeRef?; return AXUIElementCopyAttributeValue(e, name as CFString, &v) == .success ? v : nil }
        func children(_ e: AXUIElement) -> [AXUIElement] { attribute(e, kAXChildrenAttribute) as? [AXUIElement] ?? [] }
        let choose = ["打开", "Open", "选取", "Choose", "上传", "Upload", "选择", "Select"]
        // A chooser: a sheet or dialog with a Cancel button and one to open what is chosen. Nothing else on the window is touched.
        func isChooser(_ e: AXUIElement) -> AXUIElement? {
            guard let cancel = attribute(e, kAXCancelButtonAttribute) else { return nil }
            var queue = children(e), looked = 0
            while !queue.isEmpty, looked < 400 {
                let next = queue.removeFirst()
                looked += 1
                if (attribute(next, kAXRoleAttribute) as? String) == kAXButtonRole, let title = attribute(next, kAXTitleAttribute) as? String, choose.contains(title) {
                    return (cancel as! AXUIElement)  // swiftlint:disable:this force_cast
                }
                queue += children(next)
            }
            return nil
        }
        var found: [AXUIElement] = []
        if let window = axWindow(pid: win.pid, frame: win.frame, id: win.id) {
            found += children(window).filter { (attribute($0, kAXRoleAttribute) as? String) == "AXSheet" }
        }
        found += (attribute(AXUIElementCreateApplication(win.pid), kAXWindowsAttribute) as? [AXUIElement] ?? []).filter {
            (attribute($0, kAXSubroleAttribute) as? String) == "AXDialog" && ["打开", "Open"].contains(attribute($0, kAXTitleAttribute) as? String ?? "")
        }
        var closed = 0
        for chooser in found {
            if let cancel = isChooser(chooser), AXUIElementPerformAction(cancel, kAXPressAction as CFString) == .success { closed += 1 }
        }
        if closed > 0 { log("closed \(closed) file chooser(s) on \(win.app)") }
        return ["ok": true, "closed": closed]
    }

    nonisolated static func mayControl(_ bundle: String, asking: Bool) -> OSStatus {
        var target = AEAddressDesc()
        let id = Array(bundle.utf8)
        guard AECreateDesc(DescType(typeApplicationBundleID), id, id.count, &target) == noErr else { return OSStatus(paramErr) }
        defer { AEDisposeDesc(&target) }
        return AEDeterminePermissionToAutomateTarget(&target, AEEventClass(typeWildCard), AEEventID(typeWildCard), asking)
    }

    nonisolated(unsafe) static var asking = Set<String>()
    static let askingLock = NSLock()
    /// Puts the system's question up once and waits for it off to the side; the next script finds the answer.
    nonisolated static func askToControl(_ bundle: String) {
        guard askingLock.withLock({ asking.insert(bundle).inserted }) else { return }
        DispatchQueue.global().async {
            _ = mayControl(bundle, asking: true)
            askingLock.withLock { _ = asking.remove(bundle) }
        }
    }

    /// Closes the document so its file can be replaced. Refuses unless the window shows exactly this document, saved.
    /// The app holding the file says which document it is and whether it has really gone: a title can't, with a copy of the same name in the next tab.
    @MainActor
    func closeDocument(_ path: String, onlyIfHeld: Bool = false) async -> [String: Any] {
        let name = URL(fileURLWithPath: path).lastPathComponent
        let holder = await Task.detached(operation: { Controller.holderOf(path) }).value
        if holder == nil && onlyIfHeld { return ["ok": true] }
        let holding = holder.flatMap { NSRunningApplication(processIdentifier: $0.pid) }
        func showing(_ title: String) -> Bool { title.contains(name) || name.hasPrefix(title + ".") }
        func window() -> Win? { openWindows().first { (holding == nil || $0.pid == holding?.processIdentifier) && showing($0.title) } }
        // A tab at the back can't be closed with a key: asking the app to open it brings that very tab up.
        if let appURL = holding?.bundleURL {
            let quietly = NSWorkspace.OpenConfiguration()
            quietly.activates = false
            NSWorkspace.shared.open([URL(fileURLWithPath: path)], withApplicationAt: appURL, configuration: quietly, completionHandler: nil)
            try? await Task.sleep(nanoseconds: 800_000_000)
            for _ in 0..<12 where window() == nil { try? await Task.sleep(nanoseconds: 250_000_000) }
        }
        guard let win = window() else {
            // Held open with no window showing it. Replacing it now would lose to its next save.
            if let holder { return ["ok": false, "error": "\(holder.name) 还开着 \(name)，先切到那个标签或关掉它，原文件没动"] }
            return ["ok": true]
        }
        let app = NSRunningApplication(processIdentifier: win.pid)?.bundleURL?.path
        if win.title.contains("*") || win.title.contains("未保存") || isEdited(win) { return ["ok": false, "error": "\(name) 有没保存的改动，先保存，原文件没动"] }
        guard keysLandIn(win) else { return waitForFront(win) }
        guard showing(currentTitle(id: win.id)) else { return ["ok": false, "error": "窗口换了内容，没有替换"] }
        press(13, flags: .maskCommand, to: win.pid)  // W
        for _ in 0..<40 {
            try? await Task.sleep(nanoseconds: 250_000_000)
            if holder != nil {
                if await Task.detached(operation: { Controller.holderOf(path) }).value == nil { return ["ok": true, "app": app ?? ""] }
            } else {
                let now = currentTitle(id: win.id)
                if !showing(now) || now.isEmpty { return ["ok": true, "app": app ?? ""] }
            }
        }
        // It may still go a moment from now: `closing` tells the other side to bring it back rather than leave the owner without their document.
        return ["ok": false, "closing": true, "app": app ?? "", "error": "\(name) 没能关上，可能在等你确认保存，原文件没动"]
    }

    /// The app holding a file open, if any. lsof can take seconds, so never on the main thread.
    nonisolated static func holderOf(_ path: String) -> (pid: pid_t, name: String)? {
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
        task.arguments = ["-F", "pc", "--", path]
        let pipe = Pipe()
        task.standardOutput = pipe
        task.standardError = FileHandle.nullDevice
        guard (try? task.run()) != nil else { return nil }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        task.waitUntilExit()
        let lines = String(decoding: data, as: UTF8.self).split(separator: "\n")
        guard let pid = lines.first(where: { $0.hasPrefix("p") }).flatMap({ pid_t($0.dropFirst()) }), let name = lines.first(where: { $0.hasPrefix("c") }) else { return nil }
        return (pid, String(name.dropFirst()))
    }

    func isEdited(_ win: Win) -> Bool {
        guard trusted, let window = axWindow(pid: win.pid, frame: win.frame, id: win.id) else { return false }
        var value: CFTypeRef?
        return AXUIElementCopyAttributeValue(window, "AXEdited" as CFString, &value) == .success && (value as? Bool) == true
    }

    func openDocument(_ path: String, in appPath: String?) -> [String: Any] {
        let file = URL(fileURLWithPath: path)
        if let appPath, !appPath.isEmpty {
            NSWorkspace.shared.open([file], withApplicationAt: URL(fileURLWithPath: appPath), configuration: NSWorkspace.OpenConfiguration())
        } else {
            NSWorkspace.shared.open(file)
        }
        return ["ok": true]
    }

    // MARK: the panel takes after the window

    func applySkin(_ skin: Skin) {
        goo.onDark = skin.dark
        barHeight = skin.barHeight
        let color: ([Int]) -> String = { "[\($0[0]),\($0[1]),\($0[2])]" }
        web.evaluateJavaScript("setSkin({paper:\(color(skin.paper)),bar:\(color(skin.bar)),dark:\(skin.dark),barHeight:\(Int(skin.barHeight)),corner:11})")
    }

    func sampleSkin() {
        guard sideOpen, !desktopPanel, let current = target, stuckOn else { return }
        let system = Skin(systemDark: NSApp.effectiveAppearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua)
        guard CGPreflightScreenCaptureAccess() else { applySkin(system); return }
        // A single top strip supplies both WeChat's title and its appearance.
        // Never take a second, full-chat screenshot just to colour the panel.
        if isWeChat {
            if let chatSkin, chatSkin.id == current.id, chatSkin.pid == pid {
                applySkin(chatSkin.skin ?? system)
            } else {
                applySkin(system)
            }
            return
        }
        if skinBusy { skinDirty = true; return }
        // Just resized for the panel: its picture may not have caught up yet.
        let settling = 0.5 - (CACurrentMediaTime() - ownMoveAt)
        if settling > 0 {
            DispatchQueue.main.asyncAfter(deadline: .now() + settling) { [weak self] in self?.sampleSkin() }
            return
        }
        skinBusy = true
        let id = current.id, size = current.frame.size
        Task.detached { [weak self] in
            let image = await Hands.capture(windowID: id, size: size, scale: 0.5)
            let skin = image.flatMap { Skin(image: $0, height: size.height) }
            await MainActor.run { [weak self] in
                guard let self else { return }
                self.skinBusy = false
                if self.skinDirty { self.skinDirty = false; self.sampleSkin(); return }
                guard self.sideOpen, !self.desktopPanel, self.target?.id == id, !self.isWeChat else { return }
                guard self.target?.frame.size == size else { self.sampleSkin(); return }
                self.applySkin(skin ?? system)
            }
        }
    }
}
