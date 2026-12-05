; CA Doc Sorter - Windows installer (Inno Setup 6). Per-user install: no admin rights needed.
#define AppName "CA Doc Sorter"
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\CA Doc Sorter"
#endif

[Setup]
AppId={{8C2E6F1A-4B7D-4E2A-9C3F-CA0D0C5047E1}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=CA Doc Sorter
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir=..\..\dist\installer
OutputBaseFilename=CA-Doc-Sorter-{#AppVersion}-Windows-Setup
SetupIconFile=..\..\casorter\static\icon.ico
UninstallDisplayIcon={app}\{#AppName}.exe
Compression=lzma2/max
SolidCompression=yes
; Paddle's libraries are large: compress in a separate 64-bit process (the 32-bit compiler ran out of memory)
LZMAUseSeparateProcess=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "Start CA Doc Sorter when I log in (recommended)"; GroupDescription: "Background sorting:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppName}.exe"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#AppName}.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "CADocSorter"; \
  ValueData: """{app}\{#AppName}.exe"" --background"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\{#AppName}.exe"; Description: "Open CA Doc Sorter now"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "taskkill.exe"; Parameters: "/IM ""{#AppName}.exe"" /F"; Flags: runhidden; RunOnceId: "StopApp"

[UninstallDelete]
; Your firm drive (documents + register) is never touched. Only app settings/logs are removed.
Type: filesandordirs; Name: "{userappdata}\CADocSorter"
