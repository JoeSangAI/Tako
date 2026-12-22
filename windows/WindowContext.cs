using System;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Windows.Automation;

namespace TakoWindows;

// An open window is permission to work on that exact target. A file identity
// can bring back the conversation, but never re-direct an in-flight write.
internal static class WindowContext {
    internal static string Tag(string text) =>
        Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(text)))[..24];
    static readonly Regex Absolute = new(@"^[a-zA-Z]:[\\/]",RegexOptions.CultureInvariant);
    internal static string Clean(string title) => title.Trim().TrimStart('*','●').TrimStart();
    internal static string? LocalPath(string value) {
        var path=Clean(value).Trim('"');
        if(!Absolute.IsMatch(path)||path.Length>1024||path.IndexOfAny(new[]{'\r','\n','\0'})>=0||path.AsSpan(2).Contains(':'))return null;
        try {
            if(new DriveInfo(path[..1]).DriveType!=DriveType.Fixed)return null;
            return File.Exists(path)?Path.GetFullPath(path):null;
        }catch(Exception e) when(e is IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException){return null;}
    }
    static string? FileAddress(string value) {
        if(value.StartsWith("file:",StringComparison.OrdinalIgnoreCase)) {
            if(!Uri.TryCreate(value,UriKind.Absolute,out var uri)||!uri.IsFile||uri.IsUnc||!string.IsNullOrEmpty(uri.Host))return null;
            return LocalPath(uri.LocalPath); // Already unescaped by System.Uri.
        }
        // Chromium can omit file:/// yet keep URI escaping, including %20
        // in an otherwise Chinese path. Decode exactly once and still require
        // a real local file matching the live title and selected tab.
        if(!Absolute.IsMatch(value)||value.Length>4096)return null;
        if(value.Contains('%')) {
            if(Regex.IsMatch(value,@"%(?:2f|5c|00)",RegexOptions.IgnoreCase))return null;
            return LocalPath(Uri.UnescapeDataString(value));
        }
        return LocalPath(value);
    }
    static string? DocumentName(string title) {
        string name=Clean(title);
        var path=LocalPath(name);
        if(path!=null)return path;
        int split=name.LastIndexOf(" - ",StringComparison.Ordinal);
        return split>0?LocalPath(name[..split]):null;
    }
    internal static bool IsBrowser(string app)=>app.ToLowerInvariant() is "chrome" or "msedge" or "brave" or "vivaldi";
    internal static bool HasTabs(string app)=>IsBrowser(app)||app.Equals("Notepad",StringComparison.OrdinalIgnoreCase);
    static DesktopWindow WithActiveTab(DesktopWindow w) {
        var root=AutomationElement.FromHandle(w.Handle);
        bool browser=IsBrowser(w.App);
        var tab=root.FindFirst(TreeScope.Descendants,new AndCondition(
            new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.TabItem),
            new PropertyCondition(SelectionItemPattern.IsSelectedProperty,true)));
        // Only the selected tab matters. A document with the same name in a
        // different folder or on a hidden tab must not inherit a pending fill.
        string? tabKey=null;
        string? document=null;
        if(tab!=null&&!tab.Current.IsOffscreen) {
            tabKey=string.Join(".",tab.GetRuntimeId());
            if(!browser) document=LocalPath(tab.Current.HelpText??"");
        }
        if(browser) {
            // The native address field, never a page input claiming to be a file.
            var bar=root.FindFirst(TreeScope.Descendants,new AndCondition(
                new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.Edit),
                new PropertyCondition(AutomationElement.ClassNameProperty,"OmniboxViewViews")));
            if(bar!=null&&!bar.Current.HasKeyboardFocus&&!bar.Current.IsPassword&&!bar.Current.IsOffscreen&&
                bar.TryGetCurrentPattern(ValuePattern.Pattern,out var value))
                document=FileAddress(((ValuePattern)value).Current.Value);
        }
        if(document!=null) {
            string basename=Path.GetFileName(document);
            if(!w.Title.Contains(basename,StringComparison.OrdinalIgnoreCase)||
               (tab!=null&&!tab.Current.Name.Contains(basename,StringComparison.OrdinalIgnoreCase)))
                document=null;
        }
        return w with{Document=document,Tab=tabKey};
    }
    static string? Chat(DesktopWindow w) {
        var root=AutomationElement.FromHandle(w.Handle);
        var condition=new OrCondition(new[]{"chatName","chat_title","ChatName","chatTitle","chat_name","ChatTitle"}
            .Select(id=>(Condition)new PropertyCondition(AutomationElement.AutomationIdProperty,id)).ToArray());
        var headers=root.FindAll(TreeScope.Descendants,condition).Cast<AutomationElement>()
            .Where(e=>!e.Current.IsOffscreen&&!e.Current.IsPassword&&e.Current.ControlType==ControlType.Text)
            .Where(e=>e.Current.BoundingRectangle.Top<w.Bounds.Top+w.Bounds.Height*.35)
            .Select(e=>e.Current.Name.Trim()).Where(x=>x.Length is >0 and <128&&!x.Contains('\n')).Take(2).ToArray();
        return headers.Length==1?headers[0]:null;
    }
    internal static DesktopWindow Read(DesktopWindow w) {
        try {
            if(w.WeChat)return w with{Conversation=Chat(w)};
            if(HasTabs(w.App))return WithActiveTab(w);
            return w with{Document=DocumentName(w.Title)};
        }catch(Exception e) when(e is ElementNotAvailableException or InvalidOperationException or System.Runtime.InteropServices.COMException or ArgumentException) {
            return w with{Document=null,Conversation=null,Tab=null};
        }
    }
}
