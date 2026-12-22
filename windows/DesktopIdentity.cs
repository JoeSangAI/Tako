using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography.X509Certificates;

namespace TakoWindows;

// The process name is a discovery hint only. A different program with similar
// buttons must never receive even a draft. Trust is checked on the actual PE file.
internal static class DesktopIdentity {
    [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)]
    struct FileInfo {
        public uint Size;
        public nint Path,Handle,Subject;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct TrustData {
        public uint Size;
        public nint PolicyData,SipData;
        public uint UI,Revocation,Choice;
        public nint File;
        public uint StateAction;
        public nint State,Url;
        public uint Flags,UIContext;
        public nint SignatureSettings;
    }
    [DllImport("wintrust.dll",ExactSpelling=true)]
    static extern int WinVerifyTrust(nint owner,ref Guid action,ref TrustData data);

    [DllImport("wintrust.dll",ExactSpelling=true)]
    static extern nint WTHelperProvDataFromStateData(nint state);
    [DllImport("wintrust.dll",ExactSpelling=true)]
    static extern nint WTHelperGetProvSignerFromChain(nint provider,uint signer,int counter,uint counterSigner);
    [DllImport("wintrust.dll",ExactSpelling=true)]
    static extern nint WTHelperGetProvCertFromChain(nint signer,uint index);
    [StructLayout(LayoutKind.Sequential)]
    struct CertHeader {
        public uint Size;
        public nint Context;
    }

    // Never run a command from a shortcut, the profile, the request, or an uninstall entry.
    internal static bool OpenQwen(Func<bool> current) {
        if(!string.IsNullOrEmpty(Environment.GetEnvironmentVariable("TAKO_HOME")))return false;
        foreach(var location in new[]{Environment.SpecialFolder.LocalApplicationData,
                                      Environment.SpecialFolder.ProgramFiles,Environment.SpecialFolder.ProgramFilesX86}) {
            var root=Environment.GetFolderPath(location);
            if(string.IsNullOrEmpty(root)||!Path.IsPathFullyQualified(root)||root.StartsWith(@"\\",StringComparison.Ordinal))continue;
            foreach(string folder in new[]{"QwenWorkCN","QwenWork","千问办公",@"Programs\QwenWorkCN",@"Programs\千问办公"}) {
                string dir=Path.Combine(root,folder), path=Path.Combine(dir,"QwenWorkCN.exe");
                if(!current())return false;
                if(!File.Exists(path))continue;
                try {
                    if(new DriveInfo(Path.GetPathRoot(path)!).DriveType!=DriveType.Fixed||
                       (File.GetAttributes(dir)&FileAttributes.ReparsePoint)!=0||
                       (File.GetAttributes(path)&FileAttributes.ReparsePoint)!=0)continue;
                    using var held=File.Open(path,FileMode.Open,FileAccess.Read,FileShare.Read);
                    if(!Qwen(path)||!current())continue;
                    using var started=Process.Start(new ProcessStartInfo(path) {UseShellExecute=false,WorkingDirectory=dir});
                    return started!=null;
                }catch(Exception e) when(e is IOException or UnauthorizedAccessException or System.ComponentModel.Win32Exception){}
            }
        }
        return false;
    }

    internal static bool Qwen(string path) {
        if(!Path.GetFileName(path).Equals("QwenWorkCN.exe",StringComparison.OrdinalIgnoreCase))return false;
        using var held=File.Open(path,FileMode.Open,FileAccess.Read,FileShare.Read);
        var version=FileVersionInfo.GetVersionInfo(path);
        if(!string.Equals(version.ProductName,"QwenWorkCN",StringComparison.OrdinalIgnoreCase))return false;
        var action=new Guid("00AAC56B-CD44-11D0-8CC2-00C04FC295EE");
        var file=new FileInfo{Size=(uint)Marshal.SizeOf<FileInfo>(),Handle=held.SafeFileHandle.DangerousGetHandle()};
        var data=new TrustData {Size=(uint)Marshal.SizeOf<TrustData>(),UI=2,Choice=1,StateAction=1,Flags=0x1000};
        try {
            file.Path=Marshal.StringToCoTaskMemUni(path);
            data.File=Marshal.AllocHGlobal(Marshal.SizeOf<FileInfo>());
            Marshal.StructureToPtr(file,data.File,false);
            if(WinVerifyTrust(-1,ref action,ref data)!=0)return false;
            // Read the leaf from the very chain that WinVerifyTrust accepted.
            if(data.State==0)return false;
            var provider=WTHelperProvDataFromStateData(data.State);
            var signer=provider==0?0:WTHelperGetProvSignerFromChain(provider,0,0,0);
            var cert=signer==0?0:WTHelperGetProvCertFromChain(signer,0);
            if(cert==0||Marshal.ReadInt32(cert)<Marshal.SizeOf<CertHeader>())return false;
            var context=Marshal.PtrToStructure<CertHeader>(cert).Context;
            if(context==0)return false;
            using var leaf=new X509Certificate2(context);
            string name=leaf.GetNameInfo(X509NameType.SimpleName,false);
            return name=="DingTalk Technology Co., Ltd.";
        }finally{
            if(data.State!=0){data.StateAction=2;WinVerifyTrust(-1,ref action,ref data);}
            if(file.Path!=0)Marshal.FreeCoTaskMem(file.Path);
            if(data.File!=0)Marshal.FreeHGlobal(data.File);
        }
    }
}
