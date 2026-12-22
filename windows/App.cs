using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Net.Http.Json;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.Wpf;

namespace TakoWindows;

internal static class Program {
    [STAThread] static int Main(string[] args) {
        bool normal=args.Length!=2||args[0] is not ("--self-test" or "--smoke-test");
#if DESKTOP_VERIFY
        if(args.Length==2&&args[0]=="--desktop-test")normal=false;
#endif
        using var instance=normal?new Mutex(false,@"Local\Tako.Windows."+WindowContext.Tag(Environment.GetEnvironmentVariable("TAKO_HOME")??""),out _):null;
        bool occupied=false;
        try{occupied=instance!=null&&!instance.WaitOne(0);}catch(AbandonedMutexException){/* the previous instance crashed */}
        if(occupied) { MessageBox.Show("Tako 已经在运行。切回要操作的窗口，按 Ctrl+Alt+T 即可唤回。","Tako");return 0; }
        var app=new Application {ShutdownMode=ShutdownMode.OnMainWindowClose};
        try {
#if DESKTOP_VERIFY
            if(args.Length==2&&args[0]=="--desktop-test")return CompanionWindow.Exercise(app,args[1]);
#endif
            if(args.Length==2&&args[0]=="--self-test") return SelfTest.Run(app,args[1]);
            if(args.Length==2&&args[0]=="--smoke-test") {
                Directory.CreateDirectory(args[1]);int result=1;var window=new CompanionWindow();
                window.Loaded+=async(_,_)=>{try{await window.Inspect(args[1]);result=0;}catch(Exception ex){File.WriteAllText(Path.Combine(args[1],"failure.txt"),ex.ToString());}finally{window.Close();}};
                app.Run(window);return result;
            }
            app.Run(new CompanionWindow()); return 0;
        } catch(Exception ex) {
            if(args.Length==2 && args[0] is "--smoke-test" or "--self-test") File.WriteAllText(args[1]+".error",ex.ToString());
            else MessageBox.Show("Tako 没能启动："+ex.Message,"Tako");
            return 1;
        }
    }
}

