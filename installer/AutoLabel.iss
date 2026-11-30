; ============================================================================
; AutoLabel 主程序安装脚本（Inno Setup 6）
;
; 编译：  "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\AutoLabel.iss
; 产物：  installer\output\AutoLabel-Setup-<版本>.exe
; 前提：  先跑 py -3.11 -m PyInstaller build.spec 生成 dist\AutoLabel\
;
; 设计要点：
;   1. PrivilegesRequired=lowest + 装到 {localappdata} —— 免 UAC，且安装目录可写。
;      这同时规避了「WEIGHTS_ROOT 在只读目录 makedirs 会抛 PermissionError」（BUG-04）。
;   2. 不含 weights：主包约 3.5 GB，模型另装（AutoLabel-Models.iss）。
;   3. 数据目录不在安装目录内：launcher.pyw 的 _child_env() 会在打包态把
;      AUTOLABEL_DATA 指向 %LOCALAPPDATA%\AutoLabel\data，重装/升级不丢数据。
;   4. 写注册表 InstallPath，供模型安装包定位主程序位置。
; ============================================================================

#define MyAppName "AutoLabel"
#define MyAppVersion "0.1.0"
#define MyAppExeName "AutoLabel.exe"
#define BuildDir "..\dist\AutoLabel"

[Setup]
AppId={{7C4E1A52-9B3D-4F6E-8A21-5D0B7E9C3F14}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=AutoLabel
; 默认装到当前用户的 LocalAppData（免 UAC、安装目录可写）。安装时可用 /DIR="X:\AutoLabel" 覆盖。
; 数据目录不在这里指定：launcher.pyw 的 _child_env() 会在运行时取 <程序目录>-Data。
; 卸载只删程序目录，数据目录保留。
DefaultDirName={localappdata}\Programs\AutoLabel
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible
OutputDir=output
OutputBaseFilename=AutoLabel-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
; 需要足够空间：程序 3.5 GB + 暂存
ExtraDiskSpaceRequired=0
AllowNoIcons=yes

; Inno Setup 6 官方安装包不含简体中文语言文件（Languages\ 下没有 ChineseSimplified.isl，
; 只有日文/韩文等）。这里用默认英文向导；安装后的 MsgBox 提示是硬编码中文，不受影响。
; 若需中文向导：从 Inno Setup 翻译仓库下载 ChineseSimplified.isl 放进
; "%ProgramFiles(x86)%\Inno Setup 6\Languages\"，再把下面两行放开。
; [Languages]
; Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: checkedonce

[Files]
; 整个 dist\AutoLabel 目录原样安装（含 _internal）
Source: "{#BuildDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; 供 AutoLabel-Models.iss 定位主程序安装目录
Root: HKCU; Subkey: "Software\AutoLabel"; ValueType: string; ValueName: "InstallPath"; \
    ValueData: "{app}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\AutoLabel"; ValueType: string; ValueName: "Version"; \
    ValueData: "{#MyAppVersion}"; Flags: uninsdeletekey

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; \
    Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 只清程序目录内的残留；用户数据在 %LOCALAPPDATA%\AutoLabel\data，卸载不删
Type: filesandordirs; Name: "{app}\_internal\logs"
Type: dirifempty; Name: "{app}\_internal\weights"

[Code]
{ 安装完成后检查模型权重是否就位，缺失时明确告知影响范围 }
procedure CurStepChanged(CurStep: TSetupStep);
var
  WeightsDir: String;
begin
  if CurStep = ssPostInstall then
  begin
    WeightsDir := ExpandConstant('{app}\_internal\weights');
    if not DirExists(WeightsDir) then
    begin
      MsgBox('未检测到 AI 模型权重（weights）。' + #13#10 + #13#10 +
             '标注、浏览、导入导出等功能可以正常使用，' + #13#10 +
             '但「AI 预标注 / 分割 / 开放词表」等推理功能不可用。' + #13#10 + #13#10 +
             '需要完整功能请另行运行 AutoLabel-Models 安装包，' + #13#10 +
             '或手动把 weights 目录复制到：' + #13#10 + WeightsDir,
             mbInformation, MB_OK);
    end;
  end;
end;
