using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using System.Threading;
using System.Windows.Automation;

namespace TakoWindows;

// Desktop assistant adapter, independent of generic window tools. Only a signed desktop
// client, an empty task editor, an exact readback and three live acknowledgements may submit.
internal sealed class DesktopAI {
    sealed class Refused(string reason):Exception {
        internal readonly string Reason=reason;
    }
    sealed record Pair(string Prompt,DateTime When,string Stamp,string Reply) {
        public string Key=>Fingerprint(Prompt,Stamp,Reply);
    }
    sealed record Receipt(string Turn,string Account,nint Window,long Started,string Prior,int Count,string Question,DateTime Since);
    Receipt? previous;
    int locked;
#if DESKTOP_VERIFY
    internal nint Fixture;
#endif
    static string Fingerprint(params string[] values) {
        using var hash=IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        foreach(string value in values) {
            var data=Encoding.UTF8.GetBytes(value);
            hash.AppendData(Encoding.ASCII.GetBytes(data.Length.ToString(CultureInfo.InvariantCulture)+":"));
            hash.AppendData(data);
        }
        return Convert.ToHexStringLower(hash.GetHashAndReset());
    }
    static string Normalize(string value)=>value.Replace("\r\n","\n").Replace('\r','\n');

    DesktopWindow Target() {
#if DESKTOP_VERIFY
        if(Fixture!=0&&Desktop.Find(Fixture,true) is { } test&&test.Pid==Environment.ProcessId)return test;
#endif
        if(!string.IsNullOrEmpty(Environment.GetEnvironmentVariable("TAKO_HOME")))throw new Refused("unavailable");
        var windows=new List<DesktopWindow>();
        Desktop.EnumWindows((h,_)=>{
            if(!Desktop.IsWindowVisible(h))return true;
            Desktop.GetWindowThreadProcessId(h,out int pid);
            try {
                using var p=Process.GetProcessById(pid);
                if(p.ProcessName.Equals("QwenWorkCN",StringComparison.OrdinalIgnoreCase)&&Desktop.Find(h) is { } window)
                    windows.Add(window);
            }catch(Exception ex) when(ex is ArgumentException or InvalidOperationException or System.ComponentModel.Win32Exception){}
            return true;
        },0);
        if(windows.Count==0)throw new Refused("closed");
        if(windows.Count!=1)throw new Refused("ambiguous");
        var target=windows[0];
        using var process=Process.GetProcessById(target.Pid);
        string path=process.MainModule?.FileName??"";
        if(!DesktopIdentity.Qwen(path))throw new Refused("identity");
        return target;
    }

    static bool Same(DesktopWindow original) {
        if(Desktop.Find(original.Handle,true) is not { } now||now.Pid!=original.Pid||now.Started!=original.Started)return false;
        var front=Desktop.GetForegroundWindow();
        Desktop.GetWindowThreadProcessId(front,out int pid);
#if DESKTOP_VERIFY
        if(original.Pid==Environment.ProcessId)return front!=original.Handle;
#endif
        return pid!=original.Pid;
    }

    // The locale changes the suffix, not the requirement for an account label.
    internal static bool AccountMenu(string title) {
        int length=title.EndsWith("Settings",StringComparison.Ordinal)?8:
            title.EndsWith("设置",StringComparison.Ordinal)?2:0;
        if(length==0||title.Length<=length||!char.IsWhiteSpace(title[title.Length-length-1]))return false;
        string label=title[..^length].Trim();
        return label is not ("" or "System" or "General" or "Model" or "App" or "系统" or "通用" or "模型" or "应用");
    }

    sealed class Page {
        internal readonly DesktopWindow Window;
        internal string Account="";
        internal bool Busy,Blocked,Login,Home,Attached;
        readonly List<AutomationElement> fields=new(),send=new(),create=new();
        readonly List<(string Role,string Text)> parts=new();
        internal AutomationElement Field=>fields.Single();
        internal AutomationElement Send=>send.Single();
        internal bool Recognized=>Busy||(fields.Count==1&&send.Count==1);
        internal bool History=>parts.Any(p=>p.Role!="text");
        internal int Count=>parts.Count(p=>p.Role=="owner");

