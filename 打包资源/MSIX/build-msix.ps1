<#
.SYNOPSIS
    HanCast MSIX 打包：把绿色包目录重新封装成 MSIX。

.DESCRIPTION
    只读 ..\dist\win-x64\HanCast（由 ..\windows-build.ps1 产出），
    写本目录的 build-msix\ 与 ..\dist\packages，不改动上游产物。

    不传证书时自动生成（或复用）自签名证书并签名，同时导出 .cer 到 packages。
    拿到 .cer 的人先导入「受信任的根证书颁发机构」，再双击 .msix 即可安装。
    正式上架 Microsoft Store 时直接上传 .msix，微软会用商店证书重新签名。

    版本号默认读 package.json 的 version。MSIX 只接受四段式且
    Revision 必须为 0（商店规则），多出来的段会被丢掉。

.PARAMETER Version
    覆盖版本号；不传则读 package.json。

.PARAMETER Publisher
    覆盖 Identity Publisher（形如 CN=GUID）。默认读取清单模板。

.PARAMETER PackageName
    覆盖 Identity Name，默认读取清单模板。

.PARAMETER PfxPath
    用指定的 .pfx 签名。不传则走自签名。

.PARAMETER PfxPassword
    .pfx 密码。也可用环境变量 MSIX_PFX_PASSWORD。

.PARAMETER CertificateThumbprint
    用 CurrentUser\My 里已有证书的指纹签名。

.PARAMETER SkipVfs
    复用 build-msix\VFS，不重新复制上游产物（只改了清单/图标时用）。

.PARAMETER NoInstallPrompt
    打包完不询问是否安装到本机。

.EXAMPLE
    .\build-msix.ps1
    .\build-msix.ps1 -SkipVfs -NoInstallPrompt
#>

