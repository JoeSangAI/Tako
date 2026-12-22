using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows;
using System.Windows.Automation;

namespace TakoWindows;

internal sealed record DesktopWindow(nint Handle, int Pid, string App, string Title, Rect Bounds, long Started=0, string? Document=null, string? Conversation=null, string? Tab=null) {
    internal bool WeChat => Bundle=="com.tencent.xinWeChat";
    internal string Prefix => $"w{Handle.ToInt64()}-{Pid}-";
    internal string Display => Conversation ?? Title;
    public string Id => Prefix+WindowContext.Tag($"{Started}|{WindowContext.Clean(Title)}|{Document}|{Conversation}|{Tab}");
    internal string Seat => Document!=null ? "file-"+WindowContext.Tag(Document.ToUpperInvariant()) : Id;
    public string Bundle => App.Equals("Weixin", StringComparison.OrdinalIgnoreCase) || App.Equals("WeChat", StringComparison.OrdinalIgnoreCase) ? "com.tencent.xinWeChat" : "windows:" + App;
    public object Describe(nint attached) => new { ok=true, id=Id, app=App, title=Display, document=Document, seat=Seat, bundle=Bundle, stuck=attached==Handle,
        frame=new { x=Bounds.X, y=Bounds.Y, w=Bounds.Width, h=Bounds.Height } };
}

internal static class Desktop {
#if DESKTOP_VERIFY
    internal static nint IsolatedChat;
#endif
    internal delegate bool EnumProc(nint window, nint param);
    [StructLayout(LayoutKind.Sequential)] internal struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] internal static extern bool EnumWindows(EnumProc callback, nint param);
    [DllImport("user32.dll")] internal static extern bool IsWindowVisible(nint window);
    [DllImport("user32.dll")] internal static extern bool IsWindow(nint window);
    [DllImport("user32.dll")] internal static extern bool IsIconic(nint window);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern int GetClassName(nint window,StringBuilder text,int count);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] internal static extern int GetWindowText(nint window, StringBuilder text, int count);
    [DllImport("user32.dll")] internal static extern uint GetWindowThreadProcessId(nint window, out int pid);
    [DllImport("user32.dll")] internal static extern bool GetWindowRect(nint window, out RECT rect);
    [DllImport("user32.dll")] internal static extern nint GetForegroundWindow();
    [DllImport("user32.dll")] internal static extern bool SetForegroundWindow(nint window);
    [DllImport("user32.dll")] internal static extern bool RegisterHotKey(nint window, int id, uint modifiers, uint key);
    [DllImport("user32.dll")] internal static extern bool UnregisterHotKey(nint window, int id);
    [StructLayout(LayoutKind.Sequential)] struct LastInput { public uint size,tick; }
    [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LastInput input);
    internal static uint? InputTick() {
        var input=new LastInput{size=(uint)Marshal.SizeOf<LastInput>()};
        return GetLastInputInfo(ref input)?input.tick:null;
    }
    internal static double IdleSeconds() {
        var input=new LastInput{size=(uint)Marshal.SizeOf<LastInput>()};
        return GetLastInputInfo(ref input)?unchecked((uint)Environment.TickCount-input.tick)/1000.0:double.PositiveInfinity;
    }

    [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(nint handle,int key,out int result,int bytes);
    internal static DesktopWindow? Find(nint h,bool includeSelf=false) {
        if(h==0||!IsWindowVisible(h)||IsIconic(h)||!GetWindowRect(h,out var r)||r.Right-r.Left<80||r.Bottom-r.Top<60) return null;
        if(DwmGetWindowAttribute(h,14,out var cloaked,4)==0&&cloaked!=0) return null;
        GetWindowThreadProcessId(h,out int pid);
        if(!includeSelf&&pid==Environment.ProcessId) return null;
        var title=new StringBuilder(1024); GetWindowText(h,title,title.Capacity);
        if(title.Length==0) return null;
        try {
            using var proc=Process.GetProcessById(pid);
            string app=proc.ProcessName;
#if DESKTOP_VERIFY
            if(includeSelf&&pid==Environment.ProcessId&&h==IsolatedChat)app="Weixin";
#endif
            if(app is "ShellExperienceHost" or "SearchHost" or "StartMenuExperienceHost") return null;
            if(app.Equals("explorer",StringComparison.OrdinalIgnoreCase)) {
                var kind=new StringBuilder(128);
                GetClassName(h,kind,kind.Capacity);
                if(kind.ToString() is "Progman" or "WorkerW" or "Shell_TrayWnd" or "Shell_SecondaryTrayWnd")return null;
            }
            return new(h,pid,app,title.ToString(),new Rect(r.Left,r.Top,r.Right-r.Left,r.Bottom-r.Top),proc.StartTime.ToUniversalTime().Ticks);
        }catch(Exception e) when(e is ArgumentException or InvalidOperationException or System.ComponentModel.Win32Exception){return null;}
    }
    internal static List<DesktopWindow> Windows(bool includeSelf=false) {
        var found = new List<DesktopWindow>();
        EnumWindows((h, _) => {
            if(Find(h,includeSelf) is { } win) found.Add(win);
            return true;
        },0);
        return found;
    }
}

