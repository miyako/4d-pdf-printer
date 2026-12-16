#ifndef PayloadDirectory
  #error PayloadDirectory is required.
#endif
#ifndef OutputDirectory
  #error OutputDirectory is required.
#endif
#ifndef PackageVersion
  #error PackageVersion is required.
#endif
#ifndef SetupMutexName
  #define SetupMutexName "FourDJapan.GenericPrintToPDF.OfflineSetup"
#endif

[Setup]
AppId=FourDJapan.GenericPrintToPDF.OfflineSetup
AppName=Generic Print to PDF
AppVersion={#PackageVersion}
AppPublisher=4D Japan
OutputDir={#OutputDirectory}
OutputBaseFilename=GenericPrintToPDF-setup
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible arm64
MinVersion=10.0.26100
CreateAppDir=no
Uninstallable=no
DisableProgramGroupPage=yes
DisableWelcomePage=no
Compression=lzma2
SolidCompression=yes
CloseApplications=no
RestartApplications=no
SetupMutex={#SetupMutexName}
WizardStyle=modern

[Messages]
WelcomeLabel1=Install Generic Print to PDF
WelcomeLabel2=Adds Save As and Silent PDF printers for your Windows account. Everything required is included; no download or administrator access is requested. Back up app data and close active print jobs before continuing.

[Files]
Source: "{#PayloadDirectory}\*"; Flags: dontcopy

[Code]
var
  Attempted: Boolean;
  BackendExitCode: Integer;
  BackendMessage: String;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Lines: TArrayOfString;
  Index: Integer;
  Started: Boolean;
  RepairApproved: Boolean;
  RepairArgument: String;
begin
  if Attempted then begin
    Result := BackendMessage;
    Exit;
  end;
  Attempted := True;
  BackendExitCode := 1;
  ExtractTemporaryFiles('*');
  RepairApproved := False;
  repeat
  BackendMessage := '';
  RepairArgument := '';
  if RepairApproved then RepairArgument := ' -RepairMissingQueues';
  { Native PowerShell avoids 32-bit module/path redirection on x64 and ARM64. }
  Started := Exec(ExpandConstant('{sysnative}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
    ExpandConstant('{tmp}\Install-Offline.ps1') + '" -ResultDirectory "' +
    ExpandConstant('{tmp}') + '"' + RepairArgument, '', SW_HIDE, ewWaitUntilTerminated, BackendExitCode);
  if LoadStringsFromFile(ExpandConstant('{tmp}\result.txt'), Lines) then begin
    for Index := 0 to GetArrayLength(Lines) - 1 do begin
      if Index > 0 then BackendMessage := BackendMessage + #13#10;
      BackendMessage := BackendMessage + Lines[Index];
    end;
    if BackendMessage = '' then begin
      BackendExitCode := 1;
      BackendMessage := 'Setup returned an empty installation report.';
    end;
  end
  else begin
    BackendExitCode := 1;
    BackendMessage := 'Setup did not return an installation report. No successful installation is claimed.';
  end;
  if not Started then
    BackendMessage := 'Could not start Windows PowerShell. ' + BackendMessage;
  if Started and (BackendExitCode = 3) and (not RepairApproved) and (not WizardSilent) then begin
    if MsgBox('The installed package is verified, but one or both printer queues are missing.' + #13#10#13#10 +
      'Back up app data first. Repair re-registers the package for this Windows account. ' +
      'It may recreate printer queues and change their settings. ' +
      'Setup refuses to repair queues with jobs or queues that are not ready.' + #13#10#13#10 +
      'Do you want to repair the missing printers?', mbConfirmation, MB_YESNO) = IDYES then begin
      if DeleteFile(ExpandConstant('{tmp}\result.txt')) then begin
        RepairApproved := True;
        continue;
      end;
      BackendMessage := 'Cannot clear the previous installation report. No repair was attempted.';
    end;
  end;
  break;
  until False;
  Log(BackendMessage);
  if (not Started) or (BackendExitCode <> 0) then
    Result := BackendMessage
  else
    Result := '';
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpFinished then
    WizardForm.FinishedLabel.Caption := BackendMessage;
end;

function GetCustomSetupExitCode(): Integer;
begin
  Result := BackendExitCode;
end;
