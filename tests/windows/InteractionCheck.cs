using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Interop;

namespace TakoWindows;

internal sealed partial class CompanionWindow {
    static bool Success(JsonNode result)=>result["ok"]?.GetValue<bool>()==true;
    async Task<JsonNode> Action(string command, DesktopWindow target, JsonObject? step=null,
        string? text=null,string? field=null,bool confirmed=false) =>
        JsonSerializer.SerializeToNode(await RunNative(new JsonObject{
            ["command"]=command,["window"]=target.Id,["text"]=text,["field"]=field,["step"]=step,["confirmed"]=confirmed
        }))!;

    // Isolated local page. None of the buttons has an action, a form or a network destination.
    async Task CheckPage(string output,Dictionary<string,bool> checks) {
        string edge=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86),@"Microsoft\Edge\Application\msedge.exe");
        var path=Path.Combine(output,"Tako-"+Guid.NewGuid().ToString("N")[..10]+".html");
        string name=Path.GetFileName(path);
        string content=File.ReadLines(Path.Combine(AppContext.BaseDirectory,"brain","windows_install.py")).First();
        File.WriteAllText(path,"<!doctype html><meta charset=utf-8><meta http-equiv='Content-Security-Policy' content=\"default-src 'none'\">"+
            "<title>"+name+"</title><h1>Tako Windows</h1>"+
            "<label>搜索<input type=search></label><label>草稿<textarea rows=3></textarea></label><label>密码<input type=password></label>"+
            "<p><button>发送</button> <button>发 送</button> <button>支付</button> <button>下单</button> <button>结账</button> <button>提交</button></p>");
        var start=new ProcessStartInfo(edge){UseShellExecute=false};
        foreach(var arg in new[]{"--user-data-dir="+Path.Combine(output,"Page"),"--no-first-run","--no-default-browser-check",
            "--disable-sync","--disable-background-networking","--new-window",path})start.ArgumentList.Add(arg);
        using var browser=Process.Start(start)??throw new InvalidOperationException("Edge did not open the isolated page");
        try {
            DesktopWindow? win=null;
            for(int i=0;i<48&&win==null;i++){
                await Task.Delay(220);
                win=Desktop.Windows().SingleOrDefault(w=>w.App.Equals("msedge",StringComparison.OrdinalIgnoreCase)&&w.Title.Contains(name));
            }
            if(win==null)throw new InvalidOperationException("Local test page did not open.");
            await Task.Delay(550);
            var target=await Task.Run(()=>WindowContext.Read(win));
            if(target.Document!=path)throw new InvalidOperationException("Could not verify the local test page");
            await Attach(target);
            var read=await Action("look",target);
            string controls=read["elements"]?.ToString()??"";
            checks["webLook"]=Success(read)&&controls.Contains("草稿");
            checks["passwordNoCapture"]=Success(read)&&read["image"]==null;
            var errors=new Dictionary<string,string?>();
            int Index(string label) {
                var btn=Regex.Match(controls,@"(?m)^(\d+) ControlType\.Button "+Regex.Escape(label)+@" \(");
                return btn.Success?int.Parse(btn.Groups[1].Value):0;
            }
            foreach(var label in new[]{"发送","发 送","支付","下单","结账","提交"}){
                int number=Index(label);
                bool send=label.Replace(" ","")=="发送";
                var r=await Action("step",target,new(){["action"]="click",["ref"]=number},confirmed:send);
                checks[label]=number>0&&!Success(r)&&(send?r["refused"]?.GetValue<bool>()==true:r["needs"]!=null);
                if(!checks[label])errors[label]=number==0?"no element":r["error"]?.ToString()??"did not stop";
            }
            var more=await Action("look",target);
            int stale=Index("提交");
            var old=await Action("step",target,new(){["action"]="click",["ref"]=stale});
            checks["oldControlRejected"]=stale>0&&Success(more)&&!Success(old)&&old["needs"]==null;
            var noField=await Action("fill",target,text:content);
            checks["ambiguousForm"]=!Success(noField);
            var pw=await Action("fill",target,text:content,field:"密码");
            checks["noPassword"]=!Success(pw);
            var edit=await Action("fill",target,text:content,field:"草稿");
            var after=await Action("look",target);
            checks["fieldByName"]=Success(edit)&&after["elements"]?.ToString().Contains(content)==true;
            if(!checks["fieldByName"])errors["edit"]=edit["error"]?.ToString();
            if(!checks["webLook"])errors["look"]=read["error"]?.ToString();
            if(checks["fieldByName"]&&File.Exists(Path.Combine(output,"timing"))) {
                var samples=new List<Dictionary<string,long>>();
                var source=Path.Combine(AppContext.BaseDirectory,"brain","windows_install.py");
                bool ok=true;
                foreach(var line in File.ReadLines(source).Where(l=>l.Trim().Length>10).Take(30)) {
                    var metrics=new Dictionary<string,long>();
                    var timer=Stopwatch.StartNew();
                    long last=0;
                    var cmd=new JsonObject{["command"]="fill",["window"]=target.Id,["field"]="草稿",["text"]=line};
                    var result=await RunNative(cmd,phase=>{
                        long now=timer.ElapsedMilliseconds;
                        metrics[phase]=now-last;
                        last=now;
                    });
                    metrics["total"]=timer.ElapsedMilliseconds;
                    samples.Add(metrics);
                    ok&=Success(JsonSerializer.SerializeToNode(result)!);
                    if(!ok)break;
                }
                checks["edgeRepeated"]=ok&&samples.Count==30;
                File.WriteAllText(Path.Combine(output,"page-timing.json"),JsonSerializer.Serialize(samples));
            }
            File.WriteAllText(Path.Combine(output,"page.json"),JsonSerializer.Serialize(new{errors,count=controls.Length,
                fields=Regex.Matches(controls,"ControlType.Edit ").Count,buttons=Regex.Matches(controls,"ControlType.Button ").Count}));
        }finally{
            browser.Refresh();
            if(!browser.HasExited&&browser.MainWindowHandle!=0)browser.CloseMainWindow();
            for(int wait=0;wait<16&&!browser.HasExited;wait++)await Task.Delay(140);
        }
    }
    // A private WPF window exercises the real chat-heading and draft checks.
    // This never starts or connects to a messaging application.
    async Task CheckChat(string output,Dictionary<string,bool> checks) {
        var header=new TextBlock{Text=Path.GetFileName(output),Margin=new Thickness(8)};
        var duplicate=new TextBlock{Text=header.Text,Visibility=Visibility.Collapsed};
        AutomationProperties.SetAutomationId(header,"chat_title");
        AutomationProperties.SetAutomationId(duplicate,"ChatName");
        var search=new TextBox{Height=26,Margin=new Thickness(5)};
        AutomationProperties.SetName(search,"搜索");
        var editor=new TextBox{Height=84,Margin=new Thickness(5),AcceptsReturn=true};
        AutomationProperties.SetName(editor,"输入");
        var button=new Button{Content="发送",Height=30};
        int sends=0;button.Click+=(_,_)=>sends++;
        var view=new DockPanel();
        foreach(var child in new FrameworkElement[]{header,duplicate,search,button,editor}){
            DockPanel.SetDock(child,child==button||child==editor?Dock.Bottom:Dock.Top);
            view.Children.Add(child);
        }
        view.Children.Add(new Border());
        var chat=new Window{Title="Tako Windows",Width=410,Height=390,Content=view,ShowActivated=false,Left=30,Top=60};
        hands.IncludeSelf=true;
        chat.Show();
        try{
            var handleChat=new WindowInteropHelper(chat).Handle;
            Desktop.IsolatedChat=handleChat;
            await Task.Delay(250);
            var live=Desktop.Find(handleChat,true)!;
            await Attach(live);
            string first=header.Text;
            string body="Tako Windows\n"+Path.GetFileName(AppContext.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar));
            var state=await State();
            var generation=state["gen"]!.GetValue<int>();
            bool DraftIs(string value)=>editor.Text.Replace("\r\n","\n")==value;
            checks["chatHeading"]=state["chat"]?.ToString()==first;
            var filled=await Request("/fill",new{text=body,gen=generation});
            checks["chatFilled"]=Success(filled)&&DraftIs(body);
            checks["chatSearchUntouched"]=search.Text=="";
            var again=await Request("/fill",new{text=body,gen=generation});
            checks["chatIdempotent"]=Success(again)&&DraftIs(body);
            var other=await Request("/fill",new{text=first,gen=generation});
            checks["chatProtectDraft"]=!Success(other)&&DraftIs(body);
            editor.Clear();
            var oldId=hands.AttachedId;
            header.Text=first+" Windows";
            var raced=await Request("/fill",new{text=body,gen=generation});
            checks["chatRace"]=!Success(raced)&&DraftIs("");
            for(int i=0;i<36&&hands.AttachedId==oldId;i++)await Task.Delay(105);
            checks["chatDetectedSwitch"]=hands.AttachedId!=oldId&&(await State())["chat"]?.ToString()==header.Text;
            var wrong=await Request("/fill",new{text=body,chat=first,gen=(await State())["gen"]!.GetValue<int>()});
            checks["chatRequiresExactName"]=!Success(wrong)&&DraftIs("");
            var current=await Task.Run(()=>WindowContext.Read(live));
            duplicate.Visibility=Visibility.Visible;
            await Task.Delay(200);
            var ambiguous=await Task.Run(()=>WindowContext.Read(live));
            checks["chatMultipleHeaders"]=ambiguous.Conversation==null&&!Success(await Action("fill",current,text:body))&&DraftIs("");
            duplicate.Visibility=Visibility.Collapsed;
            header.Visibility=Visibility.Collapsed;
            await Task.Delay(200);
            var missing=await Task.Run(()=>WindowContext.Read(live));
            checks["chatNoHeader"]=missing.Conversation==null&&!Success(await Action("fill",missing,text:body))&&DraftIs("");
            checks["chatNoReadingWithoutHeader"]=!Success(await Action("look",missing));
            header.Text=first;
            header.Visibility=Visibility.Visible;
            for(int i=0;i<38&&hands.AttachedId!=oldId;i++)await Task.Delay(105);
            checks["chatRecovers"]=hands.AttachedId==oldId&&(await State())["chat"]?.ToString()==first;
            checks["chatNoSend"]=sends==0&&search.Text=="";
            File.WriteAllText(Path.Combine(output,"chat.json"),JsonSerializer.Serialize(new{
                sends,filled=filled["error"]?.ToString(),again=again["error"]?.ToString(),other=other["error"]?.ToString(),
                raced=raced["error"]?.ToString(),wrong=wrong["error"]?.ToString()}));
        }finally{
            Desktop.IsolatedChat=0;
            hands.IncludeSelf=false;
            chat.Close();
        }
    }
    async Task CheckTabs(string output,Dictionary<string,bool> checks,string picture) {
        var edge=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86),@"Microsoft\Edge\Application\msedge.exe");
        var name="Tako 窗口 "+Guid.NewGuid().ToString("N")[..10]+".png";
        bool literal=File.Exists(Path.Combine(output,"percent"));
        if(literal)name=name.Replace(" ","%20");
        string Copy(string folder) {
            var dir=Directory.CreateDirectory(Path.Combine(output,folder));
            string dest=Path.Combine(dir.FullName,name);File.Copy(picture,dest);
            if(literal)File.Copy(picture,dest.Replace("%20"," "));
            return dest;
        }
        string a=Copy("窗口 A"),b=Copy("窗口 B");
        var start=new ProcessStartInfo(edge){UseShellExecute=false};
        foreach(var arg in new[]{"--user-data-dir="+Path.Combine(output,"SameTitleTabs"),"--no-first-run","--no-default-browser-check",
            "--disable-sync","--disable-background-networking","--new-window",a,b})start.ArgumentList.Add(arg);
        using var browser=Process.Start(start)??throw new InvalidOperationException("Edge did not open");
        try{
            DesktopWindow? win=null;
            for(int i=0;i<45&&win==null;i++){
                await Task.Delay(240);
                win=Desktop.Windows().SingleOrDefault(w=>w.App.Equals("msedge",StringComparison.OrdinalIgnoreCase)&&w.Title.Contains(name));
            }
            if(win==null)throw new InvalidOperationException("Edge did not open the local images");
            await Task.Delay(500);
            var first=await Task.Run(()=>WindowContext.Read(win));
            for(int i=0;i<10&&first.Document!=a&&first.Document!=b;i++) {
                await Task.Delay(150);
                first=await Task.Run(()=>WindowContext.Read(Desktop.Find(win.Handle)!));
            }
            if(first.Document!=a&&first.Document!=b)throw new InvalidOperationException("The local tab was not identified.");
            var second=first.Document==a?b:a;
            await Attach(first);
            var state=await State();
            await Request("/ask",new{text="🐙",gen=state["gen"]!.GetValue<int>()});
            await Task.Delay(280);
            var times=new List<long>();
            for(int r=0;r<6;r++){
                if(Desktop.Find(win.Handle)?.Pid!=win.Pid)throw new InvalidOperationException("The isolated Edge window changed.");
                await Task.Run(()=>{
                    var root=AutomationElement.FromHandle(win.Handle);
                    var tabs=root.FindAll(TreeScope.Descendants,new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.TabItem))
                        .Cast<AutomationElement>().Where(t=>t.Current.Name.Contains(name)).ToArray();
                    if(tabs.Length!=2)throw new InvalidOperationException("Expected exactly two isolated tabs, found "+tabs.Length);
                    var item=tabs.Select(t=>(SelectionItemPattern)t.GetCurrentPattern(SelectionItemPattern.Pattern)).Single(t=>!t.Current.IsSelected);
                    item.Select();
                });
                string expected=r%2==0?second:first.Document;
                var clock=Stopwatch.StartNew();
                for(int i=0;i<80&&selected?.Document!=expected;i++)await Task.Delay(50);
                times.Add(clock.ElapsedMilliseconds);
                var now=await State();
                int count=(now["events"] as JsonArray)?.Count??-1;
                checks["tab"+(r+1)]=selected?.Handle==win.Handle&&selected.Document==expected&&count==(r%2==0?0:2);
                if(!checks["tab"+(r+1)])break;
            }
            checks["tabsStayInFront"]=Desktop.GetForegroundWindow()==win.Handle;
            File.WriteAllText(Path.Combine(output,"tabs.json"),JsonSerializer.Serialize(times));
        } finally{
            browser.Refresh();
            if(!browser.HasExited&&browser.MainWindowHandle!=0)browser.CloseMainWindow();
            for(int wait=0;wait<20&&!browser.HasExited;wait++)await Task.Delay(130);
        }
    }
}
