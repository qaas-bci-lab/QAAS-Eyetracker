; BuildSourceDir is a PyInstaller onedir bundle, not a single-file application.
#ifndef BuildAppId
  #define BuildAppId "{{971AAC36-AD4D-4752-B386-746221CD9711}"
#endif
#ifndef BuildVersion
  #define BuildVersion "1.0.0"
#endif
#ifndef BuildOutputName
  #define BuildOutputName "QAAS-Eyetracker_安装包"
#endif
#ifndef BuildAppName
  #define BuildAppName "QAAS-Eyetracker"
#endif
#ifndef BuildExeName
  #define BuildExeName "QAAS-Eyetracker"
#endif
#ifndef BuildDirectory
  #define BuildDirectory "QAAS-Eyetracker"
#endif
#ifndef BuildDataName
  #define BuildDataName "眼动追踪数据"
#endif
#ifndef BuildLegacyExeName
  #define BuildLegacyExeName "ADHD EyeTracker"
#endif
#ifndef BuildLegacyDirectory
  #define BuildLegacyDirectory "ADHDEyeTracker"
#endif
#ifndef BuildLegacyAppName
  #define BuildLegacyAppName "ADHD 眼动实验"
#endif
#ifndef BuildPreviousExeName
  #define BuildPreviousExeName ""
#endif
#ifndef BuildPreviousAppName
  #define BuildPreviousAppName ""
#endif

