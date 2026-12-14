<#
.SYNOPSIS
    HanCast Windows 打包脚本（Nuitka Sidecar + Tauri 主程序 → 绿色包 → Inno Setup 安装包 → MSIX）。

.DESCRIPTION
    严格遵循单一上游产物架构：
      1. Nuitka standalone 编译 Python Sidecar 到 打包资源\dist\nuitka（绝不污染 src-tauri\）
      2. cargo tauri build --no-bundle 编译前端与 HanCast.exe（仅产出可执行文件，不打冗余 NSIS/MSI）
      3. 统一汇总到绿色包目录 打包资源\dist\win-x64\HanCast\（含根目录 mpv\，自动过滤 watch_later/cache）
      4. 基于这同一份绿色包目录，依次产出：
         - 绿色包 zip：打包资源\dist\packages\HanCast-<ver>-win-x64-portable.zip
         - exe 安装包：打包资源\dist\packages\HanCast-<ver>-win-x64-setup.exe
         - MSIX 安装包：打包资源\dist\packages\HanCast-<ver>-win-x64.msix（+ 测试证书 .cer）

    版本号唯一真相源是 package.json 的 version，通过 scripts/sync-version.cjs 同步到全部 6 处源码。
    无参数运行时进入交互式问答；带参数时直接执行（适合 CI / 自动化）。

.PARAMETER Version
    本次发布的版本号（x.y.z），会先通过 sync-version.cjs 写回全部源码再构建。

.PARAMETER Clean
    清理 打包资源\dist\ 下的构建产物与已有分发包。

.PARAMETER SkipDeps
    跳过 uv sync 与 npm 依赖检查。

.PARAMETER SkipSidecar
    跳过 Python Sidecar（Nuitka）编译，复用 打包资源\dist\nuitka 中已有产物。

.PARAMETER SkipTauri
    跳过前端与 Tauri Rust 编译，复用 src-tauri\target\release\HanCast.exe。

.PARAMETER NoPortable
    不生成绿色包 zip（绿色包目录仍会生成）。

.PARAMETER NoInstaller
    不生成 Inno Setup 安装包。

.PARAMETER NoMsix
    不生成 MSIX 安装包（默认生成全部三端：绿色版 + exe 安装版 + MSIX）。

.EXAMPLE
    .\windows-build.ps1
    .\windows-build.ps1 -Clean
    .\windows-build.ps1 -Version 2.1.7 -Clean
    .\windows-build.ps1 -SkipSidecar -SkipTauri
#>

