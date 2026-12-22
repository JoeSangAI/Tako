using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Interop;
using Microsoft.Web.WebView2.Wpf;

namespace TakoWindows;

// Build with DesktopVerify only. UI Automation operates on this process's controls.
// The optional vendor executable is checked on disk and is never started.
internal sealed partial class CompanionWindow {
    async Task CheckAssistant(string output,Dictionary<string,bool> checks) {
        string? vendor=Environment.GetEnvironmentVariable("TAKO_VERIFY_QWEN");
        if(!string.IsNullOrEmpty(vendor))
            checks["vendorSignature"]=await Task.Run(()=>DesktopIdentity.Qwen(vendor));
        checks["otherAppRejected"]=!DesktopIdentity.Qwen(Environment.ProcessPath!);
        checks["localizedAccount"]=DesktopAI.AccountMenu("Tako Settings")&&DesktopAI.AccountMenu("小林 设置")
            &&!DesktopAI.AccountMenu("Settings")&&!DesktopAI.AccountMenu("更多设置")
            &&!DesktopAI.AccountMenu("General Settings")&&!DesktopAI.AccountMenu("模型 设置");
        var stack=new StackPanel();
        var history=new StackPanel();
        var account=new Button{Content="Tako Windows Settings"};
        var create=new Button{Content="新任务"};
        var general=new Button{Content="通用"};
        var input=new TextBox{AcceptsReturn=true,Height=54};
        AutomationProperties.SetName(input,"描述任务，输入/调用技能");
        var send=new Button{Content="发送消息",IsEnabled=false};
        foreach(var child in new UIElement[]{account,create,general,history,input,send})stack.Children.Add(child);
        var window=new Window{Title="Tako Windows",Content=stack,ShowActivated=false,Width=460,Height=545,Top=30,Left=10};
        var source=Path.Combine(AppContext.BaseDirectory,"brain","windows_install.py");
        var questions=File.ReadLines(source).Where(line=>line.Contains('。')).Select(line=>line.Split('"')[1]).Take(4).ToArray();
        var answer="你在哪个窗口干活，AI 就跟到哪个窗口搭把手。";
        var submitted=new List<string>();
        int created=0;
        input.TextChanged+=(_,_)=>send.IsEnabled=input.Text.Trim().Length>0;
        create.Click+=(_,_)=>{created++;history.Children.Clear();general.Visibility=Visibility.Visible;};
        send.Click+=(_,_)=>{
            submitted.Add(input.Text);
            general.Visibility=Visibility.Collapsed;
            history.Children.Add(new TextBlock{Text=input.Text});
            history.Children.Add(new TextBlock{Text=DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss",CultureInfo.InvariantCulture)});
            history.Children.Add(new Button{Content="复制"});
            history.Children.Add(new Button{Content="处理已结束"});
            history.Children.Add(new TextBlock{Text=answer});
            history.Children.Add(new Button{Content="复制文本"});
            input.Text="";
        };
        hands.IncludeSelf=true;
        window.Show();
        try{
            await Task.Delay(320);
            var hwnd=new WindowInteropHelper(window).Handle;
            assistant.Fixture=hwnd;
            var front=Desktop.GetForegroundWindow();
            string salt=Convert.ToHexStringLower(RandomNumberGenerator.GetBytes(32));
            async Task<JsonNode> Probe(){
                var result=await RunNative(new JsonObject{["command"]="desktopAI",["provider"]="qwenwork",
                    ["operation"]="probe",["salt"]=salt,["until"]=DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()/1000.0+5});
                return JsonSerializer.SerializeToNode(result)!;
            }
            var ready=await Probe();
            var seal=ready["account"]?.ToString();
            checks["bound"]=ready["status"]?.ToString()=="ready"&&seal?.Length==64;
            if(!checks["bound"]){
                var roles=await Task.Run(()=>string.Join(" ",AutomationElement.FromHandle(hwnd)
                    .FindAll(TreeScope.Descendants,System.Windows.Automation.Condition.TrueCondition).Cast<AutomationElement>()
                    .Where(e=>e.Current.ProcessId==Environment.ProcessId)
                    .Select(e=>e.Current.ControlType.ProgrammaticName+":"+e.Current.Name).Take(40)));
                throw new InvalidOperationException("Probe "+ready["status"]+" "+roles);
            }
            var home=Path.Combine(output,"home");
            File.WriteAllText(Path.Combine(home,"brain.json"),JsonSerializer.Serialize(new{kind="acp",agent="qwenwork",profile="client",salt,account=seal}));
            var doc=new Window{Title=source,Content=new TextBox{Text=questions[0]},Width=420,Height=200,Left=20,Top=70,ShowActivated=false};
            doc.Show();
            try{
                await Task.Delay(200);
                var target=Desktop.Find(new WindowInteropHelper(doc).Handle,true)!;
                await Attach(target);
                doc.Activate();
                await Task.Delay(480);
                front=Desktop.GetForegroundWindow();
                checks["targetBehind"]=front!=hwnd;
                async Task<string> Ask(string message) {
                    var state=await State();
                    int n=state["events"]!.AsArray().Count;
                    var accepted=await Request("/ask",new{text=message,gen=state["gen"]!.GetValue<int>()});
                    if(accepted["ok"]?.GetValue<bool>()!=true)throw new InvalidOperationException("Stale panel");
                    for(int i=0;i<130;i++){
                        await Task.Delay(120);
                        var now=await State();
                        if(now["busy"]?.GetValue<bool>()==true||now["events"]!.AsArray().Count<=n)continue;
                        var error=now["error"]?.ToString();
                        if(!string.IsNullOrEmpty(error))return error;
                        if(now["events"]!.AsArray().Skip(n).Any(e=>e?["text"]?.ToString()==answer))return answer;
                    }
                    throw new TimeoutException("Panel did not settle");
                }
                // ValuePattern on a WPF TextBox can activate the window. Never continue in that case.
                var opening=await Ask(questions[0]);
                bool taken=Desktop.GetForegroundWindow()==hwnd;
                checks["protectForeground"]=taken ? submitted.Count==0&&input.Text==questions[0] :
                    opening==answer&&submitted.SequenceEqual(questions.Take(1));
                if(!taken&&opening==answer) {
                    // The transcript deliberately changes below. Reject this previous session first.
                    history.Children.Clear();
                    checks["displacedSession"]=(await Ask(questions[1])).Contains("别的任务")&&submitted.Count==1;
                }
                input.Text="";
                doc.Activate();
                // Also exercise Chromium's real accessibility provider. Nothing navigates off this page.
                using var page=new WebView2();
                window.Content=page;
                await page.EnsureCoreWebView2Async(web.CoreWebView2.Environment);
                var loaded=new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
                page.NavigationCompleted+=(_,result)=>loaded.TrySetResult(result.IsSuccess);
                page.NavigateToString("""
                    <!doctype html><html lang="zh"><meta charset="utf-8"><title>千问办公</title>
                    <button id="account">Tako Windows Settings</button><button id="newTask">新任务</button>
                    <button id="general">通用</button><div id="reply"></div>
                    <textarea id="field" aria-label="描述任务，输入/调用技能"></textarea>
                    <button id="commit" disabled>发送消息</button>
                    <script>
                    let sent=[], created=0;
                    const $=id=>document.getElementById(id);
                    $('newTask').onclick=()=>{created++; $('reply').replaceChildren(); $('general').hidden=false;};
                    function statusChanged(){ $('commit').disabled=!$('field').value.trim(); }
                    $('field').oninput=statusChanged;
                    function line(value,tag='p'){const node=document.createElement(tag);node.textContent=value;$('reply').append(node);}
                    $('commit').onclick=()=>{
                      const text=$('field').value;
                      if(!text.trim())return;
                      sent.push(text); $('general').hidden=true;
                      let local=new Date(Date.now()-new Date().getTimezoneOffset()*60000);
                      line(text);line(local.toISOString().slice(0,19).replace('T',' '));
                      line('复制','button');line('处理已结束','button');
                      line('你在哪个窗口干活，AI 就跟到哪个窗口搭把手。');line('复制文本','button');
                      $('field').value='';statusChanged();
                    };
                    window.inspect=()=>({created,sent,empty:!$('field').value,enabled:!$('commit').disabled});
                    </script></html>
                    """);
                checks["webTask"]=await loaded.Task.WaitAsync(TimeSpan.FromSeconds(10));
                async Task<JsonObject> InspectTask()=>JsonNode.Parse(await page.ExecuteScriptAsync("window.inspect()"))!.AsObject();
                async Task<bool> Count(int expected,int newTasks=0){
                    var s=await InspectTask();
                    return s["created"]!.GetValue<int>()==newTasks &&
                        s["sent"]!.AsArray().Select(x=>x!.ToString()).SequenceEqual(questions.Take(expected));
                }
                async Task Change(string script){
                    await page.ExecuteScriptAsync(script);
                    await Task.Delay(240);
                }
                await Task.Delay(450);
                doc.Activate();
                await Task.Delay(180);
                var client=await Probe();
                if(client["status"]?.ToString()!="ready"){
                    await Task.Delay(500);
                    client=await Probe();
                }
                checks["chromium"]=client["status"]?.ToString()=="ready"&&client["account"]?.ToString()==seal;
                if(!checks["chromium"]){
                    string roles=await Task.Run(()=>string.Join(" ",AutomationElement.FromHandle(hwnd)
                        .FindAll(TreeScope.Descendants,System.Windows.Automation.Condition.TrueCondition).Cast<AutomationElement>()
                        .Select(e=>e.Current.ControlType.ProgrammaticName+":"+e.Current.Name).Take(40)));
                    throw new InvalidOperationException("Chromium "+client["status"]+" "+roles);
                }
                front=Desktop.GetForegroundWindow();
                var first=await Ask(questions[0]);
                checks["oneSubmit"]=first==answer&&await Count(1);
                if(!checks["oneSubmit"])throw new InvalidOperationException("Panel "+first+" foreground="+(Desktop.GetForegroundWindow()==hwnd)+" "+(await InspectTask()).ToJsonString());
                checks["followup"]=await Ask(questions[1])==answer&&await Count(2);
                await Change("$('field').value="+JsonSerializer.Serialize(questions[0])+";statusChanged()");
                checks["keepsDraft"]=(await Ask(questions[2])).Contains("草稿")&&await Count(2)&&
                    (await InspectTask())["empty"]?.GetValue<bool>()==false;
                await Change("$('field').value='';statusChanged();line('移除文件','button')");
                checks["keepsAttachment"]=(await Ask(questions[2])).Contains("草稿")&&await Count(2);
                await Change("$('reply').lastChild.remove();line('允许本次','button')");
                checks["noPermission"]=(await Ask(questions[2])).Contains("确认")&&await Count(2);
                await Change("$('reply').lastChild.remove();$('account').textContent='Tako Windows 设置'");
                checks["accountSwitch"]=(await Ask(questions[2])).Contains("账号")&&await Count(2);
                await Change("$('account').textContent='Tako Windows Settings'");
                checks["freshTask"]=await Ask(questions[2])==answer&&await Count(3,1);
                await Change("$('field').setAttribute('aria-label','草稿')");
                checks["unknownField"]=(await Probe())["status"]?.ToString()=="incompatible"&&await Count(3,1);
                checks["background"]=front!=hwnd&&Desktop.GetForegroundWindow()==front;
            }finally{doc.Close();}
        }finally{assistant.Fixture=0;window.Close();hands.IncludeSelf=false;}
    }
}
