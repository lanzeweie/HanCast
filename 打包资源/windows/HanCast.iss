; HanCast Windows 安装包（Inno Setup 6）
;
; 由 ..\windows-build.ps1 调用：
;   ISCC.exe /DAppVersion=2.1.6 /DAppVersion4=2.1.6.0 /DSourceDir=<stage> /DOutputDir=<packages> /DOutputBase=<name> HanCast.iss
; 下面的 #ifndef 默认值只用于在这个目录里单独编译试跑。
;
; 安装布局与绿色包完全一致：HanCast.exe + hancast-sidecar.exe + 散装 dll/pyd + mpv\ 平铺在 {app} 下。
; 编码：UTF-8（无 BOM）。Inno Setup 6.3+ 原生支持无 BOM UTF-8。

#define MyAppName "HanCast"
#define MyAppExeName "HanCast.exe"
#define MyAppPublisher "涵涵大王 (lanzeweie)"
#define MyAppContact "lanzeweie@foxmail.com"
#define MyAppURL "https://github.com/lanzeweie/HanCast"

#define HasSimplifiedChinese FileExists(AddBackslash(SourcePath) + "languages\ChineseSimplified.isl")

#ifndef AppVersion
  #define AppVersion "2.1.6"
#endif
#ifndef AppVersion4
  #define AppVersion4 "2.1.6.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\win-x64\HanCast"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist\packages"
#endif
#ifndef OutputBase
  #define OutputBase "HanCast-" + AppVersion + "-win-x64-setup"
#endif

[Setup]
; AppId 唯一标识 HanCast 的升级链路，绝不要给别的软件复用。
AppId={{6F3A9D4E-2B81-4C7A-9E15-8D4C2A7B5F12}
AppName={cm:AppDisplayName}
AppVersion={#AppVersion}
AppVerName={cm:AppDisplayName} {#AppVersion}
VersionInfoVersion={#AppVersion4}
AppPublisher={#MyAppPublisher}
AppContact={#MyAppContact}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
VersionInfoCompany={#MyAppPublisher}
VersionInfoProductName={#MyAppName}
VersionInfoDescription={#MyAppName} Setup
VersionInfoCopyright=Copyright © 2026 涵涵大王
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={cm:AppDisplayName}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#OutputDir}
OutputBaseFilename={#OutputBase}
SetupIconFile=..\..\src-tauri\icons\icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
ShowLanguageDialog=no
AllowNoIcons=yes

[Languages]
; 英文在前做兜底；简体中文系统会自动匹配 vendored 的 ChineseSimplified.isl。
Name: "english"; MessagesFile: "compiler:Default.isl"
#if HasSimplifiedChinese
Name: "chinesesimplified"; MessagesFile: "languages\ChineseSimplified.isl"
#endif

[CustomMessages]
AppDisplayName=HanCast
#if HasSimplifiedChinese
chinesesimplified.AppDisplayName=HanCast
#endif

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; 整个绿色包目录：HanCast.exe + hancast-sidecar.exe + 散装 dll/pyd + hancast_sidecar\xml\ + mpv\ + 文档。
; 用户配置与日志存在 %APPDATA%\HanCast，不在安装目录，升级和重装不会覆盖。
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[UninstallDelete]
; 清理运行期在安装目录可能产生的临时文件（例如 mpv portable_config\watch_later 或 cache）。
Type: filesandordirs; Name: "{app}\mpv\portable_config\watch_later"
Type: filesandordirs; Name: "{app}\mpv\portable_config\cache"
Type: filesandordirs; Name: "{app}"

[Icons]
Name: "{group}\{cm:AppDisplayName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{cm:AppDisplayName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
procedure KillRunningProcesses();
var
  ResultCode: Integer;
begin
  Exec('taskkill.exe', '/f /im "HanCast.exe"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec('taskkill.exe', '/f /im "hancast-sidecar.exe"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function InitializeSetup(): Boolean;
begin
  KillRunningProcesses();
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    KillRunningProcesses();
  end;
end;