param(
    [string]$Version = "",
    [switch]$Clean,
    [switch]$SkipDeps,
    [switch]$SkipSidecar,
    [switch]$SkipTauri,
    [switch]$NoPortable,
    [switch]$NoInstaller,
    [switch]$NoMsix
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

if (-not $env:UV_INDEX_URL)       { $env:UV_INDEX_URL = 'https://pypi.tuna.tsinghua.edu.cn/simple' }
if (-not $env:UV_EXTRA_INDEX_URL) { $env:UV_EXTRA_INDEX_URL = 'https://mirrors.aliyun.com/pypi/simple' }

# ------------------------------------------------------------
#  路径
# ------------------------------------------------------------

$resRoot     = $PSScriptRoot                                    # 打包资源
$root        = Split-Path -Parent $resRoot                      # 仓库根（Macast-Han）
$pkgJson     = Join-Path $root 'package.json'
$backendDir  = Join-Path $root 'hancast-backend'
$sidecarPy   = Join-Path $backendDir 'hancast_sidecar/main.py'
$sidecarXml  = Join-Path $backendDir 'hancast_sidecar/xml'
$tauriDir    = Join-Path $root 'src-tauri'
$tauriExe    = Join-Path $tauriDir 'target/release/HanCast.exe'
$iconIco     = Join-Path $tauriDir 'icons/icon.ico'
$mpvSrcDir   = Join-Path $root 'mpv'

$distRoot    = Join-Path $resRoot 'dist'
$nuitkaDir   = Join-Path $distRoot 'nuitka'                     # Nuitka 中间产物（main.dist）
$winDir      = Join-Path $distRoot 'win-x64'
$stageDir    = Join-Path $winDir 'HanCast'                      # 绿色包目录，同时是安装包/MSIX 的唯一上游
$packages    = Join-Path $distRoot 'packages'

$issPath     = Join-Path $resRoot 'windows/HanCast.iss'
$msixScript  = Join-Path $resRoot 'MSIX/build-msix.ps1'

$sidecarExeName = 'hancast-sidecar.exe'

# ------------------------------------------------------------
#  输出工具
# ------------------------------------------------------------

function Write-Step {
    param([string]$Step, [string]$Msg)
    Write-Host ""
    Write-Host "  [$Step] $Msg" -ForegroundColor Cyan
    Write-Host "  $('-' * 50)" -ForegroundColor DarkGray
}

function Write-OK   { param([string]$Msg) Write-Host "  [OK] $Msg" -ForegroundColor Green }
function Write-Err  { param([string]$Msg) Write-Host "  [ERROR] $Msg" -ForegroundColor Red }
function Write-Warn { param([string]$Msg) Write-Host "  [WARN] $Msg" -ForegroundColor Yellow }
function Write-Note { param([string]$Msg) Write-Host "        $Msg" -ForegroundColor DarkGray }

function Test-Command {
    param([string]$Name)
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Format-Duration {
    param([TimeSpan]$Duration)
    if ($Duration.TotalMinutes -ge 1) {
        return "{0}m {1:N0}s" -f [math]::Floor($Duration.TotalMinutes), $Duration.Seconds
    }
    return "{0:N1}s" -f $Duration.TotalSeconds
}

function Format-Size {
    param([long]$Bytes)
    if ($Bytes -ge 1GB) { return "{0:N2} GB" -f ($Bytes / 1GB) }
    if ($Bytes -ge 1MB) { return "{0:N1} MB" -f ($Bytes / 1MB) }
    return "{0:N0} KB" -f ($Bytes / 1KB)
}

function Ask-YesNo {
    param([string]$Prompt, [bool]$Default = $false)
    $suffix = if ($Default) { '[Y/n]' } else { '[y/N]' }
    $answer = Read-Host "  $Prompt $suffix"
    if ([string]::IsNullOrWhiteSpace($answer)) { return $Default }
    return $answer -match '^[yY]'
}

function Get-DirSize {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return 0 }
    return [long]((Get-ChildItem -LiteralPath $Path -Recurse -File -ErrorAction SilentlyContinue |
        Measure-Object -Property Length -Sum).Sum)
}

function Confirm-BuildDirectory {
    param([string]$Path)
    $full = [IO.Path]::GetFullPath($Path)
    $boundary = [IO.Path]::GetFullPath($distRoot).TrimEnd('\') + '\'
    if (-not $full.StartsWith($boundary, [StringComparison]::OrdinalIgnoreCase)) {
        throw "构建路径超出 dist 边界: $full"
    }
    for ($parent = $full; $parent -ne $resRoot; $parent = Split-Path -Parent $parent) {
        if (Test-Path -LiteralPath $parent) {
            $item = Get-Item -LiteralPath $parent -Force
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "构建路径包含重解析点: $parent"
            }
        }
    }
}

function Stop-ProductProcesses {
    foreach ($name in @('HanCast', 'hancast-sidecar')) {
        Get-Process -Name $name -ErrorAction SilentlyContinue | ForEach-Object {
            Write-Note "结束进程: $($_.ProcessName) (PID $($_.Id))"
            Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
        }
    }
    Start-Sleep -Milliseconds 500
}

function Get-ProductVersion {
    if (-not (Test-Path -LiteralPath $pkgJson)) { return $null }
    $obj = Get-Content -LiteralPath $pkgJson -Raw -Encoding utf8 | ConvertFrom-Json
    if (-not $obj.version) { return $null }
    return "$($obj.version)".Trim()
}

function ConvertTo-FourPartVersion {
    param([string]$Value)
    $clean = ($Value.Trim() -replace '^[vV]', '') -replace '[-+].*$', ''
    $parts = $clean.Split('.')
    $nums = @('0', '0', '0', '0')
    for ($i = 0; $i -lt [math]::Min(4, $parts.Count); $i++) { $nums[$i] = $parts[$i] }
    return ($nums -join '.')
}

function Find-Iscc {
    $bases = @()
    if (${env:ProgramFiles(x86)}) { $bases += (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6/ISCC.exe') }
    if ($env:ProgramFiles)        { $bases += (Join-Path $env:ProgramFiles 'Inno Setup 6/ISCC.exe') }
    if ($env:LOCALAPPDATA)        {
        $bases += (Join-Path $env:LOCALAPPDATA 'Programs/Inno Setup 6/ISCC.exe')
        $bases += (Join-Path $env:LOCALAPPDATA 'Inno Setup 6/ISCC.exe')
    }
    foreach ($candidate in $bases) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    foreach ($hive in @('HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1',
                        'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1',
                        'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1')) {
        if (Test-Path $hive) {
            $loc = (Get-ItemProperty $hive -ErrorAction SilentlyContinue).InstallLocation
            if ($loc) {
                $exe = Join-Path $loc 'ISCC.exe'
                if (Test-Path -LiteralPath $exe) { return $exe }
            }
        }
    }
    $cmd = Get-Command 'ISCC.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    return $null
}

# ------------------------------------------------------------
#  横幅 + 目录校验
# ------------------------------------------------------------

Write-Host ""
Write-Host "  ========================================" -ForegroundColor Yellow
Write-Host "   HanCast 构建脚本 (Windows 全量三端)"    -ForegroundColor Yellow
Write-Host "  ========================================" -ForegroundColor Yellow
Write-Host ""

if (-not (Test-Path -LiteralPath $pkgJson) -or -not (Test-Path -LiteralPath (Join-Path $tauriDir 'Cargo.toml'))) {
    Write-Err "找不到 package.json 或 src-tauri\Cargo.toml，请在仓库内的「打包资源」目录下运行此脚本"
    exit 1
}

# ------------------------------------------------------------
#  Step 1: 前置依赖
# ------------------------------------------------------------

Write-Step '1' '检查前置依赖...'

$missing = @()
foreach ($c in @('uv', 'node', 'npm', 'cargo')) {
    if (-not (Test-Command $c)) { $missing += $c }
}
if ($missing.Count -gt 0) {
    Write-Err "缺少以下依赖: $($missing -join ', ')"
    exit 1
}

if (-not (Test-Path -LiteralPath (Join-Path $mpvSrcDir 'mpv.exe'))) {
    Write-Err "根目录 mpv 缺少 mpv.exe: $mpvSrcDir"
    Write-Note '请将 Windows 版 mpv.exe / mpv.com / d3dcompiler_43.dll 放入根目录 mpv\ 中'
    exit 1
}

Write-OK "uv    $((& uv --version) 2>&1 | Select-Object -First 1)"
Write-OK "node  $(& node --version) / npm $(& npm --version)"
Write-OK "cargo $((& cargo --version) 2>&1 | Select-Object -First 1)"
Write-OK "mpv   $mpvSrcDir\mpv.exe"

# ------------------------------------------------------------
#  交互式选项（无参数时）
# ------------------------------------------------------------

$anyParam = $Clean -or $SkipDeps -or $SkipSidecar -or $SkipTauri -or $NoPortable -or $NoInstaller -or $NoMsix -or ($Version -ne '')
$currentVersion = Get-ProductVersion
if (-not $currentVersion) {
    Write-Err "无法从 package.json 读取 version"
    exit 1
}

if (-not $anyParam) {
    Write-Host ""
    Write-Host "  请选择构建选项:" -ForegroundColor Cyan
    Write-Host ""

    $Clean       = Ask-YesNo '清理旧产物（打包资源\dist）？' $false
    $SkipSidecar = -not (Ask-YesNo '重新编译 Python Sidecar（Nuitka）？' $true)
    $SkipTauri   = -not (Ask-YesNo '重新编译前端与 Tauri 主程序？' $true)
    $NoPortable  = -not (Ask-YesNo '生成绿色包 zip？' $true)
    $NoInstaller = -not (Ask-YesNo '生成 exe 安装包（Inno Setup）？' $true)
    $NoMsix      = -not (Ask-YesNo '生成 MSIX 安装包（自动自签名）？' $true)

    Write-Host ""
    Write-Host "  当前版本: $currentVersion" -ForegroundColor Cyan
    $versionInput = "$(Read-Host '  输入新版本号（同步写回全部源码），直接回车保持不变')".Trim()
    if ($versionInput) {
        if ($versionInput -notmatch '^\d+\.\d+\.\d+') {
            Write-Err "版本号格式不合法: $versionInput"
            exit 1
        }
        $Version = $versionInput
    }

    Write-Host ""
    Write-Host "  ┌─────────────────────────────────────┐" -ForegroundColor DarkGray
    Write-Host "  │  构建配置                            │" -ForegroundColor DarkGray
    Write-Host "  ├─────────────────────────────────────┤" -ForegroundColor DarkGray
    function Format-YN { param([bool]$Value) if ($Value) { return '✓ 是' } else { return '✗ 否' } }
    Write-Host ("  │  清理旧产物:  {0}              │" -f (Format-YN $Clean))              -ForegroundColor $(if ($Clean) { 'Yellow' } else { 'DarkGray' })
    Write-Host ("  │  编译Sidecar: {0}              │" -f (Format-YN (-not $SkipSidecar))) -ForegroundColor $(if (-not $SkipSidecar) { 'Yellow' } else { 'DarkGray' })
    Write-Host ("  │  编译Tauri:   {0}              │" -f (Format-YN (-not $SkipTauri)))   -ForegroundColor $(if (-not $SkipTauri) { 'Yellow' } else { 'DarkGray' })
    Write-Host ("  │  绿色包 zip:  {0}              │" -f (Format-YN (-not $NoPortable)))  -ForegroundColor $(if (-not $NoPortable) { 'Yellow' } else { 'DarkGray' })
    Write-Host ("  │  exe 安装包:  {0}              │" -f (Format-YN (-not $NoInstaller))) -ForegroundColor $(if (-not $NoInstaller) { 'Yellow' } else { 'DarkGray' })
    Write-Host ("  │  MSIX 安装包: {0}              │" -f (Format-YN (-not $NoMsix)))      -ForegroundColor $(if (-not $NoMsix) { 'Yellow' } else { 'DarkGray' })
    Write-Host "  └─────────────────────────────────────┘" -ForegroundColor DarkGray
    Write-Host ""

    if (-not (Ask-YesNo '确认开始构建？' $true)) {
        Write-Host "  已取消" -ForegroundColor Yellow
        exit 0
    }
}

# ------------------------------------------------------------
#  Step 2: 版本号（SSOT：package.json → sync-version.cjs）
# ------------------------------------------------------------

Write-Step '2' '确定版本号...'

if (-not $Version) { $Version = $currentVersion }
if ($Version -notmatch '^\d+\.\d+\.\d+') {
    Write-Err "版本号格式不合法（需 x.y.z）: $Version"
    exit 1
}

if ($Version -ne $currentVersion) {
    if ($SkipSidecar -or $SkipTauri) {
        Write-Err "版本号 $Version 与源码当前版本 $currentVersion 不一致，不能在 -SkipSidecar 或 -SkipTauri 下修改版本号"
        exit 1
    }
    Push-Location $root
    try {
        & node scripts/sync-version.cjs $Version
        if ($LASTEXITCODE -ne 0) { throw "sync-version.cjs 失败" }
    }
    finally { Pop-Location }
    $currentVersion = Get-ProductVersion
    if ($currentVersion -ne $Version) {
        Write-Err "版本号写回校验失败：package.json 中仍为 $currentVersion"
        exit 1
    }
    Write-OK "版本号已同步到全部源码: $Version"
}

$version4 = ConvertTo-FourPartVersion $Version
Write-OK "版本 $Version（文件版本 $version4）"

$buildStart = Get-Date

# ------------------------------------------------------------
#  Step 3: 清理（可选）
# ------------------------------------------------------------

foreach ($dir in @($nuitkaDir, $winDir, $packages, $stageDir)) { Confirm-BuildDirectory $dir }
if ($Clean -and $SkipSidecar) {
    Write-Err '-Clean 与 -SkipSidecar 不能同时使用（-Clean 会删掉 dist\nuitka）'
    exit 1
}

if ($Clean) {
    Write-Step '3' '清理旧产物...'
    Stop-ProductProcesses
    foreach ($dir in @($nuitkaDir, $stageDir)) {
        if (Test-Path -LiteralPath $dir) { Remove-Item -LiteralPath $dir -Recurse -Force }
    }
    if (Test-Path -LiteralPath $packages) {
        Get-ChildItem -LiteralPath $packages -File | Where-Object {
            $_.Name -like 'HanCast-*-win-x64-portable.zip' -or
            $_.Name -like 'HanCast-*-win-x64-setup.exe' -or
            $_.Name -like 'HanCast-*-win-x64.msix' -or
            $_.Name -like 'HanCast-test-*.cer'
        } | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }
    }
    Write-OK '清理完成'
}
else {
    Write-Step '3' '跳过清理'
}

# ------------------------------------------------------------
#  Step 4: 同步 Python 依赖
# ------------------------------------------------------------

if ($SkipDeps -or $SkipSidecar) {
    Write-Step '4' '跳过 Python 依赖同步'
}
else {
    Write-Step '4' '同步 Python 依赖（uv sync --all-extras）...'
    Push-Location $backendDir
    try {
        & uv sync --all-extras
        if ($LASTEXITCODE -ne 0) { throw "uv sync 失败（退出码 $LASTEXITCODE）" }
    }
    finally { Pop-Location }
    Write-OK 'Python 依赖就绪'
}

# ------------------------------------------------------------
#  Step 5: Nuitka 编译 Python Sidecar（输出到 打包资源\dist\nuitka）
# ------------------------------------------------------------

if ($SkipSidecar) {
    Write-Step '5' '跳过 Sidecar 编译'
}
else {
    Write-Step '5' '编译 Python Sidecar（Nuitka standalone，目录式）...'
    $sidecarStart = Get-Date
    New-Item -ItemType Directory -Force -Path $nuitkaDir | Out-Null

    # MSVC link.exe 按系统 ANSI(GBK) 解析 .lnk 响应文件，--output-dir 含中文（如「打包资源」）
    # 会触发 LNK1104 路径乱码。因此先编译到纯 ASCII 临时目录，完成后再移入 dist\nuitka。
    $nuitkaTempDir = Join-Path $backendDir 'build'
    if (Test-Path -LiteralPath $nuitkaTempDir) { Remove-Item -LiteralPath $nuitkaTempDir -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $nuitkaTempDir | Out-Null

    $nuitkaArgs = @(
        'run', 'python', '-m', 'nuitka',
        '--standalone',
        '--remove-output',
        "--output-filename=$sidecarExeName",
        "--output-dir=$nuitkaTempDir",
        "--include-data-dir=$sidecarXml=hancast_sidecar/xml",
        '--include-package=hancast_sidecar',
        '--include-package=lxml',
        '--include-package=netifaces',
        '--nofollow-import-to=tkinter,unittest,test,distutils,setuptools,pip,_pytest,pytest',
        '--no-progress',
        '--assume-yes-for-downloads'
    )
    if (Test-Path -LiteralPath $iconIco) {
        $nuitkaArgs += "--windows-icon-from-ico=$iconIco"
    }
    $nuitkaArgs += $sidecarPy

    Push-Location $backendDir
    try {
        & uv @nuitkaArgs
        if ($LASTEXITCODE -ne 0) { throw "Nuitka 编译失败（退出码 $LASTEXITCODE）" }
    }
    finally { Pop-Location }

    $tempDist = Get-ChildItem -LiteralPath $nuitkaTempDir -Directory -Filter '*.dist' -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $tempDist) {
        Write-Err "Nuitka 未在 $nuitkaTempDir 下产出 .dist 目录"
        exit 1
    }

    # 移入 打包资源\dist\nuitka\
    Get-ChildItem -LiteralPath $nuitkaDir -Directory -Filter '*.dist' -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force
    Move-Item -LiteralPath $tempDist.FullName -Destination (Join-Path $nuitkaDir $tempDist.Name) -Force
    Remove-Item -LiteralPath $nuitkaTempDir -Recurse -Force -ErrorAction SilentlyContinue

    Write-OK "Sidecar 编译完成（$(Format-Duration ((Get-Date) - $sidecarStart))）"
}

$sidecarDist = Get-ChildItem -LiteralPath $nuitkaDir -Directory -Filter '*.dist' -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $sidecarDist -or -not (Test-Path -LiteralPath (Join-Path $sidecarDist.FullName $sidecarExeName))) {
    Write-Err "找不到有效的 Nuitka 产物目录（$nuitkaDir\*.dist\$sidecarExeName）"
    exit 1
}

# 删除 types/ 目录（防止与 Python 内置 types 模块冲突）
$typesDir = Join-Path $sidecarDist.FullName 'types'
if (Test-Path -LiteralPath $typesDir) {
    Remove-Item -LiteralPath $typesDir -Recurse -Force
    Write-Note '已清理冲突的 types\ 目录'
}

# ------------------------------------------------------------
#  Step 6: 编译前端 + Tauri 主程序（--no-bundle，仅出 HanCast.exe）
# ------------------------------------------------------------

if ($SkipTauri) {
    Write-Step '6' '跳过前端与 Tauri 编译'
    if (-not (Test-Path -LiteralPath $tauriExe)) {
        Write-Err "找不到 $tauriExe，无法跳过 Tauri 编译"
        exit 1
    }
    Write-Note "复用 $tauriExe"
}
else {
    Write-Step '6' '编译前端 + Tauri 主程序（cargo tauri build --no-bundle）...'
    $tauriStart = Get-Date
    Push-Location $root
    try {
        if (-not $SkipDeps -and -not (Test-Path -LiteralPath (Join-Path $root 'node_modules'))) {
            Write-Note '首次构建，安装 npm 依赖...'
            & npm install
            if ($LASTEXITCODE -ne 0) { throw "npm install 失败" }
        }
        & cargo tauri build --no-bundle
        if ($LASTEXITCODE -ne 0) { throw "cargo tauri build --no-bundle 失败（退出码 $LASTEXITCODE）" }
    }
    finally { Pop-Location }

    if (-not (Test-Path -LiteralPath $tauriExe)) {
        Write-Err "编译完成但找不到 $tauriExe"
        exit 1
    }
    Write-OK "Tauri 主程序就绪（$(Format-Duration ((Get-Date) - $tauriStart))，$(Format-Size (Get-Item -LiteralPath $tauriExe).Length)）"
}

# ------------------------------------------------------------
#  Step 7: 组装绿色包目录（所有下游打包的唯一上游）
# ------------------------------------------------------------

Write-Step '7' '组装绿色包目录（dist\win-x64\HanCast）...'

Stop-ProductProcesses
if (Test-Path -LiteralPath $stageDir) {
    Remove-Item -LiteralPath $stageDir -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $stageDir | Out-Null

# 7a. 复制 Nuitka sidecar 全部目录式产物
& robocopy $sidecarDist.FullName $stageDir /E /R:2 /W:2 /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { Write-Err "复制 Sidecar 产物失败（robocopy $LASTEXITCODE）"; exit 1 }

# 7b. 复制 HanCast.exe
Copy-Item -LiteralPath $tauriExe -Destination (Join-Path $stageDir 'HanCast.exe') -Force

# 7c. 从根目录 mpv\ 复制 MPV（过滤用户历史 watch_later 与缓存 cache）
$stageMpv = Join-Path $stageDir 'mpv'
New-Item -ItemType Directory -Force -Path $stageMpv | Out-Null
& robocopy $mpvSrcDir $stageMpv /E /XD watch_later cache /R:2 /W:2 /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { Write-Err "复制 MPV 失败（robocopy $LASTEXITCODE）"; exit 1 }

# 7d. 随包文档
foreach ($doc in @('LICENSE', 'README.md')) {
    $srcDoc = Join-Path $root $doc
    if (Test-Path -LiteralPath $srcDoc) { Copy-Item -LiteralPath $srcDoc -Destination $stageDir -Force }
}

# 7e. 完整性校验
foreach ($req in @('HanCast.exe', $sidecarExeName, 'hancast_sidecar/xml/Description.xml', 'mpv/mpv.exe', 'mpv/portable_config/mpv.conf')) {
    if (-not (Test-Path -LiteralPath (Join-Path $stageDir $req))) {
        Write-Err "绿色包校验失败，缺少: $req"
        exit 1
    }
}
$dllPydCount = (Get-ChildItem -LiteralPath $stageDir -File | Where-Object { $_.Extension -in @('.dll', '.pyd') }).Count
if ($dllPydCount -lt 5) {
    Write-Err "绿色包里只有 $dllPydCount 个 dll/pyd，疑似 Sidecar 产物异常"
    exit 1
}

Write-OK "绿色包目录就绪: $stageDir（$(Format-Size (Get-DirSize $stageDir))，$dllPydCount 个 dll/pyd）"

# ------------------------------------------------------------
#  Step 8: 绿色包 zip
# ------------------------------------------------------------

if ($NoPortable) {
    Write-Step '8' '跳过绿色包 zip'
}
else {
    Write-Step '8' '生成绿色包 zip...'
    New-Item -ItemType Directory -Force -Path $packages | Out-Null

    $zipPath = Join-Path $packages "HanCast-$Version-win-x64-portable.zip"
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }

    $zipStart = Get-Date
    Add-Type -AssemblyName System.IO.Compression.FileSystem -ErrorAction SilentlyContinue
    [System.IO.Compression.ZipFile]::CreateFromDirectory(
        $stageDir,
        $zipPath,
        [System.IO.Compression.CompressionLevel]::Optimal,
        $true)
    Write-OK "绿色包: $zipPath（$(Format-Size (Get-Item -LiteralPath $zipPath).Length)，$(Format-Duration ((Get-Date) - $zipStart))）"
}

# ------------------------------------------------------------
#  Step 9: exe 安装包（Inno Setup）
# ------------------------------------------------------------

if ($NoInstaller) {
    Write-Step '9' '跳过 exe 安装包'
}
else {
    Write-Step '9' '生成 exe 安装包（Inno Setup）...'

    if (-not (Test-Path -LiteralPath $issPath)) {
        Write-Err "找不到安装脚本: $issPath"
        exit 1
    }
    $iscc = Find-Iscc
    if (-not $iscc) {
        Write-Err '没找到 ISCC.exe（Inno Setup 6 未安装）'
        Write-Note '安装: winget install --id JRSoftware.InnoSetup --exact --source winget'
        exit 1
    }
    Write-Note "ISCC: $iscc"

    New-Item -ItemType Directory -Force -Path $packages | Out-Null
    $outputBase = "HanCast-$Version-win-x64-setup"
    $isccStart = Get-Date
    $isccArgs = @(
        "/DAppVersion=$Version"
        "/DAppVersion4=$version4"
        "/DSourceDir=$($stageDir.TrimEnd('\'))"
        "/DOutputDir=$($packages.TrimEnd('\'))"
        "/DOutputBase=$outputBase"
        $issPath
    )

    for ($attempt = 1; $attempt -le 2; $attempt++) {
        $isccLog = @()
        & $iscc @isccArgs 2>&1 | Tee-Object -Variable isccLog
        $isccCode = $LASTEXITCODE
        if ($isccCode -eq 0) { break }

        $blocked = ($isccLog -join "`n") -match 'EndUpdateResource|Resource update error'
        if ($blocked -and $attempt -eq 1) {
            Write-Warn '安装包被实时防护占着（EndUpdateResource failed），5 秒后重试一次'
            $partial = Join-Path $packages "$outputBase.exe"
            if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force -ErrorAction SilentlyContinue }
            Start-Sleep -Seconds 5
            continue
        }
        Write-Err "Inno Setup 编译失败（退出码 $isccCode）"
        exit 1
    }

    $setupPath = Join-Path $packages "$outputBase.exe"
    if (-not (Test-Path -LiteralPath $setupPath)) {
        Write-Err "安装包未生成: $setupPath"
        exit 1
    }
    Write-OK "安装包: $setupPath（$(Format-Size (Get-Item -LiteralPath $setupPath).Length)，$(Format-Duration ((Get-Date) - $isccStart))）"
}

