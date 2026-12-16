; SonyCamLink インストーラー（Inno Setup 6）
; ビルド: build.bat が dist\SonyCamLink を作成した後に
;   "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\SonyCamLink.iss
; ユーザー単位のインストール（管理者権限不要・%LOCALAPPDATA%\Programs）

#define AppName "SonyCamLink"
#ifndef AppVersion
  #define AppVersion "1.1.0"
#endif

[Setup]
AppId={{7C3B6F0E-6A0B-4C55-9E1B-5C9D8F1A2B30}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename={#AppName}-Setup-{#AppVersion}
SetupIconFile=..\assets\icon.ico
; インストーラーの完了画面（左）と右上の画像（表示倍率に合わせて選ばれる。tools/make_icon.py で作成）
WizardImageFile=wizard_large_164.bmp,wizard_large_205.bmp,wizard_large_246.bmp,wizard_large_328.bmp,wizard_large_410.bmp
WizardSmallImageFile=wizard_small_55.bmp,wizard_small_69.bmp,wizard_small_83.bmp,wizard_small_110.bmp,wizard_small_138.bmp
UninstallDisplayIcon={app}\{#AppName}.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
; Windows 10 1903 以降（Qt が Windows 標準の ICU を使うため）
MinVersion=10.0.18362
ArchitecturesInstallIn64BitMode=x64compatible
; 起動中なら閉じるよう案内する（アプリが保持するミューテックス）
AppMutex=SonyCamLinkAppMutex
CloseApplications=yes

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"

[Tasks]
Name: "desktopicon"; Description: "デスクトップにアイコンを作成する"; Flags: unchecked
Name: "autostart"; Description: "Windows のサインイン時に起動してタスクトレイに常駐する"; Flags: unchecked

[Files]
Source: "..\dist\{#AppName}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppName}.exe"
Name: "{group}\{#AppName} のアンインストール"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#AppName}.exe"; Tasks: desktopicon

[Registry]
; アプリ内の「自動起動」と同じ値（アプリ側からも変更・削除できる）
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#AppName}"; \
  ValueData: """{app}\{#AppName}.exe"" --minimized"; Tasks: autostart

[Run]
Filename: "{app}\{#AppName}.exe"; Description: "{#AppName} を起動する"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; 自動起動の登録とファイアウォール規則を削除（規則がある場合のみ管理者確認が表示されます）
Filename: "{app}\{#AppName}.exe"; Parameters: "--cleanup"; Flags: waituntilterminated; RunOnceId: "SCLCleanup"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{userappdata}\{#AppName}');
    if DirExists(DataDir) then
      { サイレント アンインストール（/SUPPRESSMSGBOXES）では尋ねずに「いいえ」＝設定を残す }
      if SuppressibleMsgBox('設定・取り込み履歴・FTPS 用の証明書（' + DataDir + '）も削除しますか？' + #13#10 +
                '整理した写真・動画は削除されません。', mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
        DelTree(DataDir, True, True, True);
  end;
end;
