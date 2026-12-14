<#
.SYNOPSIS
    一键安装最新打出的 HanCast MSIX 到本机测试（供 一键安装MSIX.bat 调用）。
#>
param(
    [string]$MsixPath = ''
)

$ErrorActionPreference = 'Stop'

$msixDir = $PSScriptRoot
$pkgDir  = Join-Path (Split-Path -Parent $msixDir) 'dist\packages'

if ($MsixPath) {
    if (-not (Test-Path -LiteralPath $MsixPath)) {
        Write-Host "  [ERROR] 找不到指定的 MSIX: $MsixPath" -ForegroundColor Red
        exit 1
    }
    $msix = Get-Item -LiteralPath $MsixPath
}
else {
    $msix = Get-ChildItem -LiteralPath $pkgDir -Filter 'HanCast-*-win-x64.msix' -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    if (-not $msix) {
        Write-Host "  [ERROR] 在 $pkgDir 找不到 HanCast-*-win-x64.msix，请先运行 windows-build.ps1 或 build-msix.ps1" -ForegroundColor Red
        exit 1
    }
}

Write-Host ""
Write-Host "  ========================================" -ForegroundColor Yellow
Write-Host "   HanCast MSIX 一键本地安装测试"            -ForegroundColor Yellow
Write-Host "  ========================================" -ForegroundColor Yellow
Write-Host "  安装包: $($msix.FullName)" -ForegroundColor Cyan
Write-Host ""

# 从包内清单取 Identity/Name：换发行身份或用 -MsixPath 装别人的包时，不能再写死作者包名
function Get-PackageIdentityName([string]$Path) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [System.IO.Compression.ZipFile]::OpenRead($Path)
    try {
        $entry = $zip.GetEntry('AppxManifest.xml')
        if (-not $entry) { return $null }
        $reader = New-Object System.IO.StreamReader($entry.Open())
        try { $manifest = [xml]$reader.ReadToEnd() } finally { $reader.Dispose() }
    }
    finally { $zip.Dispose() }
    $identity = $manifest.SelectSingleNode("//*[local-name()='Identity']")
    if (-not $identity) { return $null }
    $name = $identity.GetAttribute('Name')
    if ($name) { return $name }
    return $null
}

$packageName = Get-PackageIdentityName $msix.FullName
if (-not $packageName) {
    Write-Host "  [ERROR] 无法从清单读取 Identity/Name: $($msix.FullName)" -ForegroundColor Red
    exit 1
}
Write-Host "  包标识: $packageName" -ForegroundColor DarkGray

# 1. 检查签名证书是否已受信任，未信任则提权导入 TrustedPeople
$cer = Get-ChildItem -LiteralPath $pkgDir -Filter 'HanCast-test-*.cer' -File -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1

if ($cer) {
    $certObj = [System.Security.Cryptography.X509Certificates.X509Certificate2]::new($cer.FullName)
    $tp = $certObj.Thumbprint
    $trusted = $false
    foreach ($pair in @(@('LocalMachine', 'TrustedPeople'), @('LocalMachine', 'Root'))) {
        try {
            $st = [System.Security.Cryptography.X509Certificates.X509Store]::new($pair[1], $pair[0])
            $st.Open('ReadOnly')
            if ($st.Certificates | Where-Object { $_.Thumbprint -eq $tp }) { $trusted = $true }
            $st.Close()
        }
        catch {}
    }
    if ($trusted) {
        Write-Host "  [OK] 证书已被本机信任: $tp" -ForegroundColor Green
    }
    else {
        Write-Host "  [!] 证书尚未加入本机受信任存储，正在请求管理员权限导入 TrustedPeople..." -ForegroundColor Yellow
        Start-Process -FilePath 'certutil.exe' -ArgumentList @('-addstore', 'TrustedPeople', $cer.FullName) -Verb RunAs -Wait
    }
}

# 2. 结束运行中的进程
Write-Host "  [1/3] 结束运行中的 HanCast 进程..." -ForegroundColor Cyan
@('HanCast', 'hancast-sidecar') | ForEach-Object {
    Get-Process -Name $_ -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
}

# 3. 卸载旧版
Write-Host "  [2/3] 卸载旧版 $packageName（如有）..." -ForegroundColor Cyan
Get-AppxPackage -Name $packageName -ErrorAction SilentlyContinue | Remove-AppxPackage

# 4. 安装 MSIX
Write-Host "  [3/3] 安装 MSIX..." -ForegroundColor Cyan
Add-AppxPackage -Path $msix.FullName

$installed = Get-AppxPackage -Name $packageName | Select-Object -First 1
Write-Host ""
Write-Host "  [OK] 安装成功！" -ForegroundColor Green
Write-Host "       版本  : $($installed.Version)" -ForegroundColor White
Write-Host "       包全名: $($installed.PackageFullName)" -ForegroundColor DarkGray
Write-Host "       位置  : $($installed.InstallLocation)" -ForegroundColor DarkGray
Write-Host "       现在可以在「开始菜单」搜索 HanCast 启动测试。" -ForegroundColor Cyan
Write-Host ""
