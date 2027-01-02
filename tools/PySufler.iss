#ifndef BuildDir
  #error Specify /DBuildDir=path to the verified PySufler onedir
#endif
#ifndef ReleaseDir
  #error Specify /DReleaseDir=destination
#endif
#ifndef ReleaseVersion
  #define ReleaseVersion "2.5.0-rc.1"
#endif
#ifdef Stable31
  #define ProductName "PySufler " + ReleaseVersion
  #define ProductFolder "PySufler " + ReleaseVersion
  #define ProductId "74E8C084-6297-401D-9AE6-64AC61E0DF98"
  #define ProductNumeric ReleaseVersion + ".100"
  #define DataName "PySufler-3.1-Stable\PySufler"
#elif defined(Preview31)
  #ifdef RC31
    #define ProductName "PySufler 3.1 RC1"
    #define ProductFolder "PySufler 3.1 RC1"
    #define ProductId "19D8365C-3758-44D9-9A5E-0A14C8ECDE26"
    #define ProductNumeric "3.1.0.50"
  #else
  #define ProductName "PySufler 3.1 Preview 3"
  #define ProductFolder "PySufler 3.1 Preview 3"
  #define ProductId "2E52E7D6-E5C1-457B-AAB3-9DCD76CB0971"
  #define ProductNumeric "3.1.0.3"
  #endif
  #define DataName "PySufler-3.1-Preview\PySufler"
#elif defined(Final30)
  #define ProductName "PySufler " + ReleaseVersion
  #define ProductFolder "PySufler 3.0.0"
  #define ProductId "90FBFE22-8F38-4908-9C9C-CA3E9F7DF573"
  #define ProductNumeric ReleaseVersion + ".100"
  #define DataName "PySufler-3.0-Stable\PySufler"
#elif defined(Preview30)
  #define ProductName "PySufler 3.0 RC1"
  #define ProductFolder "PySufler 3.0 RC1"
  #define ProductId "556A18CA-707D-4D9C-8BAE-256290893E82"
  #define ProductNumeric "3.0.0.50"
  #define DataName "PySufler-3.0-Preview\PySufler"
#elif defined(Final29)
  #define ProductName "PySufler 2.9.0"
  #define ProductFolder "PySufler 2.9.0"
  #define ProductId "18D57FD4-F1BD-4D09-B8C0-2B3FD18D4CA1"
  #define ProductNumeric "2.9.0.100"
  #define DataName "PySufler-2.9-Stable\PySufler"
#elif defined(Preview29)
  #define ProductName "PySufler 2.9 RC1"
  #define ProductFolder "PySufler 2.9 RC1"
  #define ProductId "48F038D0-CC9E-4F39-A106-C94D200C10EB"
  #define ProductNumeric "2.9.0.50"
  #define DataName "PySufler-2.9-Preview\PySufler"
#elif defined(Final28)
  #define ProductName "PySufler 2.8.0"
  #define ProductFolder "PySufler 2.8.0"
  #define ProductId "4C260A8F-1F98-412C-BD4F-971B93148088"
  #define ProductNumeric "2.8.0.100"
  #define DataName "PySufler-2.8-Stable\PySufler"
#elif defined(Preview28)
  #ifdef RC28
  #define ProductName "PySufler 2.8 RC1"
  #define ProductFolder "PySufler 2.8 RC1"
  #define ProductId "6490EF89-7E3D-4F4F-89F8-F236E3AA2891"
  #define ProductNumeric "2.8.0.10"
  #elif defined(Preview28P4)
  #define ProductName "PySufler 2.8 Preview 4"
  #define ProductFolder "PySufler 2.8 Preview 4"
  #define ProductId "DA1BF565-BBD4-4BDA-BFD3-E6C4CD28D592"
  #define ProductNumeric "2.8.0.4"
  #elif defined(Preview28P3)
  #define ProductName "PySufler 2.8 Preview 3"
  #define ProductFolder "PySufler 2.8 Preview 3"
  #define ProductId "567FBBAD-FA11-476D-9873-2498943E3F23"
  #define ProductNumeric "2.8.0.3"
  #elif defined(Preview28P2)
  #define ProductName "PySufler 2.8 Preview 2"
  #define ProductFolder "PySufler 2.8 Preview 2"
  #define ProductId "1487C51F-CFCB-43F8-9CBC-B5C09A3B4D93"
  #define ProductNumeric "2.8.0.2"
  #else
  #define ProductName "PySufler 2.8 Preview 1"
  #define ProductFolder "PySufler 2.8 Preview 1"
  #define ProductId "49B4A16C-70C5-4037-B541-69A3F1125D81"
  #define ProductNumeric "2.8.0.1"
  #endif
  #define DataName "PySufler-2.8-Preview\PySufler"