internal sealed class Hands {
    internal nint Attached;
    internal string? AttachedId;
    internal bool Current(DesktopWindow w) => Desktop.Find(w.Handle,IncludeSelf) is { } now && WindowContext.Read(now).Id==w.Id;
    internal bool IncludeSelf;
    // References belong to the exact window and the last explicit look.
    sealed record Control(AutomationElement Element,string Label,string Key,ControlType Type) {
        internal bool Unchanged=>Element.Current.Name==Label && Element.Current.AutomationId==Key &&
            Element.Current.ControlType==Type && !Element.Current.IsPassword;
    }
    // IDs never restart at one. Otherwise an old #3 could select a new #3,
    // even after a second look or an approval dialog changed the page.
    int nextReference;
    internal void Forget(string id)=>references.TryRemove(id,out _);
    readonly System.Collections.Concurrent.ConcurrentDictionary<string,Dictionary<int,Control>> references=new();
    static readonly Regex Sending=new(@"发送|发出|群发|send|reply|转发|forward|寄出|发消息|回覆|回复|傳送|傳訊|發送|轉發|送出",RegexOptions.IgnoreCase|RegexOptions.CultureInvariant);
    static readonly Regex Lasting=new(@"支付|付款|购买|下单|下單|结账|结算|转账|确认订单|删除|清空|提交|发布|退出登录|卸载|重置|pay|purchase|buy|checkout|placeorder|transfer|delete|remove|submit|publish|signout|uninstall|reset", RegexOptions.IgnoreCase);
    static readonly Regex SystemTool=new(@"^(?:powershell(?:_ise)?|pwsh|cmd|terminal|windowsterminal|wt|regedit|systemsettings|control|mmc|taskmgr|conhost|wscript|cscript|wsl)$|vpn|clash|v2ray|proxy",RegexOptions.IgnoreCase);
    static object Refuse(string reason)=>new {ok=false,error=reason,refused=true};
    static object Fail(string error) => new {ok=false,error};
    internal static string Text(JsonObject value,string key) => value[key]?.ToString() ?? "";
    internal DesktopWindow? Resolve(string name) {
        if (string.IsNullOrWhiteSpace(name)) {
            if(AttachedId==null) return null;
            name=AttachedId;
        }
        if(Regex.IsMatch(name,@"^w[0-9]+-")) {
            if(!long.TryParse(name[1..name.IndexOf('-')],out long h)||Desktop.Find((nint)h,IncludeSelf) is not { } live) return null;
            var resolved=WindowContext.Read(live);
            return resolved.Id==name ? resolved : null;
        }
        if(long.TryParse(name,out _))return null;
        var all=Desktop.Windows(IncludeSelf);
        if(name.StartsWith("file-",StringComparison.Ordinal)) {
            var files=all.Select(WindowContext.Read).Where(x=>x.Seat==name).Take(2).ToArray();
            return files.Length==1 ? files[0]:null;
        }
        var exact=all.Where(w=>w.Bundle==name||w.Title==name||w.App.Equals(name,StringComparison.OrdinalIgnoreCase)).ToList();
        if(exact.Count>0) return exact.Count==1?WindowContext.Read(exact[0]):null;
        var matches=all.Where(w=>w.Title.Contains(name,StringComparison.OrdinalIgnoreCase)||w.App.Contains(name,StringComparison.OrdinalIgnoreCase)).ToList();
        return matches.Count==1 ? WindowContext.Read(matches[0]) : null;
    }
    internal object Run(JsonObject request,CancellationToken cancel=default,Action<string>? measure=null) {
        cancel.ThrowIfCancellationRequested();
        var command=Text(request,"command");
        if(command=="windows") return new {ok=true,windows=Desktop.Windows(IncludeSelf).Select(w=>WindowContext.Read(w).Describe(Attached)).ToArray()};
        if(command is "endSteps" or "followDone" or "listenStop") return new {ok=true};
        if(command=="previewFile") {
            try{
                var path=Text(request,"path");
                int first=request["page"]?.GetValue<int>()??1;
                if(path.EndsWith(".pdf",StringComparison.OrdinalIgnoreCase))return Pictures.PdfPreview(path,first,cancel).GetAwaiter().GetResult();
                return Pictures.FilePreview(path,first);
            }
            catch(Exception e){return Fail("无法预览图片："+e.GetType().Name);}
        }
        measure?.Invoke("dispatch");
        var win=Resolve(Text(request,"window"));
        measure?.Invoke("locate");
        if(win==null) return Fail(Regex.IsMatch(Text(request,"window"),@"^w[0-9]+-")?
            "原来的窗口、标签页或对话已经变化，未继续操作。":"没有唯一匹配的窗口，请先确认目标。");
        try {
            switch(command) {
                case "resolve": case "about": return win.Describe(Attached);
                case "look":
                    if(win.WeChat&&win.Conversation==null)return Fail("还没认出当前微信对话，没有读取聊天内容。");
                    return Look(win,cancel);
                case "titles": return new {ok=true,lines=win.WeChat&&win.Conversation==null ? Array.Empty<string>() : new[]{win.Display},others=Array.Empty<string>()};
                case "isBack":
                    bool front=Desktop.GetForegroundWindow()==win.Handle;
                    double idle=Math.Min(86400,Desktop.IdleSeconds());
                    return new {ok=front&&idle>.45,front,app=win.App,input=idle};
                case "openChat": return Fail("当前微信对话与目标不一致，草稿仍在 Tako 里。");
                case "fill":
                    if(SystemTool.IsMatch(win.App))return Fail("系统工具需逐步确认，未填入。");
                    string expected=Text(request,"expectedChat");
                    if(expected.Length!=0&&(!win.WeChat||expected!=win.Conversation))return Fail("微信对话已经变化，未填入。");
                    if(request["files"] is JsonArray files && files.Count>0) return Fail("Windows 版暂未接入文件填入。");
                    return Fill(win,Text(request,"text"),null,cancel,Text(request,"field"),measure);
                case "step": return Step(win,request["step"] as JsonObject ?? new(),request["confirmed"]?.GetValue<bool>()==true,cancel);
                case "bringForward": return Fail("只有你点击面板里的返回窗口按钮，才会切换前台。");
                default: return Fail("Windows 版尚未接入这项操作（"+command+"）。");
            }
        } catch(ElementNotAvailableException) { return Fail("窗口内容刚刚变了，请重新看一次。"); }
          catch(Exception ex) { return Fail("Windows 没有完成这项操作："+ex.GetType().Name); }
    }
    internal object Look(DesktopWindow win,CancellationToken cancel=default) {
        var root=AutomationElement.FromHandle(win.Handle);
        var nodes=new Dictionary<int,Control>();
        var text=new StringBuilder();
        bool hasPassword=false;
        Walk(root,0);
        cancel.ThrowIfCancellationRequested();
        double scale=1;
        string? image=null;
        // The outline is bounded. A password field below its cutoff still
        // rules out a screenshot, even when it was never part of the outline.
        if(!hasPassword && !win.WeChat && win.Pid!=Environment.ProcessId && Current(win) &&
           root.FindFirst(TreeScope.Descendants,new PropertyCondition(AutomationElement.IsPasswordProperty,true))==null)
            image=Pictures.Window(win,cancel,out scale);
        if(!Current(win)) return Fail("读取期间窗口变了，已丢弃这次结果。");
        if(references.Count>=16) references.Clear();
        references[win.Id]=nodes;
        return new {ok=true,id=win.Id,app=win.App,title=win.Display,document=win.Document,bundle=win.Bundle,elements=text.ToString(),
            image,imageScale=scale,note=image==null?"来自 Windows 辅助功能树，未提供截图。编号仅用于本窗口本次读取。":"已附目标窗口画面，编号仅用于本窗口本次读取。"};
        void Walk(AutomationElement node,int depth) {
            cancel.ThrowIfCancellationRequested();
            if(depth>12||nodes.Count>=350||text.Length>14000) return;
            var current=node.Current;
            if(current.IsPassword){hasPassword=true;return;}
            if(current.IsOffscreen) return;
            var name=current.Name;
            if(current.ControlType==ControlType.Document && node.TryGetCurrentPattern(TextPattern.Pattern,out var doc)) {
                string excerpt=((TextPattern)doc).DocumentRange.GetText(6000);
                if(!string.IsNullOrWhiteSpace(excerpt)) name+=" "+excerpt;
            }
            if(node.TryGetCurrentPattern(ValuePattern.Pattern,out var value)) name += " "+((ValuePattern)value).Current.Value;
            if(name.Length>6000)name=name[..6000];
            if(!string.IsNullOrWhiteSpace(name)||current.ControlType==ControlType.Edit) {
                int id=Interlocked.Increment(ref nextReference);
                nodes[id]=new Control(node,current.Name,current.AutomationId,current.ControlType);
                var b=current.BoundingRectangle;
                text.AppendLine($"{id} {current.ControlType.ProgrammaticName} {name.Replace('\n',' ')} ({b.X-win.Bounds.X:0},{b.Y-win.Bounds.Y:0},{b.Width:0},{b.Height:0})");
            }
            var walker=TreeWalker.ControlViewWalker;
            for(var child=walker.GetFirstChild(node);child!=null && nodes.Count<350 && text.Length<14000;child=walker.GetNextSibling(child)) Walk(child,depth+1);
        }
    }
    bool Belongs(AutomationElement node,DesktopWindow win) {
        if(node.Current.ProcessId!=win.Pid) return false;
        // A UIA raw parent chain can cross process boundaries. Stop at the
        // actual top-level HWND, including HWND-less controls in WPF and Edge.
        for(var parent=node;parent!=null;parent=TreeWalker.RawViewWalker.GetParent(parent)) {
            int h=parent.Current.NativeWindowHandle;
            if(h!=0 && unchecked((uint)h)==unchecked((uint)win.Handle))return true;
            if(h!=0 && parent.Current.ProcessId!=win.Pid)return false;
        }
        return false;
    }
    static bool EqualsField(string? label,string field)=>string.Equals(label?.Trim(),field.Trim(),StringComparison.OrdinalIgnoreCase);
    static bool Editable(AutomationElement e,DesktopWindow win) {
        var c=e.Current;
        if(c.IsPassword || c.IsOffscreen || !c.IsEnabled || c.ControlType!=ControlType.Edit && c.ControlType!=ControlType.Document) return false;
        if(WindowContext.IsBrowser(win.App)&&c.ClassName=="OmniboxViewViews")return false;
        if(win.WeChat && (Regex.IsMatch(c.Name+" "+c.AutomationId,@"搜索|查找|search|find",RegexOptions.IgnoreCase) ||
            c.BoundingRectangle.Top<win.Bounds.Top+win.Bounds.Height*.5)) return false;
        return e.TryGetCurrentPattern(ValuePattern.Pattern,out var v)&&!((ValuePattern)v).Current.IsReadOnly;
    }
    internal object Fill(DesktopWindow win,string text,AutomationElement? element,CancellationToken cancel=default,string field="",Action<string>? measure=null) {
        if(string.IsNullOrWhiteSpace(text))return Fail("没有可填的文字，已保留原文。");
        if(win.WeChat&&win.Conversation==null) return Fail("无法核实微信当前对话，没有填入。");
        // Resolve/Step checked the live target on entry. Check it again at
        // the write boundary and after the readback, never on a cached tab.
        if(element==null) {
            var focused=field.Length==0&&Desktop.GetForegroundWindow()==win.Handle?AutomationElement.FocusedElement:null;
            if(focused!=null&&!Belongs(focused,win))focused=null;
            if(focused!=null&&focused.Current.IsPassword)return Refuse("光标在密码框，未填入。");
            if(focused!=null&&Editable(focused,win))element=focused;
            else {
                var edits=AutomationElement.FromHandle(win.Handle).FindAll(TreeScope.Descendants,new OrCondition(new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.Edit),new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.Document)));
                var candidates=edits.Cast<AutomationElement>().Where(e=>Editable(e,win) &&
                    (field.Length==0||EqualsField(e.Current.Name,field)||EqualsField(e.Current.AutomationId,field)||
                     EqualsField(e.Current.LabeledBy?.Current.Name,field))).Take(2).ToList();
                if(candidates.Count!=1) return Fail("没有唯一可填的输入框，请先看窗口并指定输入框编号。");
                element=candidates[0];
            }
        }
        if(!Belongs(element,win)||!Editable(element,win)) return Fail("不能写入这个字段。");
        if(!element.TryGetCurrentPattern(ValuePattern.Pattern,out var pattern)) return Fail("这个应用不支持后台填字，未使用鼠标或剪贴板。");
        measure?.Invoke("field");
        var value=(ValuePattern)pattern;
        if(value.Current.IsReadOnly) return Fail("这个字段只读。");
        cancel.ThrowIfCancellationRequested();
        var before=value.Current.Value;
        if(win.WeChat && before.Length>0 && !ReadbackMatches(text,before)) return Fail("聊天里已有未发的草稿，已保留原文。");
        if(!Belongs(element,win)||!Current(win)||value.Current.Value!=before)
            return Fail("输入框内容或窗口已变化，未覆盖。");
        cancel.ThrowIfCancellationRequested();
        measure?.Invoke("check");
        if(!ReadbackMatches(text,before)) {
            try {
                BackgroundControl.Write(win,element,text,()=>!cancel.IsCancellationRequested&&Belongs(element,win)&&
                    Current(win)&&Editable(element,win)&&value.Current.Value==before);
                measure?.Invoke("write");
            } catch(Exception) {
                return Fail("无法确认后台填入结果，请核对原窗口，未重复操作。");
            }
        }
        measure?.Invoke("focus");
        bool readback=ReadbackMatches(text,value.Current.Value);
        foreach(int pause in new[]{8,18,36,85}) {
            if(readback)break;
            if(cancel.WaitHandle.WaitOne(pause))cancel.ThrowIfCancellationRequested();
            readback=ReadbackMatches(text,value.Current.Value);
        }
        measure?.Invoke("readback");
        bool stable=readback&&Current(win);
        measure?.Invoke("identity");
        bool matches=stable&&Belongs(element,win);
        measure?.Invoke("verify");
        return matches ? new {ok=true,message="已填入并读回核对，没有发送。"} : Fail("填入后读回不一致，请核对输入框。");
    }
    static bool ReadbackMatches(string expected,string actual) =>
        expected.Replace("\r\n","\n")==actual.Replace("\r\n","\n");
    internal object Step(DesktopWindow win,JsonObject step,bool confirmed,CancellationToken cancel=default) {
        string action=Text(step,"action");
        if(!Current(win))return Fail("目标窗口已变化，已停止。");
        // No key injection, coordinate clicks or global pointer fallback exists in this host.
        if(action=="key")return Refuse("Windows 版不注入按键；发送和回车始终由你操作。");
        if(action=="wait"){
            double seconds=step["seconds"]?.GetValue<double>()??.4;
            if(cancel.WaitHandle.WaitOne(TimeSpan.FromSeconds(Math.Clamp(seconds,0,5))))cancel.ThrowIfCancellationRequested();
            return new{ok=true};
        }
        if(SystemTool.IsMatch(win.App)&&!confirmed)return new{ok=false,needs="即将操作系统工具："+win.App};
        if(action=="type" && step["ref"]==null) return Fill(win,Text(step,"text"),null,cancel);
        if(!references.TryGetValue(win.Id,out var nodes)) return Fail("先看一次这个窗口，再使用元素编号。");
        AutomationElement? element=null;
        if(step["ref"]!=null){
            if(!int.TryParse(Text(step,"ref"),out var index)||!nodes.TryGetValue(index,out var reference)||!reference.Unchanged)
                return Fail("元素编号已失效，请重新看窗口。");
            element=reference.Element;
        }else if(Text(step,"text") is string query && query.Length>0) {
            var match=nodes.Values.Where(n=>n.Label.Equals(query,StringComparison.OrdinalIgnoreCase)&&n.Unchanged).Select(n=>n.Element)
                .Where(e=>action!="click"||e.TryGetCurrentPattern(InvokePattern.Pattern,out _)).Take(2).ToList();
            if(match.Count==1)element=match[0];
        }
        if(element==null||!Belongs(element,win)) return Fail("元素不明确或已经变化，请重新看窗口。");
        var label=element.Current.Name+" "+element.Current.AutomationId;
        if(element.Current.IsOffscreen||!element.Current.IsEnabled)return Fail("这个控件当前不可用。");
        if(element.Current.IsPassword) return Fail("不能操作密码字段。");
        string compact=Regex.Replace(label.Normalize(NormalizationForm.FormKC),@"[\s\p{Cf}\p{P}]+","");
        if(action=="click"||action=="choose"){
            if(Sending.IsMatch(compact))return Refuse("发送由你操作，Tako 不能代按。");
            if(string.IsNullOrWhiteSpace(element.Current.Name)||compact.Length==0||win.WeChat)return Refuse("无法确认此控件不会发送消息，未代按。");
        }
        if(Lasting.IsMatch(compact)&&!confirmed) return new {ok=false,needs="即将操作："+label};
        if(action=="type") return Fill(win,Text(step,"text"),element,cancel);
        cancel.ThrowIfCancellationRequested();
        if(!Current(win)||!Belongs(element,win)||label!=element.Current.Name+" "+element.Current.AutomationId)
            return Fail("操作前窗口或控件已变化，已停止。");
        cancel.ThrowIfCancellationRequested();
        if(action=="click" && element.TryGetCurrentPattern(InvokePattern.Pattern,out var invoke)) { BackgroundControl.Invoke(win,element,()=>!cancel.IsCancellationRequested&&Current(win)&&Belongs(element,win)); return new {ok=true,message="已调用此窗口的按钮。"}; }
        if(action=="choose" && element.TryGetCurrentPattern(SelectionItemPattern.Pattern,out var select)) { ((SelectionItemPattern)select).Select(); return new {ok=true}; }
        return Fail("这个元素不支持所请求的后台操作，未移动鼠标。");
    }
}
