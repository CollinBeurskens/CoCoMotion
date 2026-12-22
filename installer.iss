; installer.iss — Inno Setup script for CoCoMotion
#define AppName "CoCoMotion"
#define AppVersion "1.0"
#define AppPublisher "Collin Beurskens"

[Setup]
AppId={{8E6B0F7C-4A1D-4D2E-9C4E-1B7A8F3C9D21}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=dist_installer
OutputBaseFilename=CoCoMotionSetup
SetupIconFile=installer.ico
UninstallDisplayIcon={app}\icon.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"
Name: "startmenuicon"; Description: "Create a &Start Menu shortcut"; GroupDescription: "Additional icons:"

[Files]
Source: "dist\CoCoMotion.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "icon.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autodesktop}\CoCoMotion"; Filename: "{app}\CoCoMotion.exe"; IconFilename: "{app}\icon.ico"; Tasks: desktopicon
Name: "{autoprograms}\CoCoMotion"; Filename: "{app}\CoCoMotion.exe"; IconFilename: "{app}\icon.ico"; Tasks: startmenuicon
Name: "{autoprograms}\Uninstall CoCoMotion"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\CoCoMotion.exe"; Description: "Launch CoCoMotion"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\CoCoMotion"