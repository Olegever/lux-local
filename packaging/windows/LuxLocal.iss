; Installer of the gateway as a Windows service. Built by build.ps1.
; Program: Program Files\LuxLocal. Settings, history, passwords: ProgramData\LuxLocal, kept on update and on removal.
#define Service "LuxLocal"
#define Dashboard "http://127.0.0.1:48890/"

[Setup]
AppId={{7D0B4C0E-52C1-4C55-9A0E-6B1D3F2A9E48}
AppName=LuxLocal
AppVersion={#AppVersion}
AppPublisher=LuxLocal
DefaultDirName={autopf}\LuxLocal
DisableDirPage=yes
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
PrivilegesRequired=admin
OutputBaseFilename=LuxLocal-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName=LuxLocal
; The gateway must never be killed: the dongle may then refuse every connection. This installer stops the service itself.
CloseApplications=no

[Languages]
Name: "uk"; MessagesFile: "compiler:Languages\Ukrainian.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
uk.OpenDashboard=Відкрити дашборд
en.OpenDashboard=Open the dashboard
uk.StopFailed=Не вдалося зупинити службу LuxLocal. Зупиніть її у «Службах» Windows і запустіть встановлення ще раз.
en.StopFailed=The LuxLocal service could not be stopped. Stop it in Windows Services and run the installer again.
uk.PortBusy=Порт 48890 на цьому комп'ютері зайнятий. Можливо, шлюз уже запущено без встановлювача. Донгл приймає лише одне з'єднання, тож спершу зупиніть ту програму.
en.PortBusy=Port 48890 on this computer is in use. The gateway may already be running without the installer. The dongle accepts only one connection, so stop that program first.
uk.StepFailed=Не вдалося налаштувати службу LuxLocal. Крок: %1, код %2.
en.StepFailed=The LuxLocal service could not be set up. Step: %1, code %2.
uk.DataKept=Налаштування, історія й паролі лишилися в папці %1. Якщо вони більше не потрібні, видаліть її.
en.DataKept=Settings, history and passwords are still in %1. Delete that folder if you no longer need them.

[InstallDelete]
; nothing of the previous version may stay beside the new one; the service is stopped by now
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\app"

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\LuxLocal"; Filename: "{#Dashboard}"; IconFilename: "{sys}\shell32.dll"; IconIndex: 13

[Run]
Filename: "{#Dashboard}"; Description: "{cm:OpenDashboard}"; Flags: postinstall shellexec nowait skipifsilent

[UninstallRun]
Filename: "{sys}\net.exe"; Parameters: "stop {#Service}"; Flags: runhidden; RunOnceId: "stop"
Filename: "{app}\LuxLocal.exe"; Parameters: "uninstall"; Flags: runhidden; RunOnceId: "remove"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""LuxLocal"""; Flags: runhidden; RunOnceId: "firewall"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\app"

[Code]
function Call(const Exe, Params: String): Integer;
begin
  if not Exec(Exe, Params, '', SW_HIDE, ewWaitUntilTerminated, Result) then
    Result := -1;
  Log(Format('%s %s: %d', [Exe, Params, Result]));
end;

function Sys(const Exe, Params: String): Integer;
begin
  Result := Call(ExpandConstant('{sys}\') + Exe, Params);
end;

function PowerShell(const Script: String): Integer;
begin
  Result := Sys('WindowsPowerShell\v1.0\powershell.exe', '-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "' + Script + '"');
end;

function ServiceExists: Boolean;
begin
  Result := Sys('sc.exe', 'query {#Service}') = 0;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if ServiceExists then begin
    Sys('net.exe', 'stop {#Service}');      { waits until the gateway has closed the dongle link }
    if PowerShell('if ((Get-Service {#Service}).Status -ne ''Stopped'') { exit 9 }') <> 0 then
      Result := CustomMessage('StopFailed');
  end;
  if (Result = '') and (PowerShell('if (Get-NetTCPConnection -State Listen -LocalPort 48890 -ErrorAction SilentlyContinue) { exit 9 }') = 9) then
    Result := CustomMessage('PortBusy');
end;

procedure Step(const Name: String; Code: Integer);
begin
  if Code <> 0 then
    RaiseException(FmtMessage(CustomMessage('StepFailed'), [Name, IntToStr(Code)]));
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Data: String;
begin
  if CurStep <> ssPostInstall then
    exit;
  Data := ExpandConstant('{commonappdata}\LuxLocal');
  if not ServiceExists then
    Step('service', Call(ExpandConstant('{app}\LuxLocal.exe'), 'install'));
  { an account of its own with no other rights on this computer, no password to keep }
  Step('account', Sys('sc.exe', 'config {#Service} obj= "NT SERVICE\{#Service}"'));
  { passwords and history: only administrators, the system and the service itself }
  ForceDirectories(Data);
  Step('owner', Sys('icacls.exe', '"' + Data + '" /setowner *S-1-5-32-544 /T /C /Q'));
  Step('reset', Sys('icacls.exe', '"' + Data + '" /reset /T /C /Q'));
  Step('access', Sys('icacls.exe', '"' + Data + '" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F "NT SERVICE\{#Service}:(OI)(CI)M" /Q'));
  { https for phones at home (port 48891); the plain port 48890 listens on this computer only }
  Sys('netsh.exe', 'advfirewall firewall delete rule name="LuxLocal"');
  Step('firewall', Sys('netsh.exe', 'advfirewall firewall add rule name="LuxLocal" dir=in action=allow protocol=TCP localport=48891 ' +
    'profile=private,domain remoteip=localsubnet program="' + ExpandConstant('{app}\python\python.exe') + '"'));
  Step('start', Sys('net.exe', 'start {#Service}'));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
    MsgBox(FmtMessage(CustomMessage('DataKept'), [ExpandConstant('{commonappdata}\LuxLocal')]), mbInformation, MB_OK);
end;