        internal Page(DesktopWindow window,string salt,bool probe,CancellationToken token) {
            Window=window;
            var root=AutomationElement.FromHandle(window.Handle);
            var kinds=new[]{ControlType.Button,ControlType.Edit,ControlType.ComboBox,ControlType.Document,
                            ControlType.Window,ControlType.SplitButton,ControlType.Menu}.ToList();
            if(!probe)kinds.Add(ControlType.Text);
            var condition=new OrCondition(kinds.Select(kind=>(Condition)new PropertyCondition(AutomationElement.ControlTypeProperty,kind)).ToArray());
            var list=root.FindAll(TreeScope.Descendants,condition);
            if(list.Count>1800)throw new Refused("incompatible");
            foreach(AutomationElement node in list) {
                token.ThrowIfCancellationRequested();
                var state=node.Current;
                if(state.IsPassword)continue;
                var role=state.ControlType;
                // A normal title bar exposes System Menu as a MenuItem even when closed.
                // Only an open Menu or a dialog competes with the task window.
                if(role==ControlType.Window||role==ControlType.Menu&&!state.IsOffscreen)throw new Refused("ambiguous");
                string title=state.Name??"";
                if(role==ControlType.Text) {
                    // UIA can expose both a button and a child text node with its label.
                    // Never return controls such as “处理已结束” as part of the answer.
                    var parent=TreeWalker.RawViewWalker.GetParent(node);
                    if(parent!=null&&parent.Current.ControlType==ControlType.Button)continue;
                    if(title.Length>0)parts.Add(("text",title));
                    if(title=="有什么需要我搞定的？")Home=true;
                    continue;
                }
                if(role==ControlType.Edit||role==ControlType.Document) {
                    string hint=new string((title.Length!=0?title:state.HelpText??"").Where(c=>!char.IsWhiteSpace(c)).ToArray());
                    if(hint is "添加到队列" or "Addtoqueue")Busy=true;
                    if(hint is "描述任务，输入/调用技能" or "描述任务，输入/使用技能" or "描述任务" or "Describeatask" or "Describeatask,type/forSkills") {
                        if(node.TryGetCurrentPattern(ValuePattern.Pattern,out var value)&&!((ValuePattern)value).Current.IsReadOnly)
                            fields.Add(node);
                    }
                    continue;
                }
                if(AccountMenu(title)) {
                    if(Account.Length!=0)throw new Refused("ambiguous");
                    Account=Fingerprint(salt,title);
                }
                if(role!=ControlType.Button) continue;
                switch(title) {
                    case "新任务":case "New task":if(!state.IsOffscreen)create.Add(node);break;
                    case "发送消息":case "Send message":send.Add(node);break;
                    case "停止":case "停止生成":case "停止任务":case "Stop":Busy=true;break;
                    case "登录":case "登录/注册":case "Sign in":Login=true;break;
                    case "移除附件":case "移除文件":case "删除附件":case "取消上传":case "Remove attachment":case "Remove file":Attached=true;break;
                    case "确认授权":case "允许本次":case "始终允许":case "允许一次":case "同意授权":case "Allow once":Blocked=true;break;
                    case "通用":case "通用工作台":case "General":Home=true;break;
                    case "复制":case "Copy":parts.Add(("owner",""));break;
                    case "处理已结束":case "处理完成":case "任务已完成":case "Task completed":parts.Add(("done",""));break;
                    case "复制文本":case "Copy text":parts.Add(("copy",""));break;
                }
            }
            if(Login||Account.Length==0)throw new Refused(Login?"signed_out":"incompatible");
        }

        internal Pair? Last(int skip=0) {
            int end=parts.Count;
            int user=-1;
            for(int i=0;i<=skip;i++){
                user=parts.FindLastIndex(end-1,end,p=>p.Role=="owner");
                if(user<2)return null;
                end=user;
            }
            var boundary=parts.FindIndex(user+1,p=>p.Role=="owner");
            if(boundary<0)boundary=parts.Count;
            int done=parts.FindIndex(user+1,boundary-user-1,p=>p.Role=="done");
            if(done<0||parts[user-1].Role!="text"||parts[user-2].Role!="text")return null;
            int copied=parts.FindIndex(done+1,boundary-done-1,p=>p.Role=="copy");
            if(copied<0||parts.Skip(done+1).Take(boundary-done-1).Any(p=>p.Role=="done")||
               parts.Skip(copied+1).Take(boundary-copied-1).Any(p=>p.Role=="copy"))return null;
            string stamp=parts[user-1].Text;
            if(!DateTime.TryParseExact(stamp,"yyyy-MM-dd HH:mm:ss",CultureInfo.InvariantCulture,
                                       DateTimeStyles.AssumeLocal,out var when))return null;
            string reply=string.Join("\n",parts.Skip(done+1).Take(copied-done-1).Where(p=>p.Role=="text").Select(p=>p.Text));
            return new Pair(Normalize(parts[user-2].Text),when,stamp,Normalize(reply));
        }

