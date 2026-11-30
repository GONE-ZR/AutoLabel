; ============================================================================
; AutoLabel 模型权重安装脚本（Inno Setup 6）—— 旁挂包
;
; 编译：  "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\AutoLabel-Models.iss
; 产物：  installer\output\AutoLabel-Models-<版本>.exe   （约 636 MB）
;
; 为什么单独一个包：
;   weights 有 636 MB，其中 gujianzhu-seg-v1.pt / yumi-seg-v1.pt 是自训练模型，
;   不可再生，必须随包；而主程序 3.5 GB 已经很重。拆开后：
;     - 只要程序：装主包
;     - 要完整功能：主包 + 本包
;     - 已有模型的人：只装主包，把 weights 手动放进去
;
; 安装位置由主程序写在注册表里的 InstallPath 决定，所以必须先装主程序。
; ============================================================================

#define MyAppName "AutoLabel"
#define MyAppVersion "0.1.0"
#define SrcWeights "..\weights"

[Setup]
AppId={{B2D85E41-6A7C-4C93-9F05-1E8A3D7B6C22}
AppName={#MyAppName} 模型
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} 模型 {#MyAppVersion}
AppPublisher=AutoLabel
; 默认值仅作兜底：实际目录由 [Code] 的 GetTargetDir 从注册表读取
DefaultDirName={localappdata}\Programs\AutoLabel
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible
OutputDir=output
OutputBaseFilename=AutoLabel-Models-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
DisableWelcomePage=no

; 同 AutoLabel.iss：官方不含中文语言文件，用默认英文向导，提示框仍为中文。
; [Languages]
; Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Files]
Source: "{#SrcWeights}\*"; DestDir: "{code:GetTargetDir}\_internal\weights"; \
    Flags: ignoreversion recursesubdirs createallsubdirs

[Run]
; 装完提示用户重启主程序使模型生效
Filename: "{code:GetTargetDir}\AutoLabel.exe"; Description: "启动 {#MyAppName}"; \
    Flags: nowait postinstall skipifsilent

[Code]
var
  TargetDir: String;

function GetTargetDir(Param: String): String;
begin
  Result := TargetDir;
end;

function InitializeSetup(): Boolean;
var
  S: String;
begin
  { 从主程序写入的注册表键读取安装目录 }
  if RegQueryStringValue(HKCU, 'Software\AutoLabel', 'InstallPath', S) then
  begin
    TargetDir := S;
    Result := True;
  end
  else
  begin
    { 注册表没有：退回默认路径，并确认该目录下确实有主程序 }
    TargetDir := ExpandConstant('{localappdata}\Programs\AutoLabel');
    if not FileExists(TargetDir + '\AutoLabel.exe') then
    begin
      MsgBox('没有找到 AutoLabel 主程序。' + #13#10 + #13#10 +
             '请先安装 AutoLabel 主程序（AutoLabel-Setup），' + #13#10 +
             '再运行本模型安装包。',
             mbError, MB_OK);
      Result := False;
      Exit;
    end;
    Result := True;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    MsgBox('模型权重已安装到：' + #13#10 + TargetDir + '\_internal\weights' + #13#10 + #13#10 +
           '如果 AutoLabel 正在运行，请先完全退出再重新启动，' + #13#10 +
           '否则推理功能仍会提示缺少权重。',
           mbInformation, MB_OK);
  end;
end;
