@echo off
rem Setup for Windows 10/11 (64-bit). Double-click it, or run  .\setup_windows.bat
rem Uses the GNU Radio that is already on this computer if it can run the walkie-talkie. Otherwise it
rem installs its own copy and leaves the old one alone. Safe to run again.
rem GNU Radio in an unusual folder:  .\setup_windows.bat "D:\my folder\radioconda"
setlocal
title Walkie-talkie setup
cd /d "%~dp0"
set "SYS=%SystemRoot%\System32"
set "EXE=%TEMP%\radioconda-2025.03.14.exe"
set "URL=https://github.com/radioconda/radioconda-installer/releases/download/2025.03.14/radioconda-2025.03.14-Windows-x86_64.exe"
set "SHA=d64c316df6f5e76d9f46eaf5e1409aa5fc633e125f5a7d49e8931fa6453b2fee"
set "LOG=%TEMP%\walkie_selftest.log"
set "GR="
set "WARN="

echo.
echo [1/4] Looking for GNU Radio on this computer ...
if not "%~1"=="" call :look "%~1"
if exist ".gnuradio-path" for /f "usebackq delims=" %%P in (".gnuradio-path") do call :look "%%P"
for %%N in (radioconda walkie-gnuradio miniforge3 mambaforge miniconda3 anaconda3) do call :places %%N
if exist "%USERPROFILE%\.conda\environments.txt" for /f "usebackq delims=" %%P in ("%USERPROFILE%\.conda\environments.txt") do call :look "%%P"
if defined GR goto selftest

echo   No GNU Radio here can run the walkie-talkie, so a separate copy will be installed.
set "NEW=C:\radioconda"
if exist "%NEW%\" set "NEW=C:\walkie-gnuradio"
if exist "%NEW%\" goto broken
powershell -NoProfile -Command "if ((Get-PSDrive C).Free -lt 8GB) { exit 1 }"
if errorlevel 1 goto nospace
if not exist "%EXE%" goto download
call :checksum
if not errorlevel 1 goto install
:download
echo   Downloading, 628 MB ...
"%SYS%\curl.exe" -L --fail --retry 3 -o "%EXE%" "%URL%"
if errorlevel 1 goto nodownload
call :checksum
if errorlevel 1 goto nodownload
:install
echo   Installing to %NEW%. This takes 5 to 15 minutes and shows no progress. Please wait ...
start "" /wait "%EXE%" /InstallationType=JustMe /RegisterPython=0 /S /D=%NEW%
call :look "%NEW%"
if not defined GR goto broken
del "%EXE%"

:selftest
echo.
echo   Using %GR%
call tools\windows_env.bat "%GR%"
echo.
echo [2/4] Self-test in the simulator, no radio needed ...
if exist "%LOG%" del "%LOG%"
"%GR%\python.exe" walkie_talkie.py --headless --audio-in none --audio-out none --ptt --esn0 12 --duration 6 --log-file "%LOG%"
"%SYS%\findstr.exe" /c:"RX FRAME" "%LOG%" >nul 2>&1
if errorlevel 1 goto testfailed
echo   Self-test passed.
>".gnuradio-path" echo %GR%

echo.
echo [3/4] USRP firmware
set "IMG=%LOCALAPPDATA%\walkie-talkie\uhd_images"
if not exist "%IMG%\" mkdir "%IMG%"
set "DL=%GR%\Library\lib\uhd\utils\uhd_images_downloader.py"
if exist "%DL%" "%GR%\python.exe" "%DL%" -t b2xx -i "%IMG%"
if not exist "%DL%" "%GR%\Scripts\uhd_images_downloader.exe" -t b2xx -i "%IMG%"
if errorlevel 1 set "WARN=1"
if errorlevel 1 echo   WARNING: no firmware, so a USRP will not work yet. Check the internet and run this again.

echo.
echo [4/4] USRP driver, signed by National Instruments
"%SYS%\pnputil.exe" /enum-drivers | "%SYS%\findstr.exe" /i "erllc_uhd_b200.inf" >nul
if not errorlevel 1 goto havedriver
set "DRV=%PUBLIC%\walkie-usrp-driver"
if not exist "%DRV%\" mkdir "%DRV%"
"%SYS%\curl.exe" -L --fail --retry 3 -o "%DRV%\driver.zip" https://files.ettus.com/binaries/misc/erllc_uhd_winusb_driver.zip
if errorlevel 1 goto nodriver
"%SYS%\tar.exe" -xf "%DRV%\driver.zip" -C "%DRV%"
if errorlevel 1 goto nodriver
echo   Windows now asks for permission: click Yes, and Install if it asks about the driver.
powershell -NoProfile -Command "Start-Process cmd.exe -Verb RunAs -Wait -ArgumentList '/c pnputil /add-driver %DRV%\erllc_uhd_b200.inf /install & pnputil /add-driver %DRV%\erllc_uhd_ni29xx.inf /install & pause'"
if errorlevel 1 goto nodriver
goto finished
:havedriver
echo   Already installed.
goto finished
:nodriver
set "WARN=1"
echo   WARNING: the driver was not installed, so a USRP will not work yet.
echo   Run this again and click Yes when Windows asks. The simulator works without it.

:finished
echo.
echo ============================================================
if defined WARN echo  Ready for the simulator. See the WARNING above for the USRP.
if not defined WARN echo  Setup finished. Unplug the USRP and plug it in again.
echo  Start the walkie-talkie with run_windows.bat
echo ============================================================
pause
exit /b 0

rem ---- look in the usual folders for an install called %1
:places
call :look "%USERPROFILE%\%1"
call :look "%LOCALAPPDATA%\%1"
call :look "%LOCALAPPDATA%\Programs\%1"
call :look "%ProgramData%\%1"
call :look "%ProgramFiles%\%1"
call :look "C:\%1"
call :look "D:\%1"
exit /b 0

rem ---- test the install in folder %1 and its conda environments
:look
if defined GR exit /b 0
call :try "%~1"
if exist "%~1\envs\" for /f "delims=" %%D in ('dir /b /ad "%~1\envs"') do call :try "%~1\envs\%%D"
exit /b 0

:try
if defined GR exit /b 0
if not exist "%~1\python.exe" exit /b 0
if not exist "%~1\Lib\site-packages\gnuradio\" exit /b 0
echo   Found one in %~1, testing it ...
setlocal
call tools\windows_env.bat "%~1"
"%~1\python.exe" tools\windows_check.py
if errorlevel 1 goto unusable
endlocal
set "GR=%~1"
exit /b 0
:unusable
endlocal
echo     It cannot run the walkie-talkie. Leaving it as it is.
exit /b 0

:checksum
"%SYS%\certutil.exe" -hashfile "%EXE%" SHA256 | "%SYS%\findstr.exe" /i "%SHA%" >nul
exit /b %errorlevel%

:nospace
echo.
echo PROBLEM: drive C: needs at least 8 GB of free space. Free some and run this again.
goto failed
:nodownload
echo.
echo PROBLEM: the GNU Radio download failed or is damaged. Check the internet connection and run this again.
goto failed
:broken
echo.
echo PROBLEM: the GNU Radio copy in %NEW% does not work.
echo If you do not use that folder for anything else, delete it and run this again.
goto failed
:testfailed
echo.
echo PROBLEM: the self-test did not decode anything.
:failed
echo Copy the text in this window if you need help.
pause
exit /b 1