        internal ValuePattern Editor() {
            if(!Field.Current.IsEnabled||Field.Current.IsPassword||Field.Current.IsOffscreen||
               !Field.TryGetCurrentPattern(ValuePattern.Pattern,out var current)||((ValuePattern)current).Current.IsReadOnly)
                throw new Refused("interrupted");
            return (ValuePattern)current;
        }
        internal void Validate(string account,DesktopWindow window,bool write) {
            if(account!=Account)throw new Refused("changed");
            if(Window.Handle!=window.Handle||Window.Pid!=window.Pid||Window.Started!=window.Started)throw new Refused("interrupted");
            if(Blocked)throw new Refused("action_required");
            if(!write)return;
            if(!Same(window))throw new Refused("foreground");
            if(Busy)throw new Refused("busy");
            if(Attached)throw new Refused("draft");
            if(!Recognized||Send.Current.IsOffscreen)throw new Refused("incompatible");
        }
        internal void Empty(string account,DesktopWindow window) {
            Validate(account,window,true);
            if(Editor().Current.Value!=""||Send.Current.IsEnabled)throw new Refused("draft");
        }
        internal void NewTask(CancellationToken token) {
            // Some versions expose a sidebar icon and a text button. Both must belong to this task view.
            if(create.Count is <1 or >2)throw new Refused("ambiguous");
            var target=create[^1];
            if(!target.Current.IsEnabled||!target.TryGetCurrentPattern(InvokePattern.Pattern,out var action)||
               !Same(Window)||Editor().Current.Value!=""||Send.Current.IsEnabled)throw new Refused("interrupted");
            token.ThrowIfCancellationRequested();
            BackgroundControl.Invoke(Window,target,()=>!token.IsCancellationRequested&&Same(Window)&&
                Editor().Current.Value==""&&!Send.Current.IsEnabled&&target.Current.Name is "新任务" or "New task");
        }
    }

