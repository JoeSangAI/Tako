using System;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows.Automation;

namespace TakoWindows;

// The managed UIA patterns used for reading also focus controls before acting on them.
// For writes, use a separate Windows UIA client with AutoSetFocus disabled. This affects
// this client only. There is no fallback to global keyboard or mouse input.
internal sealed class BackgroundControl : IDisposable {
    // UIAutomationClient.h. COM slots include the three IUnknown entries.
    // Keep the native surface limited to an exact HWND + runtime ID, Value and Invoke.
    static readonly Guid ClientClass=new("e22ad333-b25f-460c-83d0-0581107395c9");
    static readonly Guid Uia2=new("34723aff-0c9d-49d0-9896-7ab52df8cd8a");
    [DllImport("ole32.dll",ExactSpelling=true)]
    static extern int CoCreateInstance(in Guid cls,nint owner,uint context,in Guid iid,out nint instance);
    delegate int SetOption(nint instance,int value);
    delegate int GetOption(nint instance,out int value);
    delegate int FromWindow(nint client,nint hwnd,out nint root);
    delegate int Property(nint client,int property,[MarshalAs(UnmanagedType.Struct)] object value,out nint condition);
    delegate int Find(nint root,int scope,nint condition,out nint element);
    delegate int RuntimeId(nint element,[MarshalAs(UnmanagedType.SafeArray,SafeArraySubType=VarEnum.VT_I4)] out int[] ids);
    delegate int GetPattern(nint element,int id,out nint pattern);
    delegate int SetText(nint pattern,[MarshalAs(UnmanagedType.BStr)] string value);
    delegate int Press(nint pattern);
    static T Method<T>(nint self,int slot) where T:Delegate {
        if(self==0)throw new InvalidOperationException("Control disappeared");
        return Marshal.GetDelegateForFunctionPointer<T>(Marshal.ReadIntPtr(Marshal.ReadIntPtr(self),slot*IntPtr.Size));
    }
    static void Check(int status)=>Marshal.ThrowExceptionForHR(status);
    nint client,root,condition,control,pattern;

    BackgroundControl(DesktopWindow window,AutomationElement original,int patternId) {
        try {
            int[] id=original.GetRuntimeId();
            if(id.Length==0)throw new InvalidOperationException("No control identifier");
            Check(CoCreateInstance(in ClientClass,0,1,in Uia2,out client));
            Check(Method<SetOption>(client,59)(client,0)); // IUIAutomation2::put_AutoSetFocus
            Check(Method<GetOption>(client,58)(client,out int autoFocus));
            if(autoFocus!=0)throw new InvalidOperationException("Automatic focus still enabled");
            Check(Method<FromWindow>(client,6)(client,window.Handle,out root));
            Check(Method<Property>(client,23)(client,AutomationElement.RuntimeIdProperty.Id,id,out condition));
            Check(Method<Find>(root,5)(root,(int)TreeScope.Descendants,condition,out control));
            Check(Method<RuntimeId>(control,4)(control,out var resolved));
            if(!id.SequenceEqual(resolved))throw new InvalidOperationException("Control changed");
            Check(Method<GetPattern>(control,16)(control,patternId,out pattern));
        } catch { Dispose(); throw; }
    }

    // Some controls explicitly activate their window even with AutoSetFocus off.
    // Give focus back only to our own still-visible panel and only if no new input
    // occurred. An owner switch to another app must never be undone.
    static void Perform(DesktopWindow window,Func<int> action) {
        var front=Desktop.GetForegroundWindow();
        Desktop.GetWindowThreadProcessId(front,out int owner);
        var tick=Desktop.InputTick();
        try { Check(action()); }
        finally {
            // Chromium can activate asynchronously after *either* SetValue or Invoke.
            // A read immediately after the COM call can still see the old foreground.
            // Wait only for our own panel, stop observing as soon as real input arrives.
            if(front!=window.Handle&&owner==Environment.ProcessId&&tick.HasValue) {
                long end=Environment.TickCount64+146;
                while(Environment.TickCount64<end&&tick==Desktop.InputTick()) {
                    var active=Desktop.GetForegroundWindow();
                    if(active!=0&&active!=front&&active!=window.Handle)break;
                    System.Threading.Thread.Sleep(10);
                }
            }
            if(front!=window.Handle && owner==Environment.ProcessId && tick.HasValue &&
               Desktop.IsWindowVisible(front) && tick==Desktop.InputTick() &&
               Desktop.GetForegroundWindow()==window.Handle) {
                // A provider can finish activation on another input queue.
                // Restore from our UI thread, once, only while no one has taken over.
                long deadline=Environment.TickCount64+280;
                bool Owned()=>Environment.TickCount64<deadline&&Desktop.IsWindowVisible(front)&&
                    tick==Desktop.InputTick()&&Desktop.GetForegroundWindow()==window.Handle;
                var dispatcher=System.Windows.Application.Current?.Dispatcher;
                void Restore() {
                    if(!Owned())return;
                    Desktop.SetForegroundWindow(front);
                }
                if(dispatcher==null||dispatcher.CheckAccess())Restore();
                else {
                    var restore=dispatcher.InvokeAsync(Restore,System.Windows.Threading.DispatcherPriority.Send);
                    if(!restore.Task.Wait(250))restore.Abort();
                }
                while(Owned())System.Threading.Thread.Sleep(8);
            }
        }
    }

    internal static void Write(DesktopWindow window,AutomationElement element,string text,Func<bool> current) {
        using var edit=new BackgroundControl(window,element,ValuePattern.Pattern.Id);
        var set=Method<SetText>(edit.pattern,3);
        if(!current()||element.Current.IsPassword||!element.Current.IsEnabled)
            throw new InvalidOperationException("Editor changed");
        Perform(window,()=>set(edit.pattern,text));
    }
    internal static void Invoke(DesktopWindow window,AutomationElement element,Func<bool> current) {
        using var target=new BackgroundControl(window,element,InvokePattern.Pattern.Id);
        var invoke=Method<Press>(target.pattern,3);
        if(!current()||!element.Current.IsEnabled)throw new InvalidOperationException("Control changed");
        Perform(window,()=>invoke(target.pattern));
    }
    public void Dispose() {
        static void Release(ref nint value) { if(value!=0){ Marshal.Release(value);value=0; } }
        Release(ref pattern);
        Release(ref control);
        Release(ref condition);
        Release(ref root);
        Release(ref client);
    }
}
