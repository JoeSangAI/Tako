param(
    [string]$Output = "",
    [string]$Python = "",
    [ValidateSet("x64", "arm64")][string]$Architecture = "x64"
)
$ErrorActionPreference = "Stop"
$Root = Split-Path $PSScriptRoot -Parent
if (!$Output) {
    $Output = Join-Path $Root $(if ($Architecture -eq 'x64') { '.build\windows' } else { '.build\windows-arm64' })
}
$Machine = if ($Architecture -eq 'arm64') { 0xAA64 } else { 0x8664 }
function Assert-TakoBinary([string]$File) {
    $reader = [System.IO.BinaryReader]::new([System.IO.File]::OpenRead($File))
    try {
        $reader.BaseStream.Position = 0x3c
        $reader.BaseStream.Position = $reader.ReadUInt32()
        if ($reader.ReadUInt32() -ne 0x4550 -or $reader.ReadUInt16() -ne $Machine) {
            throw "Wrong architecture for $Architecture in $File"
        }
    } finally { $reader.Dispose() }
}
# Mixing two self-contained .NET builds in one output can silently ship stale dependencies.
if (Test-Path (Join-Path $Output 'Tako.exe')) { Assert-TakoBinary (Join-Path $Output 'Tako.exe') }
dotnet publish (Join-Path $Root 'windows\Tako.Windows.csproj') -c Release -r "win-$Architecture" --self-contained true -o $Output
if ($LASTEXITCODE -ne 0) { throw 'Windows build failed' }
New-Item -ItemType Directory -Force (Join-Path $Output 'brain') | Out-Null
$Brain = Join-Path $Root 'Sources\brain'
Get-ChildItem $Brain -Filter '*.py' -File | Copy-Item -Destination (Join-Path $Output 'brain')
Copy-Item (Join-Path $Brain 'side.html') -Destination (Join-Path $Output 'brain')
New-Item -ItemType Directory -Force (Join-Path $Output 'brain\vendor') | Out-Null
foreach ($Asset in @('markdown-it.min.js','markdown-it.LICENSE')) {
    Copy-Item (Join-Path $Brain "vendor\$Asset") -Destination (Join-Path $Output 'brain\vendor') -Force
}
# A relocatable Python runtime is included, so users need no Python installation.
$PythonOutput = Join-Path $Output 'python'
New-Item -ItemType Directory -Force $PythonOutput | Out-Null
if ($Python) {
    Copy-Item (Join-Path $Python '*') $PythonOutput -Recurse -Force
} else {
    $Archive = Join-Path $Output 'python-embed.zip'
    $Tag = if ($Architecture -eq 'arm64') { 'arm64' } else { 'amd64' }
    $ExpectedHash = if ($Architecture -eq 'arm64') {
        'e3468b4af2bec7dd6390a271f347213b1a18658b0bf33a9d2b73554a2fba536e'
    } else {
        '52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964'
    }
    Invoke-WebRequest "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-$Tag.zip" -UseBasicParsing -OutFile $Archive
    if ((Get-FileHash $Archive -Algorithm SHA256).Hash -ne $ExpectedHash) { throw 'Python checksum mismatch' }
    Expand-Archive $Archive $PythonOutput -Force
    Remove-Item $Archive
}
if (!(Test-Path (Join-Path $PythonOutput 'python.exe'))) { throw 'Python runtime is missing' }
$PathFile = Get-ChildItem $PythonOutput -Filter 'python*._pth' | Select-Object -First 1
if (!$PathFile) { throw 'Supply an embedded Python runtime with a ._pth file' }
$Paths = @(Get-Content $PathFile.FullName)
if ($Paths -notcontains '../brain') { Add-Content $PathFile.FullName '../brain' }

foreach ($Name in @('Tako.exe','WebView2Loader.dll','coreclr.dll','python\python.exe')) {
    Assert-TakoBinary (Join-Path $Output $Name)
}
Write-Output $Output