    internal object Run(JsonObject command, Func<string,string,bool> current,CancellationToken token) {
        var turn=Hands.Text(command,"turn");
        if(Interlocked.Exchange(ref locked,1)!=0)return new {status="busy",turn};
        try{
            string op=Hands.Text(command,"operation"),salt=Hands.Text(command,"salt"),account=Hands.Text(command,"account");
            var until=command["until"]?.GetValue<double>()??0;
            bool Valid()=>!token.IsCancellationRequested&&DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()<until*1000;
            if(!Valid()||Hands.Text(command,"provider")!="qwenwork"||salt.Length!=64||
               !double.IsFinite(until)||until*1000-DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()>15000||
               op is not ("probe" or "submit" or "read" or "open"))throw new Refused("unavailable");
            if(op=="open")return new {status=DesktopIdentity.OpenQwen(Valid)?"opening":"closed"};
            if(previous!=null&&(DateTime.Now-previous.Since).TotalSeconds>840)previous=null;
            var win=Target();
            var page=new Page(win,salt,op=="probe",token);
            if(op=="probe") {
                if(!page.Recognized)throw new Refused("incompatible");
                return new {status="ready",account=page.Account};
            }
            if(turn.Length!=32)throw new Refused("interrupted");
            if(op=="read") {
                if(previous is not { } old||old.Turn!=turn||old.Account!=account||
                   old.Window!=win.Handle||old.Started!=win.Started)throw new Refused("uncertain");
                page.Validate(account,win,false);
                if(page.Busy)return new {status="running",turn};
                var pair=page.Last();
                if(page.Count!=old.Count+1||pair==null||Fingerprint(pair.Prompt)!=old.Question||
                   (pair.When-old.Since).TotalSeconds < -8||(pair.When-DateTime.Now).TotalSeconds>8||
                   (old.Prior.Length==0?old.Count!=0:page.Last(1)?.Key!=old.Prior)){
                    if((DateTime.Now-old.Since).TotalSeconds>12||page.Count>old.Count+1)throw new Refused("uncertain");
                    return new {status="running",turn};
                }
                if(string.IsNullOrWhiteSpace(pair.Reply))throw new Refused("no_text");
                return new {status="completed",turn,text=pair.Reply,session=pair.Key};
            }
            string text=Hands.Text(command,"text"),prior=Hands.Text(command,"session"),gate=Hands.Text(command,"gate");
            if(previous?.Turn==turn||gate.Length!=64||string.IsNullOrWhiteSpace(text)||
               text.Length>32000||text.Contains('\0')||prior.Length is not (0 or 64))throw new Refused("interrupted");
            void Confirm(string phase) {
                if(!Valid()||!current(gate,phase)||!Valid())throw new Refused("interrupted");
            }
            page.Empty(account,win);
            Confirm("prepare");
            if(prior.Length==0) {
                if(page.History) {
                    if(page.Last()==null)throw new Refused("busy");
                    page.NewTask(token);
                    for(int i=0;i<14&&Valid();i++) {
                        if(token.WaitHandle.WaitOne(140))throw new Refused("interrupted");
                        try {page=new Page(Target(),salt,false,token);}
                        catch(Refused ex) when(ex.Reason=="incompatible"){continue;}
                        if(page.Home&&!page.History&&page.Recognized)break;
                    }
                }
                if(!page.Home||page.History)throw new Refused("incompatible");
            }else if(page.Last()?.Key!=prior)throw new Refused("expired");
            page.Empty(account,win);
            Confirm("write");
            var editor=page.Editor();
            if(!Same(win)||editor.Current.Value!=""||page.Send.Current.IsEnabled||!Valid())throw new Refused("draft");
            bool attempted=false;
            try {
                BackgroundControl.Write(win,page.Field,text,()=>Valid()&&Same(win)&&editor.Current.Value==""&&!page.Send.Current.IsEnabled);
                for(int i=0;i<16&&Valid();i++) {
                    if(!Same(win))throw new Refused("foreground");
                    if(Normalize(editor.Current.Value)==Normalize(text)&&page.Send.Current.IsEnabled)break;
                    if(token.WaitHandle.WaitOne(65))throw new Refused("interrupted");
                }
                var final=new Page(Target(),salt,false,token);
                final.Validate(account,win,true);
                if(!Automation.Compare(page.Field,final.Field)||!Automation.Compare(page.Send,final.Send)||
                   page.Count!=final.Count||(prior.Length==0?final.History:final.Last()?.Key!=prior)||
                   Normalize(final.Editor().Current.Value)!=Normalize(text)||!final.Send.Current.IsEnabled||
                   !final.Send.TryGetCurrentPattern(InvokePattern.Pattern,out var send))throw new Refused("interrupted");
                BackgroundControl.Invoke(win,final.Send,()=>{
                    Confirm("commit");
                    if(!Same(win)||Normalize(editor.Current.Value)!=Normalize(text)||!final.Send.Current.IsEnabled||
                       final.Send.Current.Name is not ("发送消息" or "Send message")||!Valid())throw new Refused("interrupted");
                    attempted=true;
                    previous=new Receipt(turn,account,win.Handle,win.Started,prior,page.Count,Fingerprint(Normalize(text)),DateTime.Now);
                    return true;
                });
                return new {status="accepted",turn};
            } finally {
                if(!attempted&&Valid()&&Same(win)&&Normalize(editor.Current.Value)==Normalize(text))
                    BackgroundControl.Write(win,page.Field,"",()=>Valid()&&Same(win)&&Normalize(editor.Current.Value)==Normalize(text));
            }
        } catch(Refused ex) {
            return new {status=ex.Reason,turn};
        } catch(Exception) {
            return new {status=previous?.Turn==turn?"uncertain":"interrupted",turn};
        }
        finally{Volatile.Write(ref locked,0);}
    }
}
