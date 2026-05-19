[Setup]
AppId={{A1B2C3D4-E5F6-7890-ABCD-EF1234567890}
AppName=PaglaERP
AppVersion=1.0
AppVerName=PaglaERP v1.0
AppPublisher=Your Company
AppPublisherURL=https://yourwebsite.com

DefaultDirName={autopf}\PaglaERP
DefaultGroupName=PaglaERP
DisableDirPage=no

OutputDir=Output
OutputBaseFilename=PaglaERP_Setup_v1.0
Compression=lzma
SolidCompression=yes

WizardStyle=modern
MinVersion=10.0
PrivilegesRequired=admin

VersionInfoVersion=1.0.0.0
VersionInfoDescription=PaglaERP Setup

UninstallDisplayName=PaglaERP
UninstallDisplayIcon={app}\PaglaERP.exe

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create Desktop Shortcut"; GroupDescription: "Additional options:"

[Files]
; ── Shudhu 2ta exe — templates+static exe er andar e baked ──
Source: "PaglaERP.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "app.exe";      DestDir: "{app}"; Flags: ignoreversion

; ── NOTE: templates\ ar static\ lagbe na ──
; Shob app.exe er moddhe ache --include-data-dir diye
; Static files first run e AppData\PaglaERP\static\ e auto-copy hobe

[Icons]
Name: "{group}\PaglaERP";           Filename: "{app}\PaglaERP.exe"
Name: "{group}\Uninstall PaglaERP"; Filename: "{uninstallexe}"
Name: "{commondesktop}\PaglaERP";   Filename: "{app}\PaglaERP.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\PaglaERP.exe"; Description: "Launch PaglaERP now"; Flags: nowait postinstall skipifsilent shellexec

[UninstallDelete]
; App folder clean — user data (AppData\PaglaERP) safe thakbe
Type: filesandordirs; Name: "{app}"

; ══════════════════════════════════════════════════════════
; User data: C:\Users\<name>\AppData\Roaming\PaglaERP\
;   ├── erp_database_new.db  ← Main DB
;   ├── erp_sk.bin           ← Secret key
;   ├── erp_salt.bin         ← Salt
;   └── static\uploads\      ← Product images
; Uninstall e DELETE HOBE NA — data safe thakbe
; ══════════════════════════════════════════════════════════
