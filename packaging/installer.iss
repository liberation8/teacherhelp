; TeacherHelper optional Inno Setup 6 installer script.
; OPTIONAL / NOT BUILT by build_portable.ps1 and NOT validated on this machine.
; Prerequisites: Inno Setup 6 (https://jrsoftware.org/isinfo.php) and a finished
; "scripts\build_portable.ps1" run (dist\TeacherHelper must exist).
; Compile: iscc packaging\installer.iss   -> dist\TeacherHelper-Setup-win64.exe
; Installs per-user (no admin rights): %LOCALAPPDATA%\Programs\TeacherHelper.
; The Vosk offline model is NOT included in the installer.

#define MyAppName "老师授课 AI 助手"
#define MyAppVersion "1.2.0"
#define MyAppPublisher "TeacherHelper"
#define MyAppExeName "TeacherHelper.exe"

[Setup]
AppId={{7D3C2B5A-6E4F-4B8C-9A51-3F2E1D0C4B6A}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\TeacherHelper
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=TeacherHelper-Setup-win64
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: unchecked

[Files]
Source: "..\dist\TeacherHelper\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent
