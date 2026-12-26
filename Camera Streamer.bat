@echo off
cd /d "%~dp0"
if not exist Releases mkdir Releases
set "REPO=https://github.com/the-raybanator/cameraStreamer/releases"

rem Find the newest release and compare it with the one already downloaded
set "LATEST="
for /f "delims=" %%i in ('curl.exe -s -f -L -I -o NUL -w "%%{url_effective}" "%REPO%/latest"') do set "LATEST=%%i"
set "CURRENT="
if exist "Releases\version.txt" set /p CURRENT=<"Releases\version.txt"
if "%LATEST%"=="%CURRENT%" if exist "Releases\D3500.Rec.exe" goto launch

echo Downloading the latest version...
curl.exe -f -L -o "Releases\new.tmp" "%REPO%/latest/download/D3500.Rec.exe"
if errorlevel 1 goto launch
move /Y "Releases\new.tmp" "Releases\D3500.Rec.exe"
if errorlevel 1 goto launch
>"Releases\version.txt" echo %LATEST%

:launch
if not exist "Releases\D3500.Rec.exe" goto missing
start "" "Releases\D3500.Rec.exe"
exit /b

:missing
echo Could not download the app. Check your internet and the Releases page.
pause
