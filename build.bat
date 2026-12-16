@echo off
rem Build distributable exe: dist\SonyCamLink\SonyCamLink.exe
rem If Inno Setup 6 is installed, also builds dist\SonyCamLink-Setup-<version>.exe
rem Optional code signing: set SCL_SIGN_PFX=path\to\cert.pfx and SCL_SIGN_PASS=password before running.
rem (Never commit the certificate or the password.)
cd /d "%~dp0"
if not exist build mkdir build
if not exist .venv (
  py -3 -m venv .venv || python -m venv .venv || (echo Please install Python 3.10 or later. & pause & exit /b 1)
)
.venv\Scripts\python -m pip install --upgrade pip >nul
.venv\Scripts\python -m pip install -r requirements.txt pyinstaller || (pause & exit /b 1)
.venv\Scripts\python tools\make_version_info.py build\version_info.txt || (pause & exit /b 1)
.venv\Scripts\pyinstaller --noconfirm --clean --windowed --name SonyCamLink ^
  --version-file build\version_info.txt --icon assets\icon.ico --add-data "assets;assets" --hidden-import sonycamlink.gui run_app.py || (pause & exit /b 1)
.venv\Scripts\python tools\collect_licenses.py dist\SonyCamLink\licenses || (pause & exit /b 1)
for /f %%v in ('.venv\Scripts\python -c "import sonycamlink;print(sonycamlink.__version__)"') do set SCL_VER=%%v

if defined SCL_SIGN_PFX call :sign "dist\SonyCamLink\SonyCamLink.exe" || (pause & exit /b 1)

set ISCC="%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist %ISCC% (
  %ISCC% /DAppVersion=%SCL_VER% installer\SonyCamLink.iss || (pause & exit /b 1)
  if defined SCL_SIGN_PFX call :sign "dist\SonyCamLink-Setup-%SCL_VER%.exe" || (pause & exit /b 1)
  echo Installer: dist\SonyCamLink-Setup-%SCL_VER%.exe
) else (
  echo Inno Setup 6 not found - skipped the installer. https://jrsoftware.org/isinfo.php
)
echo.
echo Build finished: dist\SonyCamLink\SonyCamLink.exe
echo Copy the whole dist\SonyCamLink folder anywhere you like, or use the installer.
pause
exit /b 0

:sign
signtool sign /f "%SCL_SIGN_PFX%" /p "%SCL_SIGN_PASS%" /fd sha256 /tr http://timestamp.digicert.com /td sha256 %1
exit /b %errorlevel%