#elif defined(Final27)
  #define ProductName "PySufler 2.7.0"
  #define ProductFolder "PySufler 2.7.0"
  #define ProductId "833DA123-CCB8-49EB-B84D-EB627D8A87B4"
  #define ProductNumeric "2.7.0.100"
  #define DataName "PySufler-2.7-Stable\PySufler"
#elif defined(Preview27)
  #ifdef RC27
    #define ProductName "PySufler 2.7 RC1"
    #define ProductFolder "PySufler 2.7 RC1"
    #define ProductNumeric "2.7.0.10"
    #define ProductId "C787F548-8120-47B6-B16C-31B09B37BF7E"
  #else
    #define ProductName "PySufler 2.7 Preview 3"
    #define ProductFolder "PySufler 2.7 Preview 3"
    #define ProductNumeric "2.7.0.3"
    #define ProductId "3890AE96-D43D-4D04-8BE6-0283EC9318B4"
  #endif
  #define DataName "PySufler-2.7-Desktop\PySufler"
#elif defined(Final26)
  #define ProductName "PySufler " + ReleaseVersion
  #define ProductId "833DA123-CCB8-49EB-B84D-EB627D8A87B4"
  #define ProductFolder "PySufler 2.6.0"
  #define DataName "PySufler-2.6-RC1\PySufler"
  #define ProductNumeric "2.6.1.100"
#elif defined(RC26)
  #define ProductName "PySufler 2.6 RC1"
  #define ProductId "66B0FB47-D37E-4815-A281-C5097B2C7D08"
  #define ProductFolder "PySufler 2.6 RC1"
  #define DataName "PySufler-2.6-RC1\PySufler"
  #define ProductNumeric "2.6.0.10"
#elif defined(Preview26)
#if defined(Preview26P3)
  #define ProductName "PySufler 2.6 Preview 3"
  #define ProductId "314880BF-5520-4819-9465-737EA078317A"
  #define ProductFolder "PySufler 2.6 Preview 3"
  #define ProductNumeric "2.6.0.3"
#elif defined(Preview26P2)
  #define ProductName "PySufler 2.6 Preview 2"
  #define ProductId "4FCDC04A-9C3A-4417-ADF1-7DB4E3D53B32"
  #define ProductFolder "PySufler 2.6 Preview 2"
  #define ProductNumeric "2.6.0.2"
#else
  #define ProductName "PySufler 2.6 Preview 1"
  #define ProductId "D9D87DBC-D7E5-4A98-BA31-407B93B8162C"
  #define ProductFolder "PySufler 2.6 Preview 1"
  #define ProductNumeric "2.6.0.1"
#endif
  #define DataName "PySufler-2.6\PySufler"
#elif defined(InstallQA)
  #define ProductName "PySufler 2.5 RC1 QA"
  #define ProductId "EF1B87EC-12E9-4BE7-AF31-BFC22A136A95"
  #define ProductFolder "PySufler 2.5 RC1 QA"
  #define DataName "PySuflerInstallQA"
  #define ProductNumeric "2.5.0.10"
#else
  #define ProductName "PySufler 2.5 RC1"
  #define ProductId "DB4F4010-6734-4B3A-B7C2-863E69F657DC"
  #define ProductFolder "PySufler 2.5 RC1"
  #define DataName "PySufler-2.5-RC1\PySufler"
  #define ProductNumeric "2.5.0.10"
#endif