[Setup]
AppId={#BuildAppId}
AppName={#BuildAppName}
AppVersion={#BuildVersion}
AppPublisher=QAAS-Eyetracker
DefaultDirName={code:DefaultProgramDir}
DefaultGroupName={#BuildAppName}
DisableProgramGroupPage=yes
DisableDirPage=no
UsePreviousAppDir=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#BuildOutputDir}
OutputBaseFilename={#BuildOutputName}
SetupIconFile={#BuildIcon}
UninstallDisplayIcon={app}\{#BuildExeName}.exe
#if FileExists(BuildSourceDir + "\_internal\torch\lib\torch_cuda.dll")
Compression=zip/1
SolidCompression=no
#else
Compression=lzma2/fast
SolidCompression=yes
LZMADictionarySize=32768
#endif
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
SetupLogging=yes

[Languages]
Name: "chinesesimp"; MessagesFile: "{#BuildLanguageFile}"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："

[Files]
Source: "{#BuildSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Remove only retired application files when upgrading.
Type: filesandordirs; Name: "{app}\_internal\models\tg_full"
Type: filesandordirs; Name: "{app}\_internal\models\official"
Type: filesandordirs; Name: "{app}\_internal\models\gc_full"
Type: filesandordirs; Name: "{app}\_internal\models\mixed"
Type: filesandordirs; Name: "{app}\_internal\models\affnet_natural"
Type: files; Name: "{app}\{#BuildLegacyExeName}.exe"
#if BuildPreviousExeName != ""
Type: files; Name: "{app}\{#BuildPreviousExeName}.exe"
#endif

#ifndef ValidationBuild
Type: files; Name: "{autoprograms}\{#BuildLegacyAppName}.lnk"
Type: files; Name: "{autodesktop}\{#BuildLegacyAppName}.lnk"
#if BuildPreviousAppName != ""
Type: files; Name: "{autoprograms}\{#BuildPreviousAppName}.lnk"
Type: files; Name: "{autodesktop}\{#BuildPreviousAppName}.lnk"
#endif

[Icons]
Name: "{autoprograms}\{#BuildAppName}"; Filename: "{app}\{#BuildExeName}.exe"; WorkingDir: "{app}"; IconFilename: "{app}\_internal\assets\app.ico"
Name: "{autodesktop}\{#BuildAppName}"; Filename: "{app}\{#BuildExeName}.exe"; WorkingDir: "{app}"; IconFilename: "{app}\_internal\assets\app.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#BuildExeName}.exe"; Description: "启动 {#BuildAppName}"; Flags: nowait postinstall skipifsilent
#endif

[UninstallDelete]
; Only the installer's own pointer file. Never delete a data directory.
Type: files; Name: "{app}\data_directory.txt"

[Code]
var
  DataDirPage: TInputDirWizardPage;

function DefaultProgramDir(Param: String): String;
begin
  if DirExists('G:\') then Result := 'G:\{#BuildDirectory}'
  else Result := ExpandConstant('{localappdata}\Programs\{#BuildDirectory}');
end;

function DefaultDataDir: String;
begin
  Result := ExpandConstant('{param:DATADIR|}');
  if Result <> '' then exit;
  Result := GetPreviousData('DataDir', '');
  if Result <> '' then exit;
  if FileExists(ExpandConstant('{localappdata}\{#BuildDirectory}\data\settings.json')) then
    Result := ExpandConstant('{localappdata}\{#BuildDirectory}\data')
  else if DirExists(ExpandConstant('{localappdata}\{#BuildLegacyDirectory}\data')) then
    Result := ExpandConstant('{localappdata}\{#BuildLegacyDirectory}\data')
  else if DirExists('G:\') then Result := 'G:\{#BuildDataName}'
  else Result := ExpandConstant('{userdocs}\{#BuildDataName}');
end;

procedure InitializeWizard;
begin
  DataDirPage := CreateInputDirPage(wpSelectDir, '数据目录',
    '选择记录与处理结果的保存位置',
    '程序升级和卸载会保留这个目录。', False, '{#BuildDataName}');
  DataDirPage.Add('数据目录：');
  DataDirPage.Values[0] := DefaultDataDir;
end;

function HasOtherEdition(InstallPath, ExeName: String): Boolean;
begin
  Result := (CompareText(ExeName, '{#BuildExeName}') <> 0) and
    (CompareText(ExeName, '{#BuildLegacyExeName}') <> 0) and
    (CompareText(ExeName, '{#BuildPreviousExeName}') <> 0) and
    FileExists(InstallPath + ExeName + '.exe');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  InstallPath: String;
begin
  Result := '';
  InstallPath := AddBackslash(WizardDirValue);
  if HasOtherEdition(InstallPath, 'QAAS-Eyetracker') or
     HasOtherEdition(InstallPath, 'QAAS-Eyetracker Model') or
     HasOtherEdition(InstallPath, 'QAAS-Eyetracker Raw') or
     HasOtherEdition(InstallPath, 'QAAS-Eyetracker Capture') or
     HasOtherEdition(InstallPath, 'QAAS-Eyetracker Processor') or
     HasOtherEdition(InstallPath, 'ADHD EyeTracker') or
     HasOtherEdition(InstallPath, 'ADHD EyeTracker CPU') or
     HasOtherEdition(InstallPath, 'ADHD EyeCapture Raw') or
     HasOtherEdition(InstallPath, 'ADHD EyeProcessor') then
    Result := '此目录已安装另一版本，请选择独立的程序安装目录。';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  DataPath, AppPath: String;
begin
  Result := True;
  if CurPageID = DataDirPage.ID then begin
    DataPath := AddBackslash(Uppercase(ExpandFileName(DataDirPage.Values[0])));
    AppPath := AddBackslash(Uppercase(ExpandFileName(WizardDirValue)));
    if (Trim(DataDirPage.Values[0]) = '') or (Pos(AppPath, DataPath) = 1) then begin
      SuppressibleMsgBox('请选择程序安装目录之外的独立数据目录。', mbError, MB_OK, IDOK);
      Result := False;
    end;
  end;
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
begin
  SetPreviousData(PreviousDataKey, 'DataDir', DataDirPage.Values[0]);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  DataPath: String;
begin
  if CurStep = ssPostInstall then begin
    DataPath := ExpandFileName(DataDirPage.Values[0]);
    if not ForceDirectories(DataPath) then
      RaiseException('无法创建实验数据目录：' + DataPath);
    if not SaveStringToFile(ExpandConstant('{app}\data_directory.txt'), UTF8Encode(DataPath), False) then
      RaiseException('无法保存实验数据目录设置。');
  end;
end;