param(
    [string]$Version               = '',
    [string]$Publisher             = '',
    [string]$PackageName           = '',
    [string]$PfxPath               = '',
    [string]$PfxPassword           = '',
    [string]$CertificateThumbprint = '',
    [switch]$SkipVfs,
    [switch]$NoInstallPrompt
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# ------------------------------------------------------------
#  路径
# ------------------------------------------------------------

$msixDir       = $PSScriptRoot                                  # 打包资源\MSIX
$resRoot       = Split-Path -Parent $msixDir                    # 打包资源
$repoRoot      = Split-Path -Parent $resRoot                    # 仓库根
$pkgJson       = Join-Path $repoRoot 'package.json'
$buildDir      = Join-Path $msixDir 'build-msix'
$vfsDir        = Join-Path $buildDir 'VFS'
$assetsDir     = Join-Path $buildDir 'Assets'
$iconDir       = Join-Path $resRoot 'HanCast-ico'               # 图标总目录（MSIX 商店命名 + Linux hicolor 尺寸）
$stageDir      = Join-Path $resRoot 'dist/win-x64/HanCast'
$packagesDir   = Join-Path $resRoot 'dist/packages'
$manifestTpl   = Join-Path $msixDir 'AppxManifest.xml'
$priConfig     = Join-Path $msixDir 'priconfig.xml'
$resourcesSrc  = Join-Path $msixDir 'Resources'
$requiredFiles = @('HanCast.exe', 'hancast-sidecar.exe', 'hancast_sidecar/xml/Description.xml', 'mpv/mpv.exe')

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

# ------------------------------------------------------------
#  版本号
# ------------------------------------------------------------

function Get-ProductVersion {
    param([string]$Path)
    if (-not (Test-Path $Path)) { return $null }
    $obj = Get-Content -LiteralPath $Path -Raw -Encoding utf8 | ConvertFrom-Json
    if (-not $obj.version) { return $null }
    return "$($obj.version)".Trim()
}

# 2.1.6 → 2.1.6.0；2.1.6.4 → 2.1.6.0（MSIX 要求 Revision=0）。
function ConvertTo-MsixVersion {
    param([string]$Value)

    $clean = ($Value.Trim() -replace '^[vV]', '') -replace '[-+].*$', ''
    if (-not $clean) { throw "版本号为空，无法生成 MSIX 版本" }

    $parts = $clean.Split('.')
    $nums = @('0', '0', '0')
    for ($i = 0; $i -lt [math]::Min(3, $parts.Count); $i++) {
        $n = 0
        if (-not [int]::TryParse($parts[$i], [ref]$n) -or $n -lt 0) {
            throw "版本号段不合法: '$($parts[$i])'（原始值 '$Value'）"
        }
        if ($n -gt 65535) { $n = 65535 }
        $nums[$i] = "$n"
    }
    return ($nums -join '.') + '.0'
}

# ------------------------------------------------------------
#  Windows SDK 工具定位
# ------------------------------------------------------------

function Get-KitRoots {
    $roots = @()

    $envSdk = $env:WindowsSdkDir
    if ($envSdk -and (Test-Path $envSdk)) { $roots += $envSdk.TrimEnd('\') }

    foreach ($key in @('HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows Kits\Installed Roots',
                       'HKLM:\SOFTWARE\Microsoft\Windows Kits\Installed Roots')) {
        if (Test-Path $key) {
            $kits = (Get-ItemProperty $key -ErrorAction SilentlyContinue).KitsRoot10
            if ($kits -and (Test-Path $kits)) { $roots += $kits.TrimEnd('\') }
        }
    }

    foreach ($envName in @('ProgramFiles(x86)', 'ProgramFiles')) {
        $base = [Environment]::GetEnvironmentVariable($envName)
        if ($base) {
            $kit = Join-Path $base 'Windows Kits\10'
            if (Test-Path $kit) { $roots += $kit }
        }
    }

    return @($roots | Select-Object -Unique)
}

function Resolve-SdkTool {
    param([string]$Name)

    $cmd = Get-Command "$Name.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }

    foreach ($kit in (Get-KitRoots)) {
        $binDir = Join-Path $kit 'bin'
        if (Test-Path $binDir) {
            $versions = Get-ChildItem $binDir -Directory -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -match '^\d+(\.\d+)+$' } |
                Sort-Object { [version]$_.Name } -Descending
            foreach ($v in $versions) {
                $candidate = Join-Path $v.FullName "x64\$Name.exe"
                if (Test-Path $candidate) { return $candidate }
            }
        }
        $direct = Join-Path $kit "App Certification Kit\$Name.exe"
        if (Test-Path $direct) { return $direct }
    }
    return $null
}

# ------------------------------------------------------------
#  横幅
# ------------------------------------------------------------

Write-Host ""
Write-Host "  ========================================" -ForegroundColor Yellow
Write-Host "   HanCast MSIX 打包脚本"                  -ForegroundColor Yellow
Write-Host "  ========================================" -ForegroundColor Yellow
Write-Host ""

$startTime = Get-Date

# ------------------------------------------------------------
#  1/9 版本号
# ------------------------------------------------------------

Write-Step '1/9' '确定版本号...'

if (-not $Version) {
    $Version = Get-ProductVersion $pkgJson
}
if (-not $Version) {
    Write-Err "无法从 package.json 读取版本号，且未传 -Version"
    exit 1
}
$ver4 = ConvertTo-MsixVersion $Version
Write-OK "版本 $Version（MSIX 版本 $ver4）"

# ------------------------------------------------------------
#  2/9 清单模板
# ------------------------------------------------------------

Write-Step '2/9' '校验清单模板...'

if (-not (Test-Path -LiteralPath $manifestTpl)) {
    Write-Err "找不到清单模板: $manifestTpl"
    exit 1
}

[xml]$tplXml = Get-Content -LiteralPath $manifestTpl -Raw -Encoding utf8
$identityName = if ($PackageName) { $PackageName } else { $tplXml.Package.Identity.Name }
$identityPub  = if ($Publisher)   { $Publisher }   else { $tplXml.Package.Identity.Publisher }
Write-OK "Name      = $identityName"
Write-OK "Publisher = $identityPub"

# ------------------------------------------------------------
#  3/9 Windows SDK 工具
# ------------------------------------------------------------

Write-Step '3/9' '定位 Windows SDK 工具...'

$makeappx = Resolve-SdkTool 'makeappx'
$makepri  = Resolve-SdkTool 'makepri'
$signtool = Resolve-SdkTool 'signtool'

$missingTools = @()
if (-not $makeappx) { $missingTools += 'makeappx.exe' }
if (-not $makepri)  { $missingTools += 'makepri.exe' }
if (-not $signtool) { $missingTools += 'signtool.exe' }

if ($missingTools.Count -gt 0) {
    Write-Err "缺少 Windows SDK 工具: $($missingTools -join ', ')"
    Write-Note '安装: winget install --id Microsoft.WindowsSDK.10.0.26100'
    exit 1
}
Write-OK "makeappx: $makeappx"
Write-OK "makepri : $makepri"
Write-OK "signtool: $signtool"

# ------------------------------------------------------------
#  4/9 上游绿色包校验
# ------------------------------------------------------------

Write-Step '4/9' '校验上游绿色包...'

if (-not $SkipVfs) {
    if (-not (Test-Path -LiteralPath $stageDir)) {
        Write-Err "上游绿色包不存在: $stageDir"
        Write-Note '请先运行: ..\windows-build.ps1 -NoInstaller'
        exit 1
    }
    foreach ($req in $requiredFiles) {
        if (-not (Test-Path -LiteralPath (Join-Path $stageDir $req))) {
            Write-Err "上游绿色包缺少关键文件: $req"
            exit 1
        }
    }
    Write-OK "上游绿色包完整: $stageDir"
}
else {
    if (-not (Test-Path -LiteralPath (Join-Path $vfsDir 'HanCast.exe'))) {
        Write-Err "-SkipVfs 但 $vfsDir\HanCast.exe 不存在"
        exit 1
    }
    Write-Note "跳过上游复制，复用 $vfsDir"
}

# ------------------------------------------------------------
#  5/9 组装 build-msix（VFS + Assets + Resources + AppxManifest）
# ------------------------------------------------------------

Write-Step '5/9' '组装 build-msix 目录...'

New-Item -ItemType Directory -Force -Path $buildDir | Out-Null

# 5a. VFS
if (-not $SkipVfs) {
    if (Test-Path -LiteralPath $vfsDir) {
        Remove-Item -LiteralPath $vfsDir -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $vfsDir | Out-Null
    & robocopy $stageDir $vfsDir /E /R:2 /W:2 /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) {
        Write-Err "复制 VFS 失败（robocopy 退出码 $LASTEXITCODE）"
        exit 1
    }
    Write-OK 'VFS 就绪'
}

# 5b. Assets
if (-not (Test-Path -LiteralPath $iconDir)) {
    Write-Err "缺少图标素材目录: $iconDir"
    exit 1
}
if (Test-Path -LiteralPath $assetsDir) { Remove-Item -LiteralPath $assetsDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $assetsDir | Out-Null

# 大小写敏感：只取大写 HANCAST-* / StoreLogo* 商店图标，排除 Linux 的 HanCast-<size>.png
$iconFiles = @(Get-ChildItem -LiteralPath $iconDir -File -Filter '*.png' |
    Where-Object { $_.Name -clike 'HANCAST-*' -or $_.Name -clike 'StoreLogo*' })
if ($iconFiles.Count -eq 0) {
    Write-Err "$iconDir 里没有商店图标（HANCAST-* / StoreLogo*）"
    exit 1
}
foreach ($f in $iconFiles) {
    Copy-Item -LiteralPath $f.FullName -Destination $assetsDir -Force
}
Write-Note "图标 $($iconFiles.Count) 个"

$requiredAssets = @(
    'StoreLogo.png',
    'HANCAST-Square44x44Logo.png',
    'HANCAST-Square71x71Logo.png',
    'HANCAST-Square150x150Logo.png',
    'HANCAST-Square310x310Logo.png',
    'HANCAST-Wide310x150Logo.png'
)
$missingAssets = @($requiredAssets | Where-Object { -not (Test-Path -LiteralPath (Join-Path $assetsDir $_)) })
if ($missingAssets.Count -gt 0) {
    Write-Err "缺少清单引用的图标: $($missingAssets -join ', ')"
    exit 1
}
Write-OK 'Assets 就绪'

# 5c. Resources（多语言显示名）
$resourcesDir = Join-Path $buildDir 'Resources'
if (-not (Test-Path -LiteralPath $resourcesSrc)) {
    Write-Err "缺少语言资源目录: $resourcesSrc"
    exit 1
}
if (Test-Path -LiteralPath $resourcesDir) { Remove-Item -LiteralPath $resourcesDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $resourcesDir | Out-Null
Copy-Item -Path (Join-Path $resourcesSrc '*') -Destination $resourcesDir -Recurse -Force
$reswFiles = @(Get-ChildItem -LiteralPath $resourcesDir -Recurse -File -Filter '*.resw')
if ($reswFiles.Count -eq 0) {
    Write-Err "$resourcesSrc 里没有 .resw 文件"
    exit 1
}
Write-OK "Resources 就绪（$($reswFiles.Count) 个 .resw）"

# 5d. 生成 build-msix\AppxManifest.xml
$manifestText = Get-Content -LiteralPath $manifestTpl -Raw -Encoding utf8
$manifestText = [regex]::Replace($manifestText, '(<Identity\s[^>]*Name=")[^"]*(")', "`${1}$identityName`${2}")
$manifestText = [regex]::Replace($manifestText, '(<Identity\s[^>]*Publisher=")[^"]*(")', "`${1}$identityPub`${2}")
$manifestText = [regex]::Replace($manifestText, '(<Identity\s[^>]*Version=")[^"]*(")', "`${1}$ver4`${2}")
$outManifest  = Join-Path $buildDir 'AppxManifest.xml'
[IO.File]::WriteAllText($outManifest, $manifestText, [Text.UTF8Encoding]::new($false))
Write-OK 'AppxManifest.xml 已生成'

# ------------------------------------------------------------
#  6/9 resources.pri
# ------------------------------------------------------------

Write-Step '6/9' '生成 resources.pri...'

if (-not (Test-Path -LiteralPath $priConfig)) {
    Write-Err "找不到 priconfig 模板: $priConfig"
    exit 1
}

Get-ChildItem -LiteralPath $buildDir -Filter 'resources*.pri' -File -ErrorAction SilentlyContinue | Remove-Item -Force
$priOutput = Join-Path $buildDir 'resources.pri'

$resourceList = Join-Path $buildDir 'Assets.resfiles'
$resourceEntries = @($iconFiles | ForEach-Object { "Assets\$($_.Name)" })
foreach ($resw in $reswFiles) {
    $relResw = $resw.FullName.Substring($buildDir.Length).TrimStart('\')
    $resourceEntries += $relResw
}
[IO.File]::WriteAllText($resourceList, ($resourceEntries -join "`r`n") + "`r`n", [Text.UTF8Encoding]::new($false))

& $makepri new /pr $buildDir /cf $priConfig /of $priOutput /o 2>&1 | ForEach-Object {
    if ("$_" -match 'Error|AlternateForm|Finished') { Write-Note "$_" }
}
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $priOutput)) {
    Write-Err "makepri 生成失败（退出码 $LASTEXITCODE）"
    exit 1
}
Remove-Item -LiteralPath $resourceList -Force -ErrorAction SilentlyContinue
Write-OK "resources.pri $(Format-Size (Get-Item -LiteralPath $priOutput).Length)"

# ------------------------------------------------------------
#  7/9 makeappx 打包
# ------------------------------------------------------------

Write-Step '7/9' '打包 MSIX（makeappx）...'

New-Item -ItemType Directory -Force -Path $packagesDir | Out-Null
$msixPath = Join-Path $packagesDir "HanCast-$Version-win-x64.msix"
if (Test-Path -LiteralPath $msixPath) { Remove-Item -LiteralPath $msixPath -Force }

& $makeappx pack /d $buildDir /p $msixPath /o /l 2>&1 | ForEach-Object {
    if ("$_" -match 'Error|Warning|succeeded') { Write-Note "$_" }
}
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $msixPath)) {
    Write-Err "makeappx 打包失败（退出码 $LASTEXITCODE）"
    exit 1
}
Write-OK "MSIX: $msixPath（$(Format-Size (Get-Item -LiteralPath $msixPath).Length)）"

# ------------------------------------------------------------
#  8/9 signtool 签名（默认自动自签名并导出 .cer）
# ------------------------------------------------------------

Write-Step '8/9' '签名 MSIX...'

$autoSign    = (-not $PfxPath) -and (-not $CertificateThumbprint)
$thumbprint  = $CertificateThumbprint
$signingHint = ''

if ($autoSign) {
    $store = [System.Security.Cryptography.X509Certificates.X509Store]::new('My', 'CurrentUser')
    $store.Open('ReadOnly')
    try {
        $cert = $store.Certificates |
            Where-Object {
                $_.HasPrivateKey -and
                $_.Subject -eq $identityPub -and
                $_.NotAfter -gt (Get-Date).AddDays(7) -and
                # EnhancedKeyUsageList 的元素是 PowerShell 包装的 EnhancedKeyUsageRepresentation，
                # ToString 形如「代码签名 (1.3.6.1.5.5.7.3.3)」，没有可依赖的 ObjectId/Value 属性
                ("$($_.EnhancedKeyUsageList)" -match '1\.3\.6\.1\.5\.5\.7\.3\.3')
            } |
            Sort-Object NotAfter -Descending |
            Select-Object -First 1
    }
    finally { $store.Close() }

    if (-not $cert) {
        Write-Note "未找到 Subject='$identityPub' 的可用证书，正在生成自签名测试证书..."
        if (-not (Get-PSDrive -Name Cert -ErrorAction SilentlyContinue)) {
            New-PSDrive -Name Cert -PSProvider Certificate -Root '\' -ErrorAction SilentlyContinue | Out-Null
        }
        $cert = New-SelfSignedCertificate `
            -Type Custom `
            -Subject $identityPub `
            -KeyUsage DigitalSignature `
            -FriendlyName "HanCast Test Signing" `
            -CertStoreLocation 'Cert:\CurrentUser\My' `
            -TextExtension @('2.5.29.37={text}1.3.6.1.5.5.7.3.3', '2.5.29.19={text}') `
            -NotAfter (Get-Date).AddYears(5)
        Write-OK "已新建证书: $($cert.Thumbprint)（到期 $($cert.NotAfter.ToString('yyyy-MM-dd'))）"
    }
    else {
        $certLabel = if ($cert.FriendlyName) { $cert.FriendlyName } else { '(无友好名)' }
        Write-Note "复用已有证书: $certLabel $($cert.Thumbprint)，到期 $($cert.NotAfter.ToString('yyyy-MM-dd'))"
    }

    $thumbprint  = $cert.Thumbprint
    $cerPath     = Join-Path $packagesDir "HanCast-test-$ver4.cer"
    [IO.File]::WriteAllBytes($cerPath, $cert.Export([System.Security.Cryptography.X509Certificates.X509ContentType]::Cert))
    Write-OK "测试证书: $cerPath"
    $signingHint = $cerPath
}

$signArgs = @('sign', '/fd', 'SHA256')
if ($PfxPath) {
    if (-not (Test-Path -LiteralPath $PfxPath)) {
        Write-Err "找不到 .pfx: $PfxPath"
        exit 1
    }
    $signArgs += @('/f', (Resolve-Path -LiteralPath $PfxPath).ProviderPath)
    $effectivePwd = if ($PfxPassword) { $PfxPassword } else { $env:MSIX_PFX_PASSWORD }
    if ($effectivePwd) { $signArgs += @('/p', $effectivePwd) }
}
else {
    $signArgs += @('/sha1', $thumbprint)
}
$signArgs += $msixPath

& $signtool @signArgs 2>&1 | ForEach-Object {
    if ("$_" -match 'Error|Successfully|Number of') { Write-Note "$_" }
}
if ($LASTEXITCODE -ne 0) {
    Write-Err "signtool 签名失败（退出码 $LASTEXITCODE）"
    exit 1
}
Write-OK '签名完成'

# ------------------------------------------------------------
#  9/9 汇总与本机安装提示
# ------------------------------------------------------------

Write-Step '9/9' '完成'

$elapsed = (Get-Date) - $startTime
Write-Host ""
Write-Host "  MSIX 打包完成（$([math]::Round($elapsed.TotalSeconds, 1))s）" -ForegroundColor Green
Write-Host "    安装包:   $msixPath" -ForegroundColor Cyan
if ($signingHint) {
    Write-Host "    测试证书: $signingHint" -ForegroundColor Cyan
    Write-Note '分发给测试机：先双击 .cer 导入「受信任的根证书颁发机构」，再双击 .msix 安装'
    Write-Note '上架微软商店：直接上传 .msix 即可，微软会用商店证书重新签名'
}
Write-Host ""

if (-not $NoInstallPrompt) {
    if (Ask-YesNo '是否立即安装到本机（先卸载旧版）？' $false) {
        if ($signingHint) {
            Import-Certificate -FilePath $signingHint -CertStoreLocation 'Cert:\CurrentUser\Root' | Out-Null
        }
        @('HanCast', 'hancast-sidecar') | ForEach-Object {
            Get-Process -Name $_ -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
        }
        Get-AppxPackage -Name $identityName -ErrorAction SilentlyContinue | Remove-AppxPackage
        Add-AppxPackage -Path $msixPath
        Write-OK '已安装到本机'
    }
}