[Setup]
AppId=PySufler.{#ProductId}
AppName={#ProductName}
AppVersion={#ReleaseVersion}
AppPublisher=PySufler
AppPublisherURL=https://github.com/s-rodger/PySufler
DefaultDirName={localappdata}\Programs\{#ProductFolder}
DefaultGroupName={#ProductName}
UninstallDisplayIcon={app}\PySufler.exe
UninstallDisplayName={#ProductName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
MinVersion=10.0.17763
UsePreviousAppDir=yes
AllowNoIcons=yes
WizardStyle=modern
CloseApplications=no
RestartApplications=no
CloseApplicationsFilter=PySufler.exe,QtWebEngineProcess.exe
Compression=lzma2/fast
SolidCompression=yes
OutputDir={#ReleaseDir}
OutputBaseFilename=PySufler-{#ReleaseVersion}-Setup
SetupIconFile=..\meeting_helper.ico
VersionInfoVersion={#ProductNumeric}
VersionInfoProductName={#ProductName}
VersionInfoProductVersion={#ProductNumeric}

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#BuildDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#ProductName}"; Filename: "{app}\PySufler.exe"; WorkingDir: "{app}"
Name: "{userdesktop}\{#ProductName}"; Filename: "{app}\PySufler.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
#if defined(Stable31) || defined(Preview31)
Filename: "{app}\PySufler.exe"; Parameters: "--migrate-3.0.1"; Description: "{cm:LaunchProgram,{#ProductName}}"; Flags: nowait postinstall skipifsilent
#elif defined(Final30) || defined(Preview30)
Filename: "{app}\PySufler.exe"; Parameters: "--migrate-2.9.0"; Description: "{cm:LaunchProgram,{#ProductName}}"; Flags: nowait postinstall skipifsilent
#elif defined(Final29) || defined(Preview29)
Filename: "{app}\PySufler.exe"; Parameters: "--migrate-2.8.0"; Description: "{cm:LaunchProgram,{#ProductName}}"; Flags: nowait postinstall skipifsilent
#elif defined(Final27)
Filename: "{app}\PySufler.exe"; Parameters: "--migrate-2.6.1"; Description: "{cm:LaunchProgram,{#ProductName}}"; Flags: nowait postinstall skipifsilent
#elif defined(RC28) || defined(Final28)
Filename: "{app}\PySufler.exe"; Parameters: "--migrate-2.7.0"; Description: "{cm:LaunchProgram,{#ProductName}}"; Flags: nowait postinstall skipifsilent
#else
Filename: "{app}\PySufler.exe"; Description: "{cm:LaunchProgram,{#ProductName}}"; Flags: nowait postinstall skipifsilent
#endif

[Code]
const
  ReparsePoint = $400;
  DirectoryAttribute = $10;
  InvalidAttributes = $FFFFFFFF;

function GetFileAttributes(FileName: String): LongWord;
  external 'GetFileAttributesW@kernel32.dll stdcall';

function RemoveOwnData(const Path: String): Boolean;
var
  Entry: TFindRec;
  Attributes: LongWord;
  Child: String;
  Removed: Boolean;
begin
  Attributes := GetFileAttributes(Path);
  if Attributes = InvalidAttributes then begin
    Result := not DirExists(Path) and not FileExists(Path);
    Exit;
  end;
  if (Attributes and ReparsePoint) <> 0 then begin
    Result := False;
    Exit;
  end;
  if (Attributes and DirectoryAttribute) = 0 then begin
    Result := DeleteFile(Path);
    Exit;
  end;
  Result := True;
  if FindFirst(AddBackslash(Path) + '*', Entry) then begin
    try
      repeat
        if (Entry.Name <> '.') and (Entry.Name <> '..') then begin
          Child := AddBackslash(Path) + Entry.Name;
          Removed := RemoveOwnData(Child);
          Result := Result and Removed;
        end;
      until not FindNext(Entry);
    finally
      FindClose(Entry);
    end;
  end;
  if Result then Result := RemoveDir(Path);
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  DataPath, Prompt, Failed: String;
begin
  #if defined(Stable31) || defined(Preview31) || defined(Final30) || defined(Preview30) || defined(Final29) || defined(Preview29) || defined(Final28) || defined(Preview28) || defined(Final27) || defined(Preview27) || defined(Preview26) || defined(RC26) || defined(Final26)
  { Keep the update store and user state available for rollback. }
  Exit;
  #endif
  if (Step <> usPostUninstall) or UninstallSilent then Exit;
  DataPath := ExpandConstant('{userappdata}\{#DataName}');
  if not DirExists(DataPath) then Exit;
  if ActiveLanguage = 'russian' then begin
    Prompt := 'Удалить локальные настройки, ключи и данные PySufler в этой папке?' + #13#10 + DataPath + #13#10 +
      'Это действие необратимо. Записи в выбранных вами внешних папках сохранятся.';
    Failed := 'Не все локальные данные удалены. Проверьте указанную папку.';
  end else begin
    Prompt := 'Delete local PySufler settings, credentials and data in this folder?' + #13#10 + DataPath + #13#10 +
      'This cannot be undone. Recordings in external folders are kept.';
    Failed := 'Some local data could not be removed. Check the indicated folder.';
  end;
  if MsgBox(Prompt, mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
    if not RemoveOwnData(DataPath) then MsgBox(Failed, mbInformation, MB_OK);
end;
