using System;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Collections.Generic;
using System.Diagnostics;
using System.Net.Http.Json;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Automation;
using System.Windows.Controls;
namespace TakoWindows;

// Compiled only with -p:DesktopVerify=true. Exercise the shipping bridge on
// the real desktop with an explicitly isolated home and a disposable copy
// of the project's own document. Never send text to an existing application.
internal sealed partial class CompanionWindow {
    internal static int Exercise(Application app,string output) {
        if(Environment.GetEnvironmentVariable("TAKO_HOME")!=Path.Combine(output,"home")||
            Environment.GetEnvironmentVariable("CODEX_HOME")!=Path.Combine(output,"codex"))return 2;
        int code=1;
        var panel=new CompanionWindow();
        var checks=new Dictionary<string,bool>();
        panel.Loaded+=async(_,_)=>{
            try{
                await panel.Ready.Task.WaitAsync(TimeSpan.FromSeconds(38));
                await panel.DesktopCheck(output,checks);
                code=checks.Values.All(v=>v)?0:1;
            }catch(Exception ex){File.WriteAllText(Path.Combine(output,"failure.txt"),ex.ToString());}
            finally{
                File.WriteAllText(Path.Combine(output,"desktop.json"),JsonSerializer.Serialize(new{passed=code==0,checks}));
                panel.Close();
            }
        };
        app.Run(panel);return code;
    }
    // In-process WebView2 input on the isolated test panel only. No OS mouse,
    // clipboard or key injection. Use the real WPF window's width and Hide/Show.
    async Task CheckComposer(Dictionary<string,bool> checks) {
        async Task<bool> Is(string expression) => await web.ExecuteScriptAsync(expression)=="true";
        async Task WaitForHidden() {
            // WebView2 throttles timers after WPF hides the panel. Wait for the
            // closing animation to release layout before changing the context.
            var elapsed=Stopwatch.StartNew();
            while(elapsed.Elapsed < TimeSpan.FromSeconds(5)) {
                if(!IsVisible && await Is("!opened && boxTest.clientWidth===0"))return;
                await Task.Delay(60);
            }
            throw new TimeoutException("The panel never finished closing.");
        }
        async Task Click(string selector) {
            var point=await web.ExecuteScriptAsync("(()=>{const r=document.querySelector('"+selector+"').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]})()");
            var xy=JsonSerializer.Deserialize<double[]>(point)!;
            foreach(var type in new[]{"mousePressed","mouseReleased"})
                await web.CoreWebView2.CallDevToolsProtocolMethodAsync("Input.dispatchMouseEvent",
                    JsonSerializer.Serialize(new{type,x=xy[0],y=xy[1],button="left",clickCount=1}));
        }
        Width=350;
        await Task.Delay(250);
        await web.ExecuteScriptAsync("""
            clearTimeout(stateTimer); clearTimeout(setupTimer);
            window.boxTest = document.getElementById('say');
            window.fitsTest = () => boxTest.clientHeight >= 40 &&
                boxTest.scrollHeight <= boxTest.clientHeight && boxTest.scrollTop === 0;
            window.draftTest = boxTest.placeholder.repeat(10);
            window.typeTest = text => { boxTest.value=text;boxTest.dispatchEvent(new Event('input')); };
            window.submitsTest = 0;
            document.getElementById('f').addEventListener('submit',e=>{
                e.preventDefault(); e.stopImmediatePropagation(); ++submitsTest;
            },true);
            setOpen(false);
            """);
        await WaitForHidden();
        checks["hidden"]=!IsVisible && await Is("boxTest.clientWidth===0");
        await web.ExecuteScriptAsync("changeContext(document.title); changeContext(boxTest.placeholder)");
        ShowPanel();
        await Task.Delay(350);
        checks["firstLine"]=await Is("fitsTest() && document.activeElement===boxTest");
        await web.ExecuteScriptAsync("boxTest.blur()");
        await Click(".compose");
        checks["toolbarFocus"]=await Is("document.activeElement===boxTest && fitsTest()");
        await web.CoreWebView2.CallDevToolsProtocolMethodAsync("Input.insertText",
            JsonSerializer.Serialize(new{text=Title}));
        checks["typedAtCaret"]=await Is("boxTest.value===document.title && boxTest.selectionStart===boxTest.value.length");
        await web.ExecuteScriptAsync("typeTest('');boxTest.blur()");
        await Click("#say");
        checks["textFocus"]=await Is("document.activeElement===boxTest && fitsTest()");
        Width=350;
        await Task.Delay(220);
        await web.ExecuteScriptAsync("typeTest(draftTest);window.shortWidthHeight=boxTest.clientHeight;boxTest.setSelectionRange(1,3)");
        checks["wrapped"]=await Is("fitsTest() && shortWidthHeight>40");
        Width=700;
        await Task.Delay(350);
        checks["reflow"]=await Is("fitsTest() && boxTest.clientHeight<shortWidthHeight");
        checks["selection"]=await Is("boxTest.selectionStart===1 && boxTest.selectionEnd===3");
        await web.ExecuteScriptAsync("setOpen(false)");
        await WaitForHidden();
        await web.ExecuteScriptAsync("changeContext(document.title);changeContext(boxTest.placeholder)");
        ShowPanel();
        await Task.Delay(350);
        checks["restored"]=await Is("fitsTest() && boxTest.value===draftTest");
        await web.ExecuteScriptAsync("typeTest(draftTest.repeat(8))");
        checks["heightLimit"]=await Is("boxTest.clientHeight===132 && boxTest.scrollHeight>132");
        await web.ExecuteScriptAsync("typeTest('');boxTest.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',isComposing:true,bubbles:true}))");
        checks["cleared"]=await Is("fitsTest() && boxTest.clientHeight===40");
        checks["noSubmit"]=await Is("submitsTest===0");
    }
    async Task DesktopCheck(string output,Dictionary<string,bool> checks) {
        if(goo==null)throw new InvalidOperationException("No companion");
        checks["hotkeyRegistered"]=shortcut;
        await Inspect(output);
        var picture=Path.Combine(output,"panel.png");
        var preview=JsonSerializer.SerializeToNode(await RunNative(new JsonObject{["command"]="previewFile",["path"]=picture}))!;
        checks["preview"]=(preview["image"]?.ToString().Length??0)>500;
        var expired=JsonSerializer.SerializeToNode(await RunNative(new JsonObject{["command"]="fill",["expires"]=1.0}))!;
        checks["expiredRejected"]=expired["error"]?.ToString().Contains("过期")==true;
        if(File.Exists(Path.Combine(output,"only-composer"))){await CheckComposer(checks);return;}
        if(File.Exists(Path.Combine(output,"only-assistant"))){await CheckAssistant(output,checks);return;}
        if(File.Exists(Path.Combine(output,"only-tabs"))){await CheckTabs(output,checks,picture);return;}
        if(File.Exists(Path.Combine(output,"only-page"))){await CheckPage(output,checks);return;}
        if(File.Exists(Path.Combine(output,"only-chat"))){await CheckChat(output,checks);return;}
        await CheckDocument(output,checks,picture);
        await CheckPanel(output,checks,picture);
        if(File.Exists(Path.Combine(output,"only-panel")))return;
        await CheckBrowser(output,checks,picture);
        if(File.Exists(Path.Combine(output,"skip-editor")))return;
        var title="Tako-"+Guid.NewGuid().ToString("N")[..10];
        string file=Path.Combine(output,title+".txt");
        var source=Path.Combine(AppContext.BaseDirectory,"brain","windows_install.py");
        File.Copy(source,file);
        if(Process.GetProcessesByName("notepad").Any()) throw new InvalidOperationException("Notepad already open; leave its documents alone.");
        using var process=Process.Start(new ProcessStartInfo("notepad.exe"){UseShellExecute=false,ArgumentList={file}});
        DesktopWindow? editor=null;
        for(int t=0;t<45&&editor==null;t++){
            await Task.Delay(260);
            editor=Desktop.Windows().FirstOrDefault(w=>w.App.Equals("Notepad",StringComparison.OrdinalIgnoreCase)&&w.Title.Contains(title));
        }
        if(editor==null)throw new InvalidOperationException("Notepad did not open the test document.");
        try {
            await Task.Delay(650);
            var live=await Task.Run(()=>WindowContext.Read(Desktop.Find(editor.Handle)??editor));
            checks["visibleEditor"]=Desktop.IsWindowVisible(editor.Handle);
            var look=JsonSerializer.SerializeToNode(await RunNative(new JsonObject{["command"]="look",["window"]=live.Id}))!;
            checks["editorContent"]=look["elements"]?.ToString().Contains("official Windows Codex binary")==true;
            checks["editorImage"]=(look["image"]?.ToString().Length??0)>500;
            File.WriteAllText(Path.Combine(output,"editor.json"),JsonSerializer.Serialize(new{doc=live.Document==file,ok=look["ok"],error=look["error"],count=look["elements"]?.ToString().Length}));
            await Attach(live);
            await Task.Delay(750);
            var state=await http.GetFromJsonAsync<JsonObject>(Endpoint("/state"));
            checks["bridge"]=state?["chat"]?.ToString().Contains(title)==true;
            checks["attached"]=hands.AttachedId==live.Id;
            var monitor=System.Windows.Forms.Screen.FromHandle(editor.Handle).WorkingArea;
            var corner=goo.PointToScreen(new Point(0,0));
            checks["onScreen"]=monitor.Contains((int)corner.X+45,(int)corner.Y+48);
            checks["noFocusTheft"]=Desktop.GetForegroundWindow()!=handle;
            checks["stale"]=await Task.Run(()=>hands.Resolve(live.Id+"0")==null);
        }finally{
            if(Desktop.Find(editor.Handle) is { } cur&&cur.Pid==editor.Pid&&cur.Title==editor.Title){
                await CloseTestEditor(cur,title);
            }
        }
    }
    async Task<JsonObject> State()=>(await http.GetFromJsonAsync<JsonObject>(Endpoint("/state")))!;
    async Task<JsonObject> Request(string route,object data) {
        using var response=await Post(route,data);
        response.EnsureSuccessStatusCode();
        return (await response.Content.ReadFromJsonAsync<JsonObject>())!;
    }
    async Task CheckDocument(string output, Dictionary<string,bool> checks,string picture) {
        var pdf=Path.Combine(output,"Tako.pdf");
        if(!await web.CoreWebView2.PrintToPdfAsync(pdf))throw new IOException("Could not print the panel");
        var result=JsonSerializer.SerializeToNode(await RunNative(new JsonObject{["command"]="previewFile",["path"]=pdf,["page"]=1}))!;
        checks["pdfRendered"]=result["pages"] is JsonArray pages&&pages.Count>=1&&pages[0]?.ToString().StartsWith("/9j/")==true;
        var beyond=JsonSerializer.SerializeToNode(await RunNative(new JsonObject{["command"]="previewFile",["path"]=pdf,["page"]=99}))!;
        checks["pdfRange"]=beyond["ok"]?.GetValue<bool>()==false;
        if(!checks["pdfRendered"])File.WriteAllText(Path.Combine(output,"preview-error.txt"),result["error"]?.ToString());
    }
    async Task CheckPanel(string output,Dictionary<string,bool> checks,string picture) {
        var editor=new TextBox{Margin=new Thickness(5),AcceptsReturn=true};
        var target=new Window{Title=picture,Content=editor,Width=380,Height=250,Left=40,Top=80,ShowActivated=false};
        hands.IncludeSelf=true;
        target.Show();
        try{
            await Task.Delay(300);
            var hwnd=new WindowInteropHelper(target).Handle;
            var live=Desktop.Find(hwnd,true)??throw new InvalidOperationException("Test target is invisible");
            await Attach(live);
            await Task.Delay(600);
            var area=System.Windows.Forms.Screen.FromHandle(hwnd).WorkingArea;
            Desktop.GetWindowRect(handle,out var panelRect);
            Desktop.GetWindowRect(new WindowInteropHelper(goo!).Handle,out var gooRect);
            checks["panelClear"]=gooRect.Right<=panelRect.Left||gooRect.Left>=panelRect.Right||
                gooRect.Bottom<=panelRect.Top||gooRect.Top>=panelRect.Bottom;
            double priorHeight=Height;
            Height=area.Height+200;
            await Task.Delay(300);
            Desktop.GetWindowRect(handle,out panelRect);
            checks["panelFits"]=panelRect.Top>=area.Top-1&&panelRect.Bottom<=area.Bottom+1;
            Height=priorHeight;
            await Task.Delay(200);
            var state=await State();
            var generation=state["gen"]!.GetValue<int>();
            string text="Tako Windows 后台填入核对\n"+Path.GetFileName(picture);
            string Focus() {
                var focus=Desktop.GetForegroundWindow();
                return focus==handle?"panel":focus==hwnd?"editor":focus==0?"none":"other";
            }
            var focusBefore=Focus();
            var before=Desktop.GetForegroundWindow();
            var watch=Stopwatch.StartNew();
            var result=await Request("/fill",new{text,gen=generation});
            watch.Stop();
            checks["nativeRoundTrip"]=result["ok"]?.GetValue<bool>()==true&&editor.Text.Replace("\r\n","\n")==text;
            checks["focusPreserved"]=before==Desktop.GetForegroundWindow();
            File.WriteAllText(Path.Combine(output,"roundtrip.json"),JsonSerializer.Serialize(new{ms=watch.ElapsedMilliseconds,ok=checks["nativeRoundTrip"],error=result["error"],focusBefore,focusAfter=Focus()}));
            if(File.Exists(Path.Combine(output,"timing"))) {
                var times=new List<long>();
                bool verified=true,focusOk=true;
                var lines=File.ReadAllLines(Path.Combine(AppContext.BaseDirectory,"brain","windows_install.py"))
                    .Where(l=>l.Trim().Length>10).Take(30);
                foreach(var line in lines) {
                    string body=text+"\n"+line;
                    watch.Restart();
                    var repeat=await Request("/fill",new{text=body,gen=generation});
                    watch.Stop();
                    verified&=repeat["ok"]?.GetValue<bool>()==true&&editor.Text.Replace("\r\n","\n")==body;
                    focusOk&=before==Desktop.GetForegroundWindow();
                    times.Add(watch.ElapsedMilliseconds);
                    if(!verified||!focusOk)break;
                }
                checks["repeatReadback"]=verified&&times.Count>=20;
                checks["repeatFocus"]=focusOk;
                File.WriteAllText(Path.Combine(output,"timing.json"),JsonSerializer.Serialize(times));
                await Request("/fill",new{text,gen=generation});
            }
            await web.ExecuteScriptAsync("document.getElementById('say').value="+JsonSerializer.Serialize(text));
            await AddFiles(new[]{picture});
            await Task.Delay(400);
            checks["attachedFile"]=await web.ExecuteScriptAsync("attachments.length")=="1";
            string oldId=hands.AttachedId!;
            target.Title=Path.Combine(output,"Tako.pdf");
            for(int i=0;i<35&&hands.AttachedId==oldId;i++)await Task.Delay(110);
            await Task.Delay(250);
            checks["autoSwitch"]=hands.AttachedId!=oldId&&(await State())["chat"]?.ToString()==target.Title;
            checks["differentDraft"]=await web.ExecuteScriptAsync("document.getElementById('say').value==='' && attachments.length===0")=="true";
            var intended=state["context"]!.ToString();
            await AddFiles(new[]{Path.Combine(output,"Tako.pdf")},intended);
            await Task.Delay(180);
            checks["lateFileIsolated"]=await web.ExecuteScriptAsync("attachments.length===0")=="true";
            var denied=await Request("/fill",new{text="Tako",gen=generation});
            checks["lateFillRejected"]=denied["ok"]?.GetValue<bool>()==false&&editor.Text.Replace("\r\n","\n")==text;
            var rejected=await Request("/ask",new{text="🐙",gen=generation});
            checks["lateAskRejected"]=rejected["ok"]?.GetValue<bool>()==false;
            target.Title=picture;
            for(int i=0;i<35&&hands.AttachedId!=oldId;i++)await Task.Delay(110);
            await Task.Delay(650);
            checks["draftBack"]=await web.ExecuteScriptAsync("document.getElementById('say').value==="+JsonSerializer.Serialize(text)+" && attachments.length===2 && attachments.some(f=>f.endsWith('Tako.pdf'))")=="true";
            await web.ExecuteScriptAsync("document.getElementById('say').value='';attachments=[];showAttached();window.setOpen(false)");
            await Task.Delay(300);
            checks["escapeClosed"]=!IsVisible;
            ShowPanel();
            await Task.Delay(250);
            checks["panelRecovered"]=IsVisible&&await web.ExecuteScriptAsync("document.body.classList.contains('open')")=="true";
            await Task.Delay(180);
        }finally{
            target.Close();
            hands.IncludeSelf=false;
        }
    }
    [System.Runtime.InteropServices.DllImport("user32.dll")] static extern nint WindowFromPoint(System.Drawing.Point pt);
    [System.Runtime.InteropServices.DllImport("user32.dll")] static extern nint GetAncestor(nint hwnd,uint flag);
    // Validation only. The runner sends real mouse/keyboard input exclusively
    // when both points hit the named isolated window and our own companion.
    async Task CheckGestures(string output,DesktopWindow win,Dictionary<string,bool> checks) {
        if(goo==null||!win.App.Equals("msedge",StringComparison.OrdinalIgnoreCase)||win.Document==null)
            throw new InvalidOperationException("No isolated browser for gesture checks.");
        var gh=new WindowInteropHelper(goo).Handle;
        nint At(int x,int y)=>GetAncestor(WindowFromPoint(new System.Drawing.Point(x,y)),2);
        async Task<bool> Permit(string op,Func<bool> guard,Func<bool> done,object data) {
            string file=Path.Combine(output,"allow-"+op+".json");
            for(int i=0;i<30&&!guard();i++)await Task.Delay(100);
            if(!guard())return false;
            File.WriteAllText(file,JsonSerializer.Serialize(data));
            for(int i=0;i<270;i++){
                if(done())return true;
                await Task.Delay(100);
            }
            return false;
        }
        Hide();
        Desktop.SetForegroundWindow(win.Handle);
        await Task.Delay(350);
        var from=goo.PointToScreen(new Point(46,46));
        var bounds=(Desktop.Find(win.Handle)??throw new InvalidOperationException("Browser closed")).Bounds;
        var area=System.Windows.Forms.Screen.FromHandle(win.Handle).WorkingArea;
        int x=(int)from.X,y=(int)from.Y;
        int a=(int)(bounds.Left+bounds.Width*.45),b=(int)(bounds.Top+bounds.Height*.64);
        bool CanDrag()=>Desktop.GetForegroundWindow()==win.Handle && area.Contains(x,y)&&area.Contains(a,b)&&
            At(x,y)==gh&&At(a,b)==win.Handle&&Desktop.Find(win.Handle)?.Title==win.Title;
        File.WriteAllText(Path.Combine(output,"gesture-info.json"),JsonSerializer.Serialize(new{front=Desktop.GetForegroundWindow()==win.Handle,
            onGoo=At(x,y)==gh,onEdge=At(a,b)==win.Handle,valid=CanDrag(),x,y,a,b}));
        checks["dragOnPicture"]=await Permit("drag",CanDrag,()=>hands.AttachedId==win.Id,new{x,y,a,b});
        if(!checks["dragOnPicture"])return;
        await Task.Delay(360);
        Desktop.SetForegroundWindow(win.Handle);
        long prior=selection;
        checks["shortcutOnPicture"]=await Permit("shortcut",
            ()=>shortcut&&Desktop.GetForegroundWindow()==win.Handle&&Desktop.Find(win.Handle)?.Title==win.Title,
            ()=>selection>prior&&IsVisible&&Desktop.GetForegroundWindow()==handle&&hands.AttachedId==win.Id,new{ok=true});
        if(!checks["shortcutOnPicture"])return;
        await Task.Delay(350);
        checks["readyToType"]=await web.ExecuteScriptAsync("document.hasFocus() && document.activeElement===document.getElementById('say')")=="true";
        File.WriteAllText(Path.Combine(output,"focus.json"),JsonSerializer.Serialize(new{web.IsKeyboardFocusWithin,IsActive,
            focused=await web.ExecuteScriptAsync("document.hasFocus()"),active=await web.ExecuteScriptAsync("document.activeElement?.id")}));
        checks["escOnPanel"]=await Permit("escape",()=>IsVisible&&Desktop.GetForegroundWindow()==handle,()=>!IsVisible,new{ok=true});
        if(!checks["escOnPanel"])return;
        await Task.Delay(300);
        from=goo.PointToScreen(new Point(46,46));
        x=(int)from.X;y=(int)from.Y;
        checks["clickToOpen"]=await Permit("open",()=>At(x,y)==gh&&area.Contains(x,y),()=>IsVisible,new{x,y});
        if(!checks["clickToOpen"]||!File.Exists(Path.Combine(output,"drop-file")))return;
        await Task.Delay(450);
        bool ready=IsActive&&Desktop.GetForegroundWindow()==handle&&
            await web.ExecuteScriptAsync("document.hasFocus() && document.activeElement===document.getElementById('say') && document.getElementById('say').value===''")=="true";
        if(!ready)throw new InvalidOperationException("The isolated composer is not ready for input.");
        File.WriteAllText(Path.Combine(output,"allow-type.json"),"{\"ok\":true}");
        bool typed=false;
        for(int i=0;i<180&&!typed;i++){
            await Task.Delay(100);
            typed=await web.ExecuteScriptAsync("document.getElementById('say').value==='17'")=="true";
        }
        checks["typingAfterOpen"]=typed;
        if(!typed)return;
        await web.ExecuteScriptAsync("document.getElementById('say').value='';grow();updateSend()");
        var tile=new Border{Background=System.Windows.Media.Brushes.White,Child=new TextBlock{
            Text=Path.GetFileName(win.Document),Margin=new Thickness(12),VerticalAlignment=VerticalAlignment.Center}};
        var source=new Window{Title="Tako",Width=245,Height=105,Top=210,ShowActivated=false,Topmost=true,ShowInTaskbar=false,Content=tile};
        source.Left=Left>300?Left-266:Left+ActualWidth+35;
        bool attempted=false,complete=false;
        tile.MouseLeftButtonDown+=(_,_)=>tile.CaptureMouse();
        tile.MouseLeftButtonUp+=(_,_)=>tile.ReleaseMouseCapture();
        tile.MouseMove+=(_,e)=>{
            if(!tile.IsMouseCaptured||e.LeftButton!=System.Windows.Input.MouseButtonState.Pressed||attempted)return;
            tile.ReleaseMouseCapture();attempted=true;
            var data=new DataObject(DataFormats.FileDrop,new[]{win.Document!});
            DragDrop.DoDragDrop(tile,data,DragDropEffects.Copy);
            complete=true;
        };
        source.Show();
        try{
            await Task.Delay(320);
            var drop=web.PointToScreen(new Point(web.ActualWidth*.5,web.ActualHeight*.58));
            var drag=tile.PointToScreen(new Point(98,35));
            x=(int)drag.X;y=(int)drag.Y;a=(int)drop.X;b=(int)drop.Y;
            var sh=new WindowInteropHelper(source).Handle;
            checks["fileDropGesture"]=await Permit("file",()=>At(x,y)==sh&&At(a,b)==handle&&area.Contains(x,y)&&area.Contains(a,b),
                ()=>complete,new{x,y,a,b});
            for(int i=0;i<25;i++) {
                await Task.Delay(100);
                if(await web.ExecuteScriptAsync("attachments.length===1")=="true")break;
            }
            checks["fileDropPath"]=await web.ExecuteScriptAsync("attachments.length===1&&attachments[0]==="+JsonSerializer.Serialize(win.Document))=="true";
            checks["filePreview"]=await web.ExecuteScriptAsync("[...document.querySelectorAll('#attached img')].some(i=>i.complete&&i.naturalWidth>0)")=="true";
            File.WriteAllText(Path.Combine(output,"drop.json"),JsonSerializer.Serialize(new{attempted,complete,
                fileApi=await web.ExecuteScriptAsync("typeof window.chrome.webview.postMessageWithAdditionalObjects"),
                attached=await web.ExecuteScriptAsync("attachments.length")}));
            await web.ExecuteScriptAsync("attachments=[];showAttached()");
        }finally{source.Close();}
    }
    async Task CheckBrowser(string output,Dictionary<string,bool> checks,string picture) {
        string edge=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86),@"Microsoft\Edge\Application\msedge.exe");
        if(!File.Exists(edge))throw new FileNotFoundException("Microsoft Edge is needed for this test.");
        string name="Tako-"+Guid.NewGuid().ToString("N")[..10]+".png";
        string first=Path.Combine(output,"A",name),second=Path.Combine(output,"B",name);
        Directory.CreateDirectory(Path.GetDirectoryName(first)!);Directory.CreateDirectory(Path.GetDirectoryName(second)!);
        File.Copy(picture,first);File.Copy(picture,second);
        var liveIds=new List<string>();
        var seats=new List<string>();
        var counts=new List<int>();
        int n=0,previousGeneration=-1;
        foreach(string file in new[]{first,second,first,first}){
            var start=new ProcessStartInfo(edge){UseShellExecute=false};
            start.ArgumentList.Add("--user-data-dir="+Path.Combine(output,"Edge-"+(++n)));
            start.ArgumentList.Add("--no-first-run");start.ArgumentList.Add("--no-default-browser-check");
            start.ArgumentList.Add("--disable-sync");start.ArgumentList.Add("--disable-background-networking");
            start.ArgumentList.Add("--new-window");start.ArgumentList.Add(file);
            using var browser=Process.Start(start)??throw new InvalidOperationException("Edge not started");
            try{
                DesktopWindow? win=null;
                for(int i=0;i<48;i++) {
                    await Task.Delay(220);
                    win=Desktop.Windows().SingleOrDefault(w=>w.App.Equals("msedge",StringComparison.OrdinalIgnoreCase)&&w.Title.Contains(name));
                    if(win!=null)break;
                }
                if(win==null)throw new InvalidOperationException("Test picture did not open in Edge");
                await Task.Delay(600);
                var target=await Task.Run(()=>WindowContext.Read(win));
                if(n==1&&File.Exists(Path.Combine(output,"gestures")))await CheckGestures(output,target,checks);
                if(n==2||n==3) {
                    await Task.Delay(1250);
                    checks["noAutoCross"+n]=hands.AttachedId!=target.Id;
                }
                if(n==4) {
                    var timer=Stopwatch.StartNew();
                    for(int i=0;i<45&&hands.AttachedId!=target.Id;i++)await Task.Delay(100);
                    checks["automaticReopen"]=hands.AttachedId==target.Id;
                    File.WriteAllText(Path.Combine(output,"reopen.json"),JsonSerializer.Serialize(new{
                        ms=timer.ElapsedMilliseconds,ready=checks["automaticReopen"],foreground=Desktop.GetForegroundWindow()==target.Handle}));
                    if(hands.AttachedId!=target.Id)throw new InvalidOperationException("Same-file reopening required another drag.");
                }else await Attach(target);
                await Task.Delay(330);
                var state=await State();
                checks["imagePath"+n]=string.Equals(target.Document,file,StringComparison.OrdinalIgnoreCase);
                checks["imageStable"+n]=target.Id==hands.AttachedId;
                checks["imageBound"+n]=state["context"]?.ToString().EndsWith(target.Seat)==true;
                liveIds.Add(target.Id);seats.Add(target.Seat);counts.Add((state["events"] as JsonArray)?.Count??-1);
                if(n==1) {
                    // This is one of the app's built-in local replies, with no account or model.
                    await Request("/ask",new{text="🐙",gen=state["gen"]!.GetValue<int>()});
                    await Task.Delay(320);
                    checks["localReply"]=(await State())["events"] is JsonArray events && events.Count==2;
                }
                if(n==4) {
                    checks["sameFileNewHandle"]=seats[2]==seats[3]&&liveIds[2]!=liveIds[3]&&counts[3]==2;
                    var stale=await Request("/ask",new{text="🐙",gen=previousGeneration});
                    checks["newHandleRejectsOldAsk"]=stale["ok"]?.GetValue<bool>()==false;
                }
                previousGeneration=state["gen"]!.GetValue<int>();
                if(n==3) {
                    checks["imageReturn"]=await Task.Run(()=>hands.Resolve(seats[0])?.Id==target.Id);
                    checks["oldTargetGone"]=await Task.Run(()=>hands.Resolve(liveIds[0])==null);
                }
            }finally{
                browser.Refresh();
                if(!browser.HasExited&&browser.MainWindowHandle!=0)browser.CloseMainWindow();
                for(int wait=0;wait<16&&!browser.HasExited;wait++)await Task.Delay(140);
            }
        }
        checks["sameNameSeparate"]=seats[0]!=seats[1]&&counts[0]==0&&counts[1]==0;
        checks["imageReopened"]=seats[0]==seats[2]&&liveIds[0]!=liveIds[2]&&counts[2]==2;
    }
    static async Task CloseTestEditor(DesktopWindow editor,string title) {
        await Task.Run(()=>{
            var root=AutomationElement.FromHandle(editor.Handle);
            var tab=root.FindAll(TreeScope.Descendants,new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.TabItem))
                .Cast<AutomationElement>().SingleOrDefault(n=>n.Current.Name.Contains(title));
            if(tab!=null) {
                var close=tab.FindAll(TreeScope.Descendants,new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.Button))
                    .Cast<AutomationElement>().SingleOrDefault(n=>n.Current.AutomationId=="CloseButton"||n.Current.Name is "Close tab" or "关闭标签页");
                if(close!=null && close.TryGetCurrentPattern(InvokePattern.Pattern,out var pattern)){((InvokePattern)pattern).Invoke();return;}
            }
            using var own=Process.GetProcessById(editor.Pid);
            if(own.MainWindowHandle==editor.Handle&&own.MainWindowTitle==editor.Title)own.CloseMainWindow();
        });
    }
}
