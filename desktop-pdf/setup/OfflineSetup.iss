#ifndef PayloadDirectory
  #error PayloadDirectory is required.
#endif
#ifndef OutputDirectory
  #error OutputDirectory is required.
#endif
#ifndef PackageVersion
  #error PackageVersion is required.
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
SetupMutex=FourDJapan.GenericPrintToPDF.OfflineSetup
WizardStyle=modern

[Messages]
WelcomeLabel1=Install Generic Print to PDF
WelcomeLabel2=Adds Save As and Silent PDF printers for your Windows account. Everything required is included; no download or administrator access is requested. Existing printer data is preserved. Close active print jobs before continuing.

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
begin
  if Attempted then begin
    Result := BackendMessage;
    Exit;
  end;
  Attempted := True;
  BackendExitCode := 1;
  ExtractTemporaryFiles('*');
  { Native PowerShell avoids 32-bit module/path redirection on x64 and ARM64. }
  Started := Exec(ExpandConstant('{sysnative}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
    ExpandConstant('{tmp}\Install-Offline.ps1') + '" -ResultDirectory "' +
    ExpandConstant('{tmp}') + '"', '', SW_HIDE, ewWaitUntilTerminated, BackendExitCode);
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
