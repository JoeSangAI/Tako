// Reopen the real panel after switching contexts while hidden. The panel never
// comes on screen. Mouse events go directly to this WebView, never to the OS.
import AppKit
import WebKit

NSApplication.shared.setActivationPolicy(.prohibited)
let brain = URL(fileURLWithPath: "Sources/brain", isDirectory: true)
let page = try String(contentsOf: brain.appendingPathComponent("side.html"), encoding: .utf8)
let markdown = try String(contentsOf: brain.appendingPathComponent("vendor/markdown-it.min.js"), encoding: .utf8)
let html = page.replacingOccurrences(of: #"<script src="markdown-it.js?t=TOKEN"></script>"#,
    with: "<script>window.fetch = () => new Promise(() => {});\n" + markdown + "\n</script>")
let config = WKWebViewConfiguration()
config.websiteDataStore = .nonPersistent()
if #available(macOS 14, *) { config.preferences.inactiveSchedulingPolicy = .none }
let web = WKWebView(frame: CGRect(x: 0, y: 0, width: 740, height: 620), configuration: config)
let panel = NSPanel(contentRect: web.frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
panel.contentView = web
func wait(_ seconds: Double) { RunLoop.current.run(until: Date().addingTimeInterval(seconds)) }
@discardableResult func js(_ script: String) -> Any {
    var result: Any?
    web.evaluateJavaScript(script) { value, error in
        if let error { print(error); exit(1) }
        result = value ?? NSNull()
    }
    while result == nil { wait(0.01) }
    return result!
}
func check(_ expression: String) {
    if js(expression) as? Bool != true { print("Failed: " + expression); exit(1) }
}
func press(_ selector: String) {
    let xy = js("(() => { const r = document.querySelector('\(selector)').getBoundingClientRect(); return [r.x+r.width/2, r.y+r.height/2]; })()") as! [Double]
    let point = NSPoint(x: xy[0], y: web.bounds.height - xy[1])
    let target = web.hitTest(point) ?? web
    for type: NSEvent.EventType in [.leftMouseDown, .leftMouseUp] {
        let event = NSEvent.mouseEvent(with: type, location: point, modifierFlags: [],
            timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: panel.windowNumber,
            context: nil, eventNumber: 1, clickCount: 1, pressure: 1)!
        if type == .leftMouseDown { target.mouseDown(with: event) } else { target.mouseUp(with: event) }
        wait(0.05)
    }
}
web.loadHTMLString(html, baseURL: nil)
repeat { wait(0.02) } while web.isLoading
js("""
    const editor = $('say');
    const fits = () => editor.clientHeight >= editor.scrollHeight && editor.scrollTop === 0;
    changeContext(document.title);
    changeContext(editor.placeholder);
    setWidth(280);
    setOpen(true, {quiet:true});
""")
wait(0.42)
check("fits() && document.activeElement !== editor")
press(".compose")
check("document.activeElement === editor && fits()")
js("editor.value = editor.placeholder.repeat(10); editor.dispatchEvent(new Event('input'));")
check("fits()")
let narrow = js("editor.clientHeight") as! Int
js("editor.setSelectionRange(1,3); setWidth(712)")
for _ in 0..<80 {
    if js("editor.clientHeight < \(narrow) && fits()") as? Bool == true { break }
    wait(0.025)
}
check("fits() && editor.clientHeight < \(narrow) && editor.selectionStart === 1 && editor.selectionEnd === 3")
js("editor.blur(); setOpen(false)")
wait(0.3)
js("changeContext(document.title); changeContext(editor.placeholder); setWidth(280); setOpen(true)")
wait(0.42)
check("document.activeElement === editor && fits() && editor.clientHeight === \(narrow)")
js("editor.value = ''; editor.dispatchEvent(new Event('input')); editor.blur()")
check("document.activeElement !== editor")
press("#say")
check("document.activeElement === editor && fits()")

// The case from the panel: a Chinese candidate is active when a late
// header arrives. Return and Escape belong to the input method.
js("""
    const start = document.title, other = editor.placeholder;
    changeContext(start);
    const draftText = editor.placeholder;
    editor.value = draftText;
    editor.dispatchEvent(new Event('input'));
    editor.setSelectionRange(1, 2);
    editor.dispatchEvent(new CompositionEvent('compositionstart'));
    const candidateKey = key => editor.dispatchEvent(new KeyboardEvent('keydown', {key, bubbles:true, isComposing:true}));
    candidateKey('Escape');
""")
check("opened && editor.value === draftText")
js("""
    candidateKey('Enter');
    const current = {gen:1, key:start, chat:start, kind:'wechat', events:[]};
    const switched = {...current, gen:2, key:other, chat:other};
    show(current);
    for (let i=0; i<4; ++i) show(switched);
""")
check("opened && editor.value === draftText && activeContext === start && editor.selectionStart === 1 && editor.selectionEnd === 2")
check("$('send').disabled")
js("show(current); editor.dispatchEvent(new CompositionEvent('compositionend'));")
check("activeContext === start && editor.value === draftText && !$('send').disabled")
// While the panel has the editor but the host owns app focus, ordinary
// input after candidate selection must also survive a late result.
js("""
    editor.dispatchEvent(new Event('input'));
    editor.setSelectionRange(1, 2);
    show(switched);
""")
check("opened && editor.value === draftText && editor.selectionStart === 1 && editor.selectionEnd === 2 && activeContext === start && $('send').disabled")
js("editor.blur(); show(switched)")
check("activeContext === other && editor.value === ''")
js("show({...current, gen:3})")
check("activeContext === start && editor.value === draftText")
// Once selection is over, Escape must still fold the panel without losing the draft.
press("#say")
js("editor.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}));")
check("!opened && editor.value === draftText")
print("PASS editor focus, IME, late header, separate drafts and return")

// Exercise the actual form without letting this WebView reach a running server.
js("""
    const requests = [];
    window.fetch = (url, options) => {
        const path = url.split('?')[0];
        if (path === '/ask' || path === '/stop') requests.push([path, JSON.parse(options.body)]);
        return new Promise(() => {});
    };
    const enter = () => editor.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true, cancelable:true}));
    setOpen(true);
    enter();
    const running = {...current, gen:3, busy:true, status:'thinking'};
    show(running);
""")
wait(0.42)
check("requests.length === 1 && requests[0][0] === '/ask' && requests[0][1].text === draftText && editor.value === ''")
js("enter()")
print("Routes after Return:", js("requests.map(r => r[0]).join(', ')"))
check("requests.length === 1 && $('send').title === '停止'")
js("editor.value = '  '; editor.dispatchEvent(new Event('input')); enter(); $('f').requestSubmit()")
check("requests.length === 1")
js("editor.value = draftText; editor.dispatchEvent(new Event('input')); enter()")
check("requests.length === 2 && requests[1][0] === '/ask'")
js("show(running); editor.value = draftText; editor.dispatchEvent(new Event('input'))")
press("#send")
check("requests.length === 3 && requests[2][0] === '/ask'")
js("show(running); $('send').dispatchEvent(new MouseEvent('click', {detail:2, bubbles:true, cancelable:true}))")
check("requests.length === 3")
press("#send")
check("requests.length === 4 && requests[3][0] === '/stop' && requests[3][1].gen === running.gen")
print("PASS empty Return, whitespace, form submission, follow-up, explicit send and stop")
