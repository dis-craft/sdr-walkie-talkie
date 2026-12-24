@echo off
rem Starts the walkie-talkie on Windows, after setting it up the first time.
rem Double-click it for a menu, or pass options:
rem   .\run_windows.bat --radio uhd --radio-args "type=b200" --freq 2482.5e6
setlocal
title Walkie-talkie
cd /d "%~dp0"
set "GR="
if exist ".gnuradio-path" set /p GR=<".gnuradio-path"
if defined GR if exist "%GR%\python.exe" goto ready
echo First start on this computer: running the setup.
call setup_windows.bat
set "GR="
if exist ".gnuradio-path" set /p GR=<".gnuradio-path"
if not defined GR exit /b 1
:ready
call tools\windows_env.bat "%GR%"
if not "%~1"=="" goto direct

:menu
echo.
echo   1  Simulator, no radio needed
echo   2  USRP: talk to another radio       (antenna on RF A TX/RX)
echo   3  USRP alone: hear yourself         (antennas on RF A TX/RX and RX2)
echo   4  Pluto: talk to another radio      (needs the driver, see README)
echo   5  Pluto alone: hear yourself        (needs the driver, see README)
echo   6  Check that the USRP is found
echo   7  Run the setup again
echo   0  Quit
echo.
echo Use headphones. Hold SPACE to talk. Options 2 to 5 use 2482.5 MHz at low power.
set "PICK="
set /p "PICK=Number, then Enter: "
if "%PICK%"=="1" goto sim
if "%PICK%"=="2" goto usrp
if "%PICK%"=="3" goto usrpself
if "%PICK%"=="4" goto pluto
if "%PICK%"=="5" goto plutoself
if "%PICK%"=="6" goto find
if "%PICK%"=="7" goto setup
if "%PICK%"=="0" exit /b 0
goto menu

:sim
"%GR%\python.exe" walkie_talkie.py
goto done
:usrp
"%GR%\python.exe" walkie_talkie.py --radio uhd --radio-args "type=b200" --freq 2482.5e6 --tx-gain 40 --rx-gain 40
goto done
:usrpself
"%GR%\python.exe" walkie_talkie.py --radio uhd --radio-args "type=b200" --freq 2482.5e6 --rx-antenna RX2 --duplex --tx-gain 40 --rx-gain 30
goto done
:pluto
"%GR%\python.exe" walkie_talkie.py --radio pluto --radio-args "ip:192.168.2.1" --freq 2482.5e6 --tx-gain 40 --rx-gain 40
goto done
:plutoself
"%GR%\python.exe" walkie_talkie.py --radio pluto --radio-args "ip:192.168.2.1" --freq 2482.5e6 --duplex --tx-gain 40 --rx-gain 30
goto done
:find
"%GR%\Library\bin\uhd_find_devices.exe"
goto menu
:setup
call setup_windows.bat
set /p GR=<".gnuradio-path"
goto ready

:done
if errorlevel 1 echo The app stopped with an error. Copy the text above if you need help.
goto menu

:direct
"%GR%\python.exe" walkie_talkie.py %*
exit /b %errorlevel%

