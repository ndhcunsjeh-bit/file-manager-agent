#define MyAppName "文件管理器"
#define MyAppVersion "1.4.3"
#define MyAppPublisher "FileManagerAgent"
#define MyAppExeName "FileManager.exe"

[Setup]
AppId={{7A9B9F3E-94E1-4D75-8A0B-6C9AE3E36B5D}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
VersionInfoVersion=1.4.3.0
VersionInfoProductVersion=1.4.3.0
VersionInfoDescription={#MyAppName} 安装程序
; Use the environment variable instead of Inno's {localappdata} shell-folder
; constant so Setup also starts correctly when the installer itself is saved
; under a non-ASCII (for example Chinese) folder or filename.
DefaultDirName={%LOCALAPPDATA}\Programs\FileManager
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\release
OutputBaseFilename=FileManager-1.4.3-Setup
SetupIconFile=app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
DisableWelcomePage=no
DisableReadyPage=no
DisableFinishedPage=no
SetupLogging=yes
UsePreviousAppDir=yes

[Files]
Source: "..\..\dist\FileManager\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{%APPDATA}\Microsoft\Windows\Start Menu\Programs\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
; 安装时自动在当前用户桌面创建快捷方式；卸载时由 Inno Setup 自动移除
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

; 卸载说明：
; - Inno Setup 仅移除本安装程序写入的 Program Files 目录（默认 %LOCALAPPDATA%\Programs\FileManager）
;   及开始菜单与桌面快捷方式。
; - 不触碰任何用户工作区，包括其中的“课程归档”和“.file_manager\quarantine”。
; - 不自动删除 %LOCALAPPDATA%\FileManager 下的业务数据库、日志或 Windows 凭据管理器中的密钥；
;   如需彻底清理应用数据，请由用户在“设置 → 隐私与本地数据”中清理或手动备份后移除。
