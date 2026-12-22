using System;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Automation;

namespace TakoWindows;
internal static class SelfTest {
    internal static int Run(Application app,string output) {
        Directory.CreateDirectory(output);
        var field=new TextBox{Text="Tako Windows",Margin=new Thickness(20),MinHeight=40};
        AutomationProperties.SetAutomationId(field,"Draft");
        var send=new Button{Content="发送",Margin=new Thickness(20)};
        var password=new PasswordBox{Margin=new Thickness(20)};
        int sends=0;send.Click+=(_,_)=>sends++;
        var content=new StackPanel();content.Children.Add(new TextBlock{Text="Tako · Windows 隔离验收",FontSize=24,Margin=new Thickness(20)});content.Children.Add(field);content.Children.Add(password);content.Children.Add(send);content.Children.Add(new Goo{Width=90,Height=95});
        var window=new Window{Title="Tako Windows Self Test",Width=500,Height=420,Content=content,Background=Brushes.White};
        int result=1;
        window.ContentRendered+=async (_,_)=>{
            try {
                var handle=new WindowInteropHelper(window).Handle;
                var hands=new Hands{IncludeSelf=true,Attached=handle};
                var live=Desktop.Find(handle,true);
                File.WriteAllText(Path.Combine(output,"diagnostic.json"),JsonSerializer.Serialize(new{visible=Desktop.IsWindowVisible(handle),iconic=Desktop.IsIconic(handle),id=live?.Id}));
                if(live==null)throw new InvalidOperationException("Test window not visible to the desktop");
                string id=hands.AttachedId=live.Id;
                JsonNode Run(string command,JsonObject? step=null,string? text=null,string? label=null) =>
                    JsonSerializer.SerializeToNode(hands.Run(new JsonObject{["window"]=id,["command"]=command,["step"]=step,["confirmed"]=true,["text"]=text,["field"]=label}))!;
                bool Ok(JsonNode node)=>node["ok"]?.GetValue<bool>()==true;
                var report=await Task.Run(()=>{
                    var look=Run("look");
                    var elements=look["elements"]?.ToString()??"";
                    var button=Regex.Match(elements,@"(?m)^(\d+) ControlType\.Button 发送 ");
                    var filled=Run("fill",text:"Tako Windows 后台填入核对");
                    var blocked=Run("step",new(){["action"]="click",["ref"]=button.Groups[1].Value});
                    var enter=Run("step",new(){["action"]="key",["keys"]="return"});
                    var wrongField=Run("fill",text:window.GetType().Name,label:"Password");
                    var duplicate=Run("fill",text:"Tako Windows 后台填入核对",label:"Draft");
                    var pw=AutomationElement.FromHandle(handle).FindFirst(TreeScope.Descendants,new PropertyCondition(AutomationElement.IsPasswordProperty,true));
                    bool noPassword=pw!=null&&!Ok(JsonSerializer.SerializeToNode(hands.Fill(live,"Tako",pw))!);
                    return new {look,filled,blocked,enter,wrongField,duplicate,noPassword,hasButton=button.Success,read=elements.Contains("Tako Windows")};
                });
                string doc=Path.Combine(AppContext.BaseDirectory,"brain","side.html");
                window.Title=doc;
                var stale=await Task.Run(()=>Run("fill",text:"Tako Windows"));
                var first=WindowContext.Read(Desktop.Find(handle,true)!);
                var other=new Window{Title=doc,Width=320,Height=180,ShowActivated=false};
                other.Show();
                var otherId=new WindowInteropHelper(other).Handle;
                var reopened=WindowContext.Read(Desktop.Find(otherId,true)!);
                bool ambiguous=hands.Resolve(first.Seat)==null;
                window.Title="Tako Windows Self Test";
                bool sameFile=first.Document==doc && first.Seat==reopened.Seat&&first.Id!=reopened.Id&&hands.Resolve(first.Seat)?.Id==reopened.Id;
                other.Close();
                await Task.Delay(180);
                bool passed=Ok(report.look)&&report.read&&Ok(report.filled)&&Ok(report.duplicate)&&!Ok(report.wrongField)&&report.noPassword&&
                    report.hasButton&&!Ok(report.blocked)&&report.blocked["refused"]?.GetValue<bool>()==true&&!Ok(report.enter)&&
                    !Ok(stale)&&sameFile&&ambiguous&&password.SecurePassword.Length==0&&sends==0&&field.Text=="Tako Windows 后台填入核对";
                File.WriteAllText(Path.Combine(output,"native.json"),JsonSerializer.Serialize(new{passed,report,sends,field=field.Text,sameFile,ambiguous,staleRejected=!Ok(stale)},new JsonSerializerOptions{WriteIndented=true}));
                var bitmap=new RenderTargetBitmap((int)window.ActualWidth,(int)window.ActualHeight,96,96,PixelFormats.Pbgra32);bitmap.Render(window);var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using(var file=File.Create(Path.Combine(output,"native.png")))encoder.Save(file);
                result=passed?0:1;
            }catch(Exception ex){File.WriteAllText(Path.Combine(output,"failure.txt"),ex.ToString());}
            window.Close();
        };
        app.Run(window);return result;
    }
}
