#ifndef AppVersion
  #define AppVersion "1.1.0"
#endif

[Setup]
AppId={{8D4F62C1-43D9-4A6A-B59E-6B9F354C1102}
AppName=Avanovis
AppVersion={#AppVersion}
AppPublisher=Ali Hajjian
AppPublisherURL=https://github.com/w15800974-debug
AppSupportURL=https://github.com/w15800974-debug/avanovis
AppUpdatesURL=https://github.com/w15800974-debug/avanovis/releases
DefaultDirName={autopf}\Avanovis
DefaultGroupName=Avanovis
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=Avanovis-{#AppVersion}-windows-x64-setup
SetupIconFile=avanovis.ico
UninstallDisplayIcon={app}\Avanovis.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked
Name: "startup"; Description: "Start Avanovis in the system tray on Windows sign-in"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
Source: "..\dist\Avanovis\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Avanovis"; Filename: "{app}\Avanovis.exe"
Name: "{autodesktop}\Avanovis"; Filename: "{app}\Avanovis.exe"; Tasks: desktopicon
Name: "{userstartup}\Avanovis"; Filename: "{app}\Avanovis.exe"; Parameters: "--hidden"; Tasks: startup

[Run]
Filename: "{app}\Avanovis.exe"; Description: "Launch Avanovis"; Flags: nowait postinstall skipifsilent
