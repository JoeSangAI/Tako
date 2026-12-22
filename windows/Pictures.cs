using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Collections.Generic;
using Windows.Data.Pdf;
using Windows.Storage.Streams;
using System.Drawing;
using System.Drawing.Imaging;
using System.Windows.Media;
using System.Windows.Media.Imaging;
namespace TakoWindows;

internal static class Pictures {
    // Ask only the chosen window to draw. Never fall back to a rectangle on
    // the shared desktop: that could include unrelated windows above it.
    [DllImport("user32.dll")] static extern bool PrintWindow(nint hwnd,nint hdc,uint flags);
    [DllImport("user32.dll")] static extern bool GetWindowDisplayAffinity(nint hwnd,out uint flags);
    internal static string? Window(DesktopWindow w,CancellationToken cancel,out double scale) {
        scale=1;
        if(w.WeChat || w.Pid==Environment.ProcessId || !GetWindowDisplayAffinity(w.Handle,out uint flags)||flags!=0) return null;
        int width=(int)w.Bounds.Width,height=(int)w.Bounds.Height;
        if(width<1||height<1||(long)width*height>14000000)return null;
        try {
            using var bmp=new Bitmap(width,height,System.Drawing.Imaging.PixelFormat.Format24bppRgb);
            using(var g=Graphics.FromImage(bmp)) {
                var dc=g.GetHdc();
                try{if(!PrintWindow(w.Handle,dc,2))return null;}finally{g.ReleaseHdc(dc);}
            }
            cancel.ThrowIfCancellationRequested();
            var first=bmp.GetPixel(width/2,height/2);
            bool content=false;
            for(int i=1;i<16&&!content;i++)
                for(int j=1;j<16;j++)if(bmp.GetPixel(width*i/16,height*j/16)!=first){content=true;break;}
            if(!content)return null;
            scale=Math.Min(1,1600.0/Math.Max(width,height));
            using var small=new Bitmap(bmp,Math.Max(1,(int)(width*scale)),Math.Max(1,(int)(height*scale)));
            using var bytes=new MemoryStream();
            small.Save(bytes,ImageFormat.Jpeg);
            return Convert.ToBase64String(bytes.ToArray());
        } catch(Exception e) when(e is ExternalException or ArgumentException or IOException) {return null;}
    }
    internal static async Task<object> PdfPreview(string file,int first,CancellationToken cancel) {
        if(WindowContext.LocalPath(file) is not { } path || !Path.GetExtension(path).Equals(".pdf",StringComparison.OrdinalIgnoreCase))
            return new {ok=false,error="未找到本地 PDF 文件。"};
        using var input=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite);
        using var stream=input.AsRandomAccessStream();
        var pdf=await PdfDocument.LoadFromStreamAsync(stream).AsTask(cancel);
        if(first<1||first>pdf.PageCount)return new {ok=false,error="已经没有这一页了。"};
        var images=new List<string>();
        int size=0;
        for(uint index=(uint)first-1;index<pdf.PageCount&&images.Count<6;index++) {
            cancel.ThrowIfCancellationRequested();
            using var page=pdf.GetPage(index);
            using var output=new InMemoryRandomAccessStream();
            var bounds=page.Size;
            double factor=Math.Min(1.6,1500.0/Math.Max(bounds.Height,bounds.Width));
            var options=new PdfPageRenderOptions {
                DestinationWidth=(uint)Math.Max(1,bounds.Width*factor),
                DestinationHeight=(uint)Math.Max(1,bounds.Height*factor),
                BitmapEncoderId=Windows.Graphics.Imaging.BitmapEncoder.JpegEncoderId
            };
            await page.RenderToStreamAsync(output,options).AsTask(cancel);
            if(output.Size==0 || output.Size>8*1024*1024)break;
            size+=checked((int)output.Size);
            if(size>10*1024*1024)break;
            using var reader=new DataReader(output.GetInputStreamAt(0));
            uint count=await reader.LoadAsync((uint)output.Size).AsTask(cancel);
            if(count!=output.Size)break;
            var data=new byte[count];reader.ReadBytes(data);
            images.Add(Convert.ToBase64String(data));
        }
        if(images.Count==0)return new {ok=false,error="没能读到完整的 PDF 页面。"};
        return new {ok=true,pages=images,total=pdf.PageCount};
    }
    internal static object FilePreview(string path,int page) {
        var file=WindowContext.LocalPath(path);
        if(file==null || new FileInfo(file).Length>64*1024*1024 ||
           Path.GetExtension(file).ToLowerInvariant() is not (".jpg" or ".jpeg" or ".png" or ".gif" or ".bmp" or ".tif" or ".tiff"))
            return new {ok=false,error="请使用不超过 64 MB 的本地图片。"};
        using var input=File.OpenRead(file);
        var decoder=BitmapDecoder.Create(input,BitmapCreateOptions.DelayCreation,BitmapCacheOption.None);
        if(page<1||page>decoder.Frames.Count)return new {ok=false,error="没有这一页。"};
        BitmapSource src=decoder.Frames[page-1];
        if((long)src.PixelWidth*src.PixelHeight>64000000)return new {ok=false,error="图片尺寸过大。"};
        double scale=1600.0/Math.Max(src.PixelWidth,src.PixelHeight);
        if(scale<1)src=new TransformedBitmap(src,new ScaleTransform(scale,scale));
        // Composite transparency on white. JPEG otherwise renders transparent type on black.
        if(src.Format!=PixelFormats.Bgr24 && src.Format!=PixelFormats.Bgr32) {
            var canvas=new DrawingVisual();
            using(var dc=canvas.RenderOpen()){
                var area=new System.Windows.Rect(0,0,src.PixelWidth,src.PixelHeight);
                dc.DrawRectangle(System.Windows.Media.Brushes.White,null,area);
                dc.DrawImage(src,area);
            }
            var white=new RenderTargetBitmap(src.PixelWidth,src.PixelHeight,96,96,PixelFormats.Pbgra32);
            white.Render(canvas);src=white;
        }
        using var data=new MemoryStream();
        var jpg=new JpegBitmapEncoder{QualityLevel=85};
        jpg.Frames.Add(BitmapFrame.Create(src));jpg.Save(data);
        return new {ok=true,image=Convert.ToBase64String(data.ToArray())};
    }
}
