// Run the panel's own renderer in offscreen WebKit. Record the actions in memory.
// Nothing talks to an app, opens a file, sends an HTTP request or touches the clipboard.
import AppKit
import WebKit

let brain = URL(fileURLWithPath: "Sources/brain", isDirectory: true)
let page = try String(contentsOf: brain.appendingPathComponent("side.html"), encoding: .utf8)
let markdown = try String(contentsOf: brain.appendingPathComponent("vendor/markdown-it.min.js"), encoding: .utf8)
let file = brain.appendingPathComponent("side.html").path
let fileLiteral = String(decoding: try JSONEncoder().encode(file), as: UTF8.self)
func part(_ start: String, _ end: String) -> Substring {
    let slice = page[page.range(of: start)!.lowerBound...]
    return slice[..<slice.range(of: end)!.lowerBound]
}
let test = """
{
  const $ = id => document.getElementById(id);
  document.body.classList.add('wechat');
  document.body.innerHTML = '<button id="who"></button><div id="picker"><input id="q"><div id="hits"></div></div>';
  \(part("const mixRGB =", "let closing;"))
  const white = [255,255,255], dark = [33,33,33];
  for (const paper of [dark,white]) {
    window.setSkin({paper, bar:paper, dark:paper===dark, barHeight:52, corner:11});
    if (document.documentElement.style.getPropertyValue('--paper') !== css(paper)) return false;
  }
  const inWeChat = true, pickable = true, appName = '微信';
  const setText = (el, value) => { el.textContent = value; };
  function title(s) {
    \(part("const heading = s.looking", "shownKey = s.looking"))
    return $('who').textContent;
  }
  const group = '产品讨论组 (12)';
  if (title({wechat_lost:true,chat:group}) !== group || title({unknown:true,chat:group}).includes(group)) return false;

  let gen = 1;
  const queries = [], picks = [];
  const api = async (path, body) => {
    if (path === '/attach') { picks.push(body); return {ok:true}; }
    if (!path.startsWith('/chats?q=')) throw Error(path);
    return new Promise(resolve => queries.push(resolve));
  };
  window.tickSoon = () => {};
  \(part("let searching, searchRevision", "// 待办 in the header"))
  const idle = () => new Promise(done => setTimeout(done, 20));
  async function search(name) {
    const n = queries.length;
    $('q').value = name; $('q').oninput();
    for (let i=0; i<100 && queries.length===n; ++i) await idle();
    if (queries.length!==n+1) throw Error('missing query');
  }
  $('who').click();
  await search('小林'); await search('阿花');
  queries[1]([{username:'ahua',name:'阿花'}]); await idle();
  queries[0]([{username:'xiaolin',name:'小林'}]); await idle();
  if ($('hits').textContent !== '阿花') return false;
  const old = $('hits').firstChild;
  ++gen; closePicker(); old.click();
  if (picks.length || $('q').value || $('hits').childElementCount) return false;
  $('who').click();
  await search('阿花');
  queries[2]([{username:'ahua',name:'阿花'}]); await idle();
  const now = $('hits').firstChild;
  now.click(); now.click(); await idle();
  if (picks.length!==1 || picks[0].gen!==gen || picks[0].username!=='ahua') return false;
  document.body.replaceChildren();
}
const gen = 1, calls = [], native = {postMessage: m => calls.push(m)};
const api = async () => ({ok:false, unverified:true}), showError = () => {};
document.body.dataset.app = '微信';
document.body.dataset.wechat = 'yes';
\(part("// ---- rendering what Tako says", "// The list of one thing"))
\(part("function replyBody(", "// Whether to keep a promise"))
const path = \(fileLiteral), text = '起草微信回复，填入聊天框';
function render(text, products = []) {
  const row = bubble({role:'tako', text, products}, true);
  document.body.append(row);
  return row;
}
function one(row, label) {
  const matches = [...row.querySelectorAll('button')].filter(b => b.textContent === label);
  if (matches.length !== 1 || matches[0].disabled) throw Error(label);
  return matches[0];
}
const reply = render('**' + text + '**', [path]);
const copy = one(reply, '复制');
if (copy.nextElementSibling !== reply.querySelector('.file')) return false;
copy.click();
const card = render('~~~draft\\n' + text + '\\n~~~', [path]);
const fill = one(card.querySelector('.draft'), '填入');
await fill.onclick();
if (!fill.disabled || !fill.classList.contains('check-fill')) return false;
one(card, '复制').click();
if (card.querySelector('.file .actions').childElementCount !== 2) return false;
card.querySelector('.file button.name').click();
one(card, '在 Finder 中显示').click();
md.render = () => { throw Error('render'); };
const plain = render(text, [path, path]);
one(plain, '复制').click();
one(plain, '在 Finder 中显示').click();
return JSON.stringify(calls.filter(m => !m.pop)) === JSON.stringify([
  {copy:text}, {copy:text}, {openFile:path}, {revealFile:path}, {copy:text}, {revealFile:path}
]);
"""

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let config = WKWebViewConfiguration()
config.websiteDataStore = .nonPersistent()
if #available(macOS 14, *) { config.preferences.inactiveSchedulingPolicy = .none }
let web = WKWebView(frame: CGRect(x: 0, y: 0, width: 280, height: 640), configuration: config)
final class Check: NSObject, WKNavigationDelegate {
    func webView(_ web: WKWebView, didFinish navigation: WKNavigation!) {
        web.evaluateJavaScript(markdown) { _, error in
            if let error { print(error); exit(1) }
            web.callAsyncJavaScript(test, arguments: [:], in: nil, in: .page) { result in
                if case let .success(value) = result, value as? Bool == true { exit(0) }
                print(result)
                exit(1)
            }
        }
    }
}
let check = Check()
web.navigationDelegate = check
web.loadHTMLString("<!doctype html><html><body></body></html>", baseURL: nil)
app.run()
