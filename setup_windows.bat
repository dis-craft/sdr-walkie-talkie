@echo off
rem One-time setup for Windows 10/11 (64-bit). Double-click it, or run  .\setup_windows.bat
rem Safe to run again: it skips what is already done.
setlocal
title Walkie-talkie setup
cd /d "%~dp0"
set "RC=C:\radioconda"
set "SYS=%SystemRoot%\System32"
set "EXE=%TEMP%\radioconda-2025.03.14.exe"
set "URL=https://github.com/radioconda/radioconda-installer/releases/download/2025.03.14/radioconda-2025.03.14-Windows-x86_64.exe"
set "SHA=d64c316df6f5e76d9f46eaf5e1409aa5fc633e125f5a7d49e8931fa6453b2fee"
set "DRV=%RC%\usrp-driver"
set "LOG=%TEMP%\walkie_selftest.log"

echo.
echo [1/4] GNU Radio
if exist "%RC%\python.exe" goto check
if exist "%RC%\" goto broken
if not exist "%EXE%" goto download
"%SYS%\certutil.exe" -hashfile "%EXE%" SHA256 | "%SYS%\findstr.exe" /i "%SHA%" >nul
if not errorlevel 1 goto install

:download
echo Downloading GNU Radio, 628 MB ...
"%SYS%\curl.exe" -L --fail --retry 3 -o "%EXE%" "%URL%"
if errorlevel 1 goto nodownload
"%SYS%\certutil.exe" -hashfile "%EXE%" SHA256 | "%SYS%\findstr.exe" /i "%SHA%" >nul
if errorlevel 1 goto nodownload

:install
echo Installing to %RC%. This takes 5 to 15 minutes and shows no progress. Please wait ...
start "" /wait "%EXE%" /InstallationType=JustMe /RegisterPython=0 /S /D=%RC%
if not exist "%RC%\python.exe" goto broken

:check
call "%RC%\Scripts\activate.bat"
"%RC%\python.exe" -c "import pmt, PyQt5.QtWidgets; from gnuradio import gr, audio, qtgui, uhd, iio; print('GNU Radio', gr.version(), 'is ready')"
if errorlevel 1 goto broken
if exist "%EXE%" del "%EXE%"

echo.
echo [2/4] Self-test in the simulator, no radio needed ...
if exist "%LOG%" del "%LOG%"
"%RC%\python.exe" walkie_talkie.py --headless --audio-in none --audio-out none --ptt --esn0 12 --duration 6 --log-file "%LOG%"
"%SYS%\findstr.exe" /c:"RX FRAME" "%LOG%" >nul 2>&1
if errorlevel 1 goto testfailed
echo Self-test passed.

echo.
echo [3/4] USRP firmware
"%RC%\Scripts\uhd_images_downloader.exe" -t b2xx
if errorlevel 1 goto nofirmware

echo.
echo [4/4] USRP driver, signed by National Instruments
if not exist "%DRV%" mkdir "%DRV%"
"%SYS%\curl.exe" -L --fail --retry 3 -o "%DRV%\driver.zip" https://files.ettus.com/binaries/misc/erllc_uhd_winusb_driver.zip
if errorlevel 1 goto nodriver
"%SYS%\tar.exe" -xf "%DRV%\driver.zip" -C "%DRV%"
if errorlevel 1 goto nodriver
echo Windows now asks for permission: click Yes, and Install if it asks about the driver.
powershell -NoProfile -Command "Start-Process cmd.exe -Verb RunAs -Wait -ArgumentList '/c pnputil /add-driver %DRV%\erllc_uhd_b200.inf /install & pnputil /add-driver %DRV%\erllc_uhd_ni29xx.inf /install & pause'"
if errorlevel 1 goto nodriver

echo.
echo ============================================================
echo  Setup finished. Unplug the USRP and plug it in again,
echo  then double-click run_windows.bat
echo ============================================================
pause
exit /b 0

:nodownload
echo.
echo PROBLEM: the GNU Radio download failed or is damaged. Check the internet connection and run this again.
goto failed
:broken
echo.
echo PROBLEM: GNU Radio in %RC% is missing or incomplete. Delete the folder %RC% and run this again.
goto failed
:testfailed
echo.
echo PROBLEM: the simulator did not decode anything.
goto failed
:nofirmware
echo.
echo PROBLEM: the USRP firmware could not be downloaded. Check the internet connection and run this again.
goto failed
:nodriver
echo.
echo PROBLEM: the USRP driver was not installed. Run this again and click Yes when Windows asks.
:failed
echo Copy the text in this window if you need help.
pause
exit /b 1