internal sealed partial class CompanionWindow : Window {
    internal readonly TaskCompletionSource Ready=new(TaskCreationOptions.RunContinuationsAsynchronously);
    readonly WebView2 web=new();
    readonly TextBlock status=new() {Text="Tako 正在醒来…",Margin=new Thickness(24),FontSize=16};
    readonly HttpClient http=new() {Timeout=TimeSpan.FromSeconds(30)};
    readonly CancellationTokenSource closing=new();
    readonly Hands hands=new();
    readonly Grid layout=new();
    readonly string root=Environment.GetEnvironmentVariable("TAKO_HOME") ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Tako");
    Process? backend;
    ChildJob? job;
    Uri? address;
    GooWindow? goo;
    nint handle;
    long selection;
    bool shortcut;
    bool started;
    internal Action<bool>? SetBusy;
    readonly SemaphoreSlim posting=new(1,1);
    readonly SemaphoreSlim workers=new(2,2);
    DesktopWindow? selected,waitingForFile;
    string? candidate;
    readonly nint initialForeground=Desktop.GetForegroundWindow();
    public CompanionWindow() {
        Title="Tako"; Width=450; Height=700; MinWidth=330; MinHeight=400;
        Background=Brushes.White; FontFamily=new FontFamily("Microsoft YaHei UI");
        layout.Children.Add(web); layout.Children.Add(status); Content=layout;
        Loaded+=async (_,_)=>{if(!started){started=true;FitPanel(handle);await Start();}};
        DpiChanged+=(_,_)=>Dispatcher.BeginInvoke(()=>{FitPanel(handle);goo?.ResetPlacement();});
        Closing+=(_,_)=>{
            closing.Cancel();
            goo?.Close();
            if(shortcut)Desktop.UnregisterHotKey(handle,1);
            try{backend?.StandardInput.Close();}catch(IOException){}catch(InvalidOperationException){}
            job?.Dispose();web.Dispose();http.Dispose();
        };
        PreviewKeyDown+=(_,e)=>{
            // Leave composition and the history view to the web page.
            if(e.Key==Key.Escape&&!web.IsKeyboardFocusWithin&&Keyboard.Modifiers==ModifierKeys.None) {
                e.Handled=true;
                if(web.CoreWebView2!=null)_=web.ExecuteScriptAsync("if(document.body.classList.contains('history')) hideHistory(); else window.setOpen(false);");
                else Hide();
            }
        };
        SourceInitialized+=(_,_)=>{
            handle=new WindowInteropHelper(this).Handle;
            var source=HwndSource.FromHwnd(handle); source?.AddHook((nint h,int m,nint w,nint l,ref bool handled)=>{
                if(m==0x312&&w==1) { AttachForeground(); ShowPanel(); handled=true; } return 0;
            });
            shortcut=Desktop.RegisterHotKey(handle,1,0x0002|0x0001|0x4000,0x54);
        };
    }
    async Task Start() {
        try {
            Directory.CreateDirectory(root);
            string python=Path.Combine(AppContext.BaseDirectory,"python","python.exe");
            if(!File.Exists(python)) python=Environment.GetEnvironmentVariable("TAKO_PYTHON") ?? "python.exe";
            string script=Path.Combine(AppContext.BaseDirectory,"brain","tako_server.py");
            var start=new ProcessStartInfo(python) {UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,WorkingDirectory=root};
            start.ArgumentList.Add("-X"); start.ArgumentList.Add("utf8"); start.ArgumentList.Add(script); start.ArgumentList.Add("--with-app");
            start.Environment["PYTHONUTF8"]="1"; start.Environment["PYTHONDONTWRITEBYTECODE"]="1";
            backend=Process.Start(start) ?? throw new IOException("无法启动内置处理程序");
            job=new ChildJob(backend);
            _=Task.Run(async ()=>{ using var log=new StreamWriter(Path.Combine(root,"server.err"),false); while(await backend.StandardError.ReadLineAsync() is string line) await log.WriteLineAsync(line); });
            string? ready=await backend.StandardOutput.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(30));
            if(!Uri.TryCreate(ready,UriKind.Absolute,out address)||address.Host!="127.0.0.1") throw new IOException("处理程序未就绪，请查看应用数据目录的 server.err");
            var environment=await CoreWebView2Environment.CreateAsync(null,Path.Combine(root,"WebView2"));
            await web.EnsureCoreWebView2Async(environment);
            web.CoreWebView2.Settings.AreDevToolsEnabled=false;
            web.CoreWebView2.Settings.AreDefaultScriptDialogsEnabled=false;
            web.CoreWebView2.Settings.IsStatusBarEnabled=false;
            web.CoreWebView2.Settings.AreDefaultContextMenusEnabled=false;
            web.CoreWebView2.WebMessageReceived+=async (_,e)=>{
                if(!Uri.TryCreate(e.Source,UriKind.Absolute,out var origin)||origin.GetLeftPart(UriPartial.Authority)!=address.GetLeftPart(UriPartial.Authority)) return;
                try {
                    var message=JsonNode.Parse(e.WebMessageAsJson) as JsonObject??new();
                    if(message["droppedFiles"]!=null){
                        await AddFiles(e.AdditionalObjects.OfType<CoreWebView2File>().Select(f=>f.Path).ToArray(),message["context"]?.ToString());
                    }else await Message(message);
                } catch(Exception) when(!closing.IsCancellationRequested){Notify("这一步没有完成，请确认文件或窗口还在。");}
                  catch(Exception) when(closing.IsCancellationRequested){}
            };
            web.CoreWebView2.NavigationStarting+=(_,e)=>{ if(!Uri.TryCreate(e.Uri,UriKind.Absolute,out var target)||target.GetLeftPart(UriPartial.Authority)!=address.GetLeftPart(UriPartial.Authority)) e.Cancel=true; };
            web.CoreWebView2.NewWindowRequested+=(_,e)=>e.Handled=true;
            web.CoreWebView2.NavigationCompleted+=async (_,e)=>{
                if(!e.IsSuccess) {
                    if(!Ready.Task.IsCompleted){status.Text="面板没有打开，请重新启动 Tako。";Ready.TrySetException(new IOException("Panel failed to open."));}
                    return;
                }
                if(closing.IsCancellationRequested)return;
                try{
                status.Visibility=Visibility.Collapsed;
                await web.ExecuteScriptAsync("window.setOpen?.(true); window.setWidth?.(420);");
                if(!shortcut) await web.ExecuteScriptAsync("document.getElementById('who').title='Ctrl+Alt+T 已被占用，可直接拖动 Tako';");
                Ready.TrySetResult();
                }catch(Exception ex){if(!closing.IsCancellationRequested)Ready.TrySetException(ex);}
            };
            web.Source=address;
            goo=new GooWindow(this,hands); goo.Show();
            if(string.IsNullOrEmpty(Environment.GetEnvironmentVariable("TAKO_HOME")) && Desktop.Find(initialForeground) is { } initial)
                _=Attach(initial);
            _=Poll();
            _=WatchTarget();
        }catch(Exception ex) {
            if(closing.IsCancellationRequested)return;
            status.Text=ex is WebView2RuntimeNotFoundException?"需要 Microsoft Edge WebView2 运行时。请安装后重新打开 Tako。":"Tako 没能启动："+ex.Message;
            Ready.TrySetException(ex);
        }
    }
    Uri Endpoint(string path) => new UriBuilder(address!) {Path=path}.Uri;
    // The bundled Python HTTP handler reads exactly Content-Length. A streaming
    // JsonContent sends chunked requests and silently loses the entire body.
    async Task<HttpResponseMessage> Post(string path,object payload) {
        using var content=new ByteArrayContent(JsonSerializer.SerializeToUtf8Bytes(payload));
        content.Headers.ContentType=new System.Net.Http.Headers.MediaTypeHeaderValue("application/json");
        return await http.PostAsync(Endpoint(path),content,closing.Token);
    }
    internal async Task Attach(DesktopWindow window) {
        long version=++selection;
        waitingForFile=null;candidate=null;
        try {
            var now=await Task.Run(()=>Desktop.Find(window.Handle,hands.IncludeSelf) is { } w&&w.Pid==window.Pid&&w.Started==window.Started ? WindowContext.Read(w):null);
            if(now!=null && version==selection)await Publish(now,version);
        } catch(Exception) when(!closing.IsCancellationRequested) {Notify("现在读不到这个窗口，稍后再试。");}
          catch(OperationCanceledException) {}
    }
    async Task Publish(DesktopWindow w,long version) {
        await posting.WaitAsync(closing.Token);
        try {
            if(version!=selection||closing.IsCancellationRequested)return;
            if(address!=null) {
                using var response=await Post("/stuck",new{app=w.App,bundle=w.Bundle,title=w.Display,id=w.Id,seat=w.Seat});
                response.EnsureSuccessStatusCode();
            }
            if(version!=selection)return;
            selected=w;waitingForFile=null;hands.Attached=w.Handle;hands.AttachedId=w.Id;candidate=null;
            if(goo!=null)goo.Opacity=1;
            goo?.Follow();
            if(Ready.Task.IsCompletedSuccessfully && web.CoreWebView2!=null)
                await web.ExecuteScriptAsync("window.refreshTarget?.()");
        } finally {posting.Release();}
    }
    async Task LostTarget(DesktopWindow old,long version) {
        await posting.WaitAsync(closing.Token);
        try {
            if(version!=selection||selected?.Id!=old.Id)return;
            hands.Forget(old.Id);
            hands.AttachedId=null;hands.Attached=0;candidate=null;
            if(goo!=null)goo.Opacity=.5;
            using var response=await Post("/windowClosed",new{id=old.Id});
            response.EnsureSuccessStatusCode();
            if(version!=selection)return;
            // A closed window is never a live permission. Keep only the
            // document to recognize if the owner opens it again in this app.
            waitingForFile=old.Document!=null&&!old.WeChat&&old.Pid!=Environment.ProcessId?old:null;
            selected=null;
            if(Ready.Task.IsCompletedSuccessfully&&web.CoreWebView2!=null)
                await web.ExecuteScriptAsync("window.refreshTarget?.()");
        }finally{posting.Release();}
    }
    async Task CheckReopened(DesktopWindow old,long version) {
        var foreground=Desktop.GetForegroundWindow();
        if(foreground==0||foreground==handle||old.Document==null){candidate=null;return;}
        var match=await Task.Run(()=>{
            // No scan of unrelated windows, recents or the filesystem.
            var front=Desktop.Find(foreground);
            if(front==null||front.Bundle!=old.Bundle||
               !front.Title.Contains(Path.GetFileName(old.Document),StringComparison.OrdinalIgnoreCase))return null;
            var now=WindowContext.Read(front);
            return now.Document!=null&&old.Seat==now.Seat?now:null;
        });
        if(version!=selection||waitingForFile!=old||selected!=null)return;
        if(match==null||foreground!=Desktop.GetForegroundWindow()){candidate=null;return;}
        if(match.Id!=candidate){candidate=match.Id;return;}
        await Publish(match,++selection);
    }
    async Task WatchTarget() {
        while(!closing.IsCancellationRequested) {
            try {
                // A changed title or tab needs a second observation, not
                // another full idle interval. Never inspect background chats.
                var foreground=Desktop.GetForegroundWindow();
                int delay=candidate!=null?110:
                    selected is not { } current?(waitingForFile!=null?400:700):
                    foreground!=current.Handle&&foreground!=handle?650:
                    current.WeChat?260:WindowContext.HasTabs(current.App)?320:420;
                await Task.Delay(delay,closing.Token);
                if(selected is not { } old) {
                    if(waitingForFile is { } file)await CheckReopened(file,selection);
                    continue;
                }
                long version=selection;
                var live=await Task.Run(()=>Desktop.Find(old.Handle,hands.IncludeSelf));
                if(version!=selection)continue;
                if(live==null||live.Pid!=old.Pid||live.Started!=old.Started) {
                    candidate=null;
                    if(!Desktop.IsWindow(old.Handle)||live!=null)await LostTarget(old,version);
                    continue;
                }
                if(!live.WeChat&&live.Title==old.Title&&!WindowContext.HasTabs(live.App)){candidate=null;continue;}
                foreground=Desktop.GetForegroundWindow();
                if(foreground!=live.Handle&&foreground!=handle&&(live.WeChat||live.Title==old.Title)){
                    candidate=null;
                    continue;
                }
                var updated=await Task.Run(()=>WindowContext.Read(live));
                if(version!=selection)continue;
                if(updated.Id==old.Id){candidate=null;continue;}
                // Editing an address is not navigating. Keep the conversation
                // visible until the navigation is verifiable; Resolve still
                // rejects writes while the address is in flux.
                if(old.Document!=null && updated.Document==null && WindowContext.IsBrowser(old.App) &&
                   old.Tab==updated.Tab && old.Title==updated.Title){candidate=null;continue;}
                // Wait for two matching reads while tabs and chat headings settle.
                if(updated.Id!=candidate){candidate=updated.Id;continue;}
                await Publish(updated,version);
            }catch(OperationCanceledException) when(closing.IsCancellationRequested){return;}
             catch(Exception){candidate=null;}
        }
    }
    void Notify(string text) {
        if(!closing.IsCancellationRequested&&web.CoreWebView2!=null) _=web.ExecuteScriptAsync("showError("+JsonSerializer.Serialize(text)+",true)");
    }
    void AttachForeground() {
        if(Desktop.Find(Desktop.GetForegroundWindow()) is { } target) _=Attach(target);
        else if(hands.Attached==0) Notify("先选中要看的窗口，再按 Ctrl+Alt+T。");
    }
    readonly DesktopAI assistant=new();
    async Task<bool> AssistantCurrent(string gate,string phase,CancellationToken token) {
        using var limit=CancellationTokenSource.CreateLinkedTokenSource(token);
        limit.CancelAfter(TimeSpan.FromSeconds(1));
        using var content=new ByteArrayContent(JsonSerializer.SerializeToUtf8Bytes(new{gate,phase}));
        using var reply=await http.PostAsync(Endpoint("/native/assistant-current"),content,limit.Token).ConfigureAwait(false);
        var result=await reply.Content.ReadFromJsonAsync<JsonObject>(limit.Token).ConfigureAwait(false);
        return reply.IsSuccessStatusCode&&result?["ok"]?.GetValue<bool>()==true;
    }
    async Task<object> RunNative(JsonObject command,Action<string>? measure=null) {
        long now=DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        double remaining=(command["expires"]?.GetValue<double>()??(now/1000.0+15))*1000-now-150;
        if(remaining<=0) return new {ok=false,error="操作已过期，没有执行。"};
        using var action=CancellationTokenSource.CreateLinkedTokenSource(closing.Token);
        action.CancelAfter(TimeSpan.FromMilliseconds(Math.Min(remaining,15000)));
        var token=action.Token;
        if(command["command"]?.ToString()=="followTo") {
            var before=selection;
            var target=await Task.Run(()=>hands.Resolve(Hands.Text(command,"window")),token).WaitAsync(token);
            if(before!=selection||target==null||Desktop.GetForegroundWindow()!=target.Handle)return new{ok=false};
            await Publish(target,++selection);
            return new{ok=hands.AttachedId==target.Id};
        }
        if(!workers.Wait(0))return new {ok=false,error="窗口仍在响应上一步操作，稍后再试。"};
        var task=Task.Run(()=>{
            try{
                if(command["command"]?.ToString()=="desktopAI")
                    return assistant.Run(command,(gate,phase)=>AssistantCurrent(gate,phase,token).GetAwaiter().GetResult(),token);
                return hands.Run(command,token,measure);
            }finally{workers.Release();}
        });
        try{return await task.WaitAsync(token);}
        catch(OperationCanceledException) when(!closing.IsCancellationRequested){return new {ok=false,error="窗口响应超时，请先核对当前内容。"};}
        catch(Exception ex){return new {ok=false,error="窗口不可用："+ex.GetType().Name};}
    }
    async Task Poll() {
        while(!closing.IsCancellationRequested) {
            try {
                var command=await http.GetFromJsonAsync<JsonObject>(Endpoint("/native/next"),closing.Token);
                if(command?["id"]==null) continue;
                // UI Automation runs away from WPF's UI thread. It never injects global input.
                long began=Stopwatch.GetTimestamp();
                object result;
                long last=began;
                var stages=new System.Collections.Concurrent.ConcurrentDictionary<string,int>();
                void Mark(string stage) {
                    long now=Stopwatch.GetTimestamp();
                    stages[stage]=(int)Stopwatch.GetElapsedTime(last,now).TotalMilliseconds;
                    last=now;
                }
                try{result=await RunNative(command,command["command"]?.ToString()=="fill"?Mark:null);}
                catch(OperationCanceledException) when(!closing.IsCancellationRequested){result=new{ok=false,error="已经超时，未继续操作。"};}
                int elapsed=(int)Stopwatch.GetElapsedTime(began).TotalMilliseconds;
                using var receipt=await Post("/native/result",new{id=command["id"]!.ToString(),result,elapsed,stages});
                receipt.EnsureSuccessStatusCode();
                if(Ready.Task.IsCompletedSuccessfully)status.Visibility=Visibility.Collapsed;
            } catch(OperationCanceledException) when(closing.IsCancellationRequested) {break;}
              catch(OperationCanceledException) {continue;}
              catch(Exception ex) { if(!closing.IsCancellationRequested) {status.Text="窗口服务暂时没有响应："+ex.GetType().Name;status.Visibility=Visibility.Visible;await Task.Delay(1000);} }
        }
    }
    internal async Task AddFiles(string[] files,string? context=null) {
        var safe=files.Where(File.Exists).ToArray();
        if(safe.Length==0||web.CoreWebView2==null)return;
        ShowPanel();
        var destination=context==null?"":","+JsonSerializer.Serialize(context);
        await web.ExecuteScriptAsync("window.addFiles?.("+JsonSerializer.Serialize(safe)+destination+");");
    }
    internal void ShowPanel(string? command=null) {
        if(closing.IsCancellationRequested)return;
        if(WindowState==WindowState.Minimized)WindowState=WindowState.Normal;
        FitPanel(hands.Attached!=0?hands.Attached:handle);
        Show();Activate();
        if(web.CoreWebView2!=null) {
            // A DOM focus alone doesn't give the WebView child keyboard focus
            // after Hide()/Show() or activation through a global hotkey.
            if(IsActive)web.Focus();
            _=web.ExecuteScriptAsync("window.setOpen?.(true);"+(command??"document.getElementById('say')?.focus({preventScroll:true})"));
        }
    }
    internal void TogglePanel() {
        if(IsVisible&&WindowState!=WindowState.Minimized) Hide();
        else ShowPanel();
    }
    void FitPanel(nint anchor) {
        if(anchor==0||closing.IsCancellationRequested||WindowState!=WindowState.Normal)return;
        var work=System.Windows.Forms.Screen.FromHandle(anchor).WorkingArea;
        var dpi=VisualTreeHelper.GetDpi(this);
        MaxWidth=Math.Max(1,Math.Floor(work.Width/dpi.DpiScaleX));
        MaxHeight=Math.Max(1,Math.Floor(work.Height/dpi.DpiScaleY));
        MinWidth=Math.Min(330,MaxWidth);MinHeight=Math.Min(400,MaxHeight);
        if(double.IsFinite(Left))Left=Math.Clamp(Left,work.Left/dpi.DpiScaleX,work.Right/dpi.DpiScaleX-Math.Min(Width,MaxWidth)+.01);
        if(double.IsFinite(Top))Top=Math.Clamp(Top,work.Top/dpi.DpiScaleY,work.Bottom/dpi.DpiScaleY-Math.Min(Height,MaxHeight)+.01);
    }
    internal void FollowSide(Desktop.RECT rect) {
        if(WindowState!=WindowState.Normal)return;
        FitPanel(hands.Attached);
        var transform=PresentationSource.FromVisual(this)?.CompositionTarget?.TransformFromDevice??Matrix.Identity;
        var right=transform.Transform(new Point(rect.Right,rect.Top));
        var left=transform.Transform(new Point(rect.Left,rect.Top));
        var area=System.Windows.Forms.Screen.FromHandle(hands.Attached).WorkingArea;
        var low=transform.Transform(new Point(area.Left,area.Top));var high=transform.Transform(new Point(area.Right,area.Bottom));
        double width=Math.Min(Width,MaxWidth),height=Math.Min(Height,MaxHeight);
        double x=right.X+6;if(x+width>high.X)x=left.X-width-6;
        Left=Math.Max(low.X,Math.Min(x,high.X-width));Top=Math.Max(low.Y,Math.Min(right.Y,high.Y-height));
    }
    async Task Message(JsonObject message) {
        string Read(string key)=>message[key]?.ToString()??"";
        if(message["open"] is JsonValue open && open.TryGetValue<bool>(out var show) && !show) Hide();
        if(message["needsSetup"]!=null&&!IsVisible)ShowPanel();
        if(message["goo"]!=null)SetBusy?.Invoke(Read("goo") is "thinking" or "working");
        if(message["copy"]!=null) Clipboard.SetText(Read("copy")); // Explicit owner button only.
        if(message["openURL"]!=null && Uri.TryCreate(Read("openURL"),UriKind.Absolute,out var url)&&url.Scheme is "https" or "http") Process.Start(new ProcessStartInfo(url.AbsoluteUri){UseShellExecute=true});
        if(message["openFile"]!=null) {
            var path=Read("openFile");
            if(File.Exists(path)||Directory.Exists(path)){
                // A model-provided link can reveal a program, never execute it.
                if(File.Exists(path) && Path.GetExtension(path).ToLowerInvariant() is
                    ".exe" or ".cmd" or ".bat" or ".ps1" or ".vbs" or ".js" or ".wsf" or ".msi" or ".lnk" or ".url" or ".reg" or ".scr" or ".hta" or ".com")
                    Process.Start(new ProcessStartInfo("explorer.exe","/select,\""+path+"\""){UseShellExecute=true});
                else Process.Start(new ProcessStartInfo(path){UseShellExecute=true});
            }else Notify("文件不在原来的位置了。");
        }
        if(message["revealFile"]!=null) {
            var path=Read("revealFile");
            if(Path.IsPathFullyQualified(path) && !path.StartsWith(@"\\") && !path.StartsWith("//") &&
               path.IndexOfAny(new[]{'"','\r','\n','\0'})<0 && (File.Exists(path)||Directory.Exists(path)))
                Process.Start(new ProcessStartInfo("explorer.exe", "/select,\""+Path.GetFullPath(path)+"\""){UseShellExecute=true});
            else Notify("文件不在原来的位置了。");
        }
        if(message["goTo"]!=null) {
            var wanted=Read("goTo");
            var target=await Task.Run(()=>hands.Resolve(wanted));
            if(target!=null){Desktop.SetForegroundWindow(target.Handle);await Attach(target);}
            else Notify("没有找到原来的窗口。打开原文件后，把 Tako 拖到它上面即可接续。");
        }
        if(message["pickFiles"]!=null) {
            var dialog=new Microsoft.Win32.OpenFileDialog{Multiselect=true};
            if(dialog.ShowDialog(this)==true)await AddFiles(dialog.FileNames,message["context"]?.ToString());
        }
        if(message["chooseFolder"]!=null) {
            var dialog=new Microsoft.Win32.OpenFolderDialog();
            if(dialog.ShowDialog(this)==true) {
                using var response=await Post("/folder",new {path=dialog.FolderName,move=true});
                response.EnsureSuccessStatusCode();
                var result=await response.Content.ReadFromJsonAsync<JsonObject>();
                if(result?["error"]!=null)Notify(result["error"]!.ToString());
            }
        }
    }
    internal async Task Inspect(string output) {
        await Ready.Task.WaitAsync(TimeSpan.FromSeconds(40));
        var setup=await http.GetFromJsonAsync<JsonObject>(Endpoint("/setup"));
        await Task.Delay(500); // Let the initial HTML layout finish before capturing it.
        using var denied=await http.GetAsync(new UriBuilder(address!){Path="/state",Query=""}.Uri);
        using(var file=File.Create(Path.Combine(output,"panel.png")))await web.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png,file);
        File.WriteAllText(Path.Combine(output,"startup.json"),JsonSerializer.Serialize(new{passed=denied.StatusCode==System.Net.HttpStatusCode.Forbidden,setup,unauthenticated=(int)denied.StatusCode,cloud=false,backend=backend!.Id}));
    }
}

