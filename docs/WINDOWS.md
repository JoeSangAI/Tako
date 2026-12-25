# Windows 开发预览

此实现保留 Swift/macOS 宿主，在 `windows/` 新增 WPF 原生宿主，继续使用 `Sources/brain` 的对话、配置、任务和数据代码。目前不是与 Mac 功能对齐的正式发行版，也不走 Mac 自动更新。

## 2026 年 12 月 25 日更新

切换窗口后重新打开侧栏，第一行和光标会完整显示。点加号与发送键之间的空白就能输入。拉宽或缩窄窗口，草稿会按新宽度换行，选中的文字仍保留。

退出旧版前请先保存未发送的草稿。将新版解压到新文件夹，再打开其中的 `Tako.exe`。无需删除个人配置。

## 构建与运行

将与处理器匹配的 ZIP 完整解压到一个新文件夹，双击 `Tako.exe`，保留旁边的文件和目录。先观察模型连接面板能否正常打开，再连接自己的账号，把章鱼拖到记事本窗口，试一次读文字和填字。聊天草稿由你自己发送。反馈请附 Windows 版本、失败步骤和截图，不发送账号密钥或私人对话。只有源码包时才需要执行下面的构建步骤。

本机预览已在 Windows 11 x64 的登录桌面上试用。ARM64 产物已检查文件架构，仍需在对应硬件上验收。运行时需要 Microsoft Edge WebView2 Runtime，程序内置 .NET 和 Python。自行构建需要 .NET 10 SDK，已测试的 SDK 为 10.0.404。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_windows.ps1 -Architecture x64
.build/windows/Tako.exe
# ARM64 另用独立目录构建
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_windows.ps1 -Architecture arm64
```

构建脚本发布自包含程序，并下载对应架构的 Python 3.14.11 官方嵌入包。校验固定 SHA-256 后才解压。`-Python` 可指定已有的官方嵌入式 Python 目录。`-Output` 改变输出目录。请分别使用 .build/windows 和 .build/windows-arm64，避免混用原生依赖。缺少 WebView2 Runtime 时，启动会显示原因。

## 连接自己的账号

首次打开会检查可用的千问办公和 ChatGPT 登录，推荐一个连接，等你确认。「换一个」可以选择其他连接或自己的密钥。刚安装应用可点「重新扫描」。已选账号在新的连接成功前继续保留。使用 ChatGPT 且本机尚无可用组件时，Tako 会下载官方 Windows Codex 包，核对 GitHub 提供的 SHA-256 后再引导登录。

- **千问办公桌面版**目前供试用。使用已登录的官方客户端。首次选择时，Tako 会尝试打开标准目录里的客户端，自定义位置请手动打开。无需登录 Qoder 或填写密钥。Tako 会通过 Windows 辅助功能检查应用签名、当前账号和任务窗口，在本机保存可见账号标识的加盐摘要，不提取登录令牌。
- 选中后，Tako 只向千问办公自动提交你在面板输入的文字，等待与该任务匹配的回答。不会附上窗口、文件、记忆或聊天记录。任务按千问办公当前账号和组织的额度、权限和历史设置处理。若账号变化、输入框有草稿或版本无法识别，Tako 会暂停。停止等待不撤回已提交的任务。结果不确定时请先在原任务里核对。
- **自己的密钥**支持面板列出的服务商和兼容 Responses 的服务。不要把登录、密钥或个人资料放入压缩包。

数据默认位于 `%LOCALAPPDATA%/Tako`。`TAKO_HOME` 仅用于隔离测试，设置后不会连接日常桌面账号。打包内置 Python 使用 UTF-8。关闭宿主会关闭 stdin，并用 Windows Job Object 终止所属后台进程。

## 当前边界

把 Tako 拖到目标窗口，或在目标窗口按 Ctrl+Alt+T。Tako 通过 UI Automation 读取和填入，写后读回核对。遇到密码框、已有草稿、目标切换或聊天对象不明确时会停下。发送仍由你完成。结果中的本地文件可以用“在文件夹中显示”定位。

能核对完整路径的本地文档会按文件关联任务。浏览器标签页切换会重新核对当前文件。关闭再打开同一文件，在宿主仍运行且能确认文档身份时可以恢复跟随。只有同名标题、没有可靠路径时，不据此合并两份文件的任务。切换微信聊天或其他窗口会使过期的操作目标失效。

读取普通窗口时可以随辅助功能树附上目标窗口画面。微信、密码控件和 Tako 自己的窗口会跳过截图。未接入本地 OCR、画圈、旁听、微信数据库、搜群、文件投递、WorkBuddy、Qoder CN 和自动更新。模型端的 shell、统一命令工具和第三方插件保持禁用。

## 验证方式

```powershell
$env:TAKO_HOME = "$env:TEMP/Tako-Windows-check"
Tako.exe --self-test "$env:TEMP/Tako-native-check"
Tako.exe --smoke-test "$env:TEMP/Tako-startup-check"
```

`--self-test` 只操作自己创建的窗口，验证读取、填字和发送拦截，生成 JSON 与图片。`--smoke-test` 验证真实后台、WebView2 面板及未授权 HTTP 请求拦截。使用全新数据目录和空的 `CODEX_HOME`，不要继承已配置的模型或账户。两种测试均不要求发起模型请求。

无登录用户的 Windows 会话可能把原生窗口标为不可见，此时窗口测试应报告失败。真实桌面拖拽、多显示器和第三方应用仍须在已登录的 Windows 桌面验收。

本次 x64 复验覆盖 Windows 11、WPF 和 WebView2 的隔离聊天、英文与中文控件、任务回传、窗口切换和同名文件。检查了千问办公 2.8.0 的安装文件签名和界面文案。尚未验证 Windows 上的真实千问账号计费、真实微信聊天或 ARM64 真机。隔离桌面测试仅在显式指定 `DesktopVerify=true` 的开发构建中编译，发布包不含这些测试入口。