# ------------------------------------------------------------
#  Step 10: MSIX 安装包
# ------------------------------------------------------------

if ($NoMsix) {
    Write-Step '10' '跳过 MSIX'
}
else {
    Write-Step '10' '生成 MSIX 安装包...'
    if (-not (Test-Path -LiteralPath $msixScript)) {
        Write-Err "找不到 MSIX 脚本: $msixScript"
        exit 1
    }
    & $msixScript -Version $Version -NoInstallPrompt
    if ($LASTEXITCODE -ne 0) {
        Write-Err "MSIX 打包失败（退出码 $LASTEXITCODE）"
        exit 1
    }
}

# ------------------------------------------------------------
#  完成汇总
# ------------------------------------------------------------

$totalDuration = (Get-Date) - $buildStart
Write-Host ""
Write-Host "  ========================================" -ForegroundColor Green
Write-Host "   HanCast 构建完成！耗时 $(Format-Duration $totalDuration)" -ForegroundColor Green
Write-Host "  ========================================" -ForegroundColor Green
Write-Host ""
Write-Host "  产物汇总（版本 $Version）：" -ForegroundColor Cyan
Write-Host "    绿色包目录: $stageDir"

$zipOut   = Join-Path $packages "HanCast-$Version-win-x64-portable.zip"
$setupOut = Join-Path $packages "HanCast-$Version-win-x64-setup.exe"
$msixOut  = Join-Path $packages "HanCast-$Version-win-x64.msix"
$cerOut   = Join-Path $packages "HanCast-test-$($Version.Split('.')[0..2] -join '.').0.cer"

if (Test-Path -LiteralPath $zipOut)   { Write-Host "    绿色包 zip: $zipOut ($(Format-Size (Get-Item -LiteralPath $zipOut).Length))" }
if (Test-Path -LiteralPath $setupOut) { Write-Host "    exe 安装包: $setupOut ($(Format-Size (Get-Item -LiteralPath $setupOut).Length))" }
if (Test-Path -LiteralPath $msixOut)  { Write-Host "    MSIX 商店包: $msixOut ($(Format-Size (Get-Item -LiteralPath $msixOut).Length))" }
if (Test-Path -LiteralPath $cerOut)   { Write-Host "    MSIX 证书 : $cerOut" }
Write-Host ""