internal sealed class GooWindow : Window {
    readonly CompanionWindow panel; readonly Hands hands; readonly Goo drawing=new(); readonly DispatcherTimer timer;
    Desktop.RECT? lastBounds;
    double lastPanelWidth,lastPanelHeight;
    double lastScale;
    bool lastPanelVisible;
    bool dragging; Point start;
    internal GooWindow(CompanionWindow panel,Hands hands) {
        this.panel=panel;this.hands=hands;
        Width=90;Height=95;WindowStyle=WindowStyle.None;AllowsTransparency=true;Background=Brushes.Transparent;
        ShowInTaskbar=false;Topmost=true;ShowActivated=false;Content=drawing;
        Left=SystemParameters.WorkArea.Right-110;Top=SystemParameters.WorkArea.Bottom-130;
        AllowDrop=true;
        Drop+=async (_,e)=>{if(e.Data.GetData(DataFormats.FileDrop) is string[] files)await panel.AddFiles(files);};
        MouseLeftButtonDown+=(_,e)=>{start=e.GetPosition(this);dragging=false;CaptureMouse();};
        LostMouseCapture+=(_,_)=>{if(dragging&&Mouse.LeftButton==MouseButtonState.Pressed){dragging=false;lastBounds=null;}};
        MouseMove+=(_,e)=>{if(e.LeftButton!=MouseButtonState.Pressed||!IsMouseCaptured)return;var point=e.GetPosition(this);if((point-start).Length>4)dragging=true;if(dragging){Left+=point.X-start.X;Top+=point.Y-start.Y;}};
        MouseLeftButtonUp+=async (_,e)=>{
            bool moved=dragging;
            ReleaseMouseCapture();if(!moved){panel.TogglePanel();return;}
            var center=PointToScreen(e.GetPosition(this));
            var target=Desktop.Windows().Find(w=>w.Bounds.Contains(center));
            dragging=false;lastBounds=null;
            if(target!=null) await panel.Attach(target);
            else Follow();
        };
        ContextMenu=new ContextMenu();
        void Item(string title,Action action) {
            var item=new MenuItem{Header=title};
            item.Click+=(_,_)=>action();
            ContextMenu.Items.Add(item);
        }
        Item("做过的事",()=>panel.ShowPanel("window.showHistory?.()"));
        Item("模型设置",()=>panel.ShowPanel("window.chooseModel?.()"));
        ContextMenu.Items.Add(new Separator());
        Item("退出 Tako",panel.Close);
        timer=new DispatcherTimer(DispatcherPriority.Background){Interval=TimeSpan.FromMilliseconds(85)};
        panel.SetBusy=busy=>{
            drawing.Busy=busy;
            timer.Interval=TimeSpan.FromMilliseconds(busy?45:85);
        };
        timer.Tick+=(_,_)=>{Follow();if(Opacity==1)drawing.InvalidateVisual();};
        timer.Start();Closed+=(_,_)=>{timer.Stop();panel.SetBusy=null;};
    }
    internal void ResetPlacement(){lastBounds=null;Follow();}
    internal void Follow() {
        if(dragging||IsMouseCaptured||hands.Attached==0){lastBounds=null;return;}
        if(Desktop.IsIconic(hands.Attached)||!Desktop.IsWindow(hands.Attached)){Opacity=.5;lastBounds=null;return;}
        Opacity=1;
        if(Desktop.GetWindowRect(hands.Attached,out var r)) {
            double scale=VisualTreeHelper.GetDpi(this).DpiScaleX;
            if(lastBounds is { } last && last.Equals(r) && lastPanelWidth==panel.Width && lastPanelHeight==panel.Height && lastScale==scale && lastPanelVisible==panel.IsVisible)return;
            lastPanelVisible=panel.IsVisible;
            lastBounds=r;lastPanelWidth=panel.Width;lastPanelHeight=panel.Height;lastScale=scale;
            panel.FollowSide(r);
            var source=PresentationSource.FromVisual(this);var transform=source?.CompositionTarget?.TransformFromDevice??Matrix.Identity;
            var point=transform.Transform(new Point(r.Right,r.Top));
            var area=System.Windows.Forms.Screen.FromHandle(hands.Attached).WorkingArea;
            var low=transform.Transform(new Point(area.Left,area.Top));var high=transform.Transform(new Point(area.Right,area.Bottom));
            double x=Math.Max(low.X,Math.Min(point.X-35,high.X-Width));
            double y=Math.Max(low.Y,Math.Min(point.Y+35,high.Y-Height));
            // Do not obscure the model picker, title or text field when
            // there is room next to the companion panel.
            if(panel.IsVisible&&panel.WindowState==WindowState.Normal&&
               Desktop.GetWindowRect(new WindowInteropHelper(panel).Handle,out var pane)){
                var l=transform.Transform(new Point(pane.Left,pane.Top));
                var h=transform.Transform(new Point(pane.Right,pane.Bottom));
                if(x+Width>l.X&&x<h.X&&y+Height>l.Y&&y<h.Y) {
                    if(l.X-Width-4>=low.X)x=l.X-Width-4;
                    else if(h.X+Width+4<=high.X)x=h.X+4;
                }
            }
            Left=x;Top=y;
        }
    }
}
internal sealed class Goo : FrameworkElement {
    internal bool Busy;
    static readonly Brush Ink=CreateInk();
    static Brush CreateInk(){var brush=new SolidColorBrush(Color.FromRgb(24,24,28));brush.Freeze();return brush;}
    protected override void OnRender(DrawingContext dc) {
        double phase=Environment.TickCount64/(Busy?235.0:650.0), bob=Math.Sin(phase)*(Busy?4:2);
        var shape=new StreamGeometry();using(var g=shape.Open()) {
            g.BeginFigure(new Point(14,53+bob),true,true);
            g.BezierTo(new Point(8,8),new Point(76,4),new Point(77,49+bob),true,false);
            for(int i=0;i<4;i++){double x=76-i*16;g.BezierTo(new Point(x+4,82+Math.Sin(phase+i)*5),new Point(x-12,87),new Point(x-13,60+bob),true,false);}
        }
        dc.DrawGeometry(Ink,null,shape);
        dc.DrawEllipse(Brushes.White,null,new Point(35,36+bob),8,10);dc.DrawEllipse(Brushes.White,null,new Point(58,36+bob),8,10);
        dc.DrawEllipse(Brushes.Black,null,new Point(38,38+bob),3,5);dc.DrawEllipse(Brushes.Black,null,new Point(61,38+bob),3,5);
    }
}
