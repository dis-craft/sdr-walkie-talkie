@echo off
rem Starts the walkie-talkie on Windows. Double-click it for a menu, or pass options:
rem   .\run_windows.bat --radio uhd --radio-args "type=b200" --freq 2482.5e6
setlocal
title Walkie-talkie
cd /d "%~dp0"
set "RC=C:\radioconda"
if not exist "%RC%\python.exe" goto nosetup
call "%RC%\Scripts\activate.bat"
if not "%~1"=="" goto direct

:menu
echo.
echo   1  Simulator, no radio needed
echo   2  USRP: talk to another radio       (antenna on RF A TX/RX)
echo   3  USRP alone: hear yourself         (antennas on RF A TX/RX and RX2)
echo   4  Pluto: talk to another radio      (needs the driver, see README)
echo   5  Pluto alone: hear yourself        (needs the driver, see README)
echo   6  Check that the USRP is found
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
if "%PICK%"=="0" exit /b 0
goto menu

:sim
"%RC%\python.exe" walkie_talkie.py
goto done
:usrp
"%RC%\python.exe" walkie_talkie.py --radio uhd --radio-args "type=b200" --freq 2482.5e6 --tx-gain 40 --rx-gain 40
goto done
:usrpself
"%RC%\python.exe" walkie_talkie.py --radio uhd --radio-args "type=b200" --freq 2482.5e6 --rx-antenna RX2 --duplex --tx-gain 40 --rx-gain 30
goto done
:pluto
"%RC%\python.exe" walkie_talkie.py --radio pluto --radio-args "ip:192.168.2.1" --freq 2482.5e6 --tx-gain 40 --rx-gain 40
goto done
:plutoself
"%RC%\python.exe" walkie_talkie.py --radio pluto --radio-args "ip:192.168.2.1" --freq 2482.5e6 --duplex --tx-gain 40 --rx-gain 30
goto done
:find
"%RC%\Library\bin\uhd_find_devices.exe"
goto menu

:done
if errorlevel 1 echo The app stopped with an error. Copy the text above if you need help.
goto menu

:direct
"%RC%\python.exe" walkie_talkie.py %*
exit /b %errorlevel%

:nosetup
echo GNU Radio is not installed yet. Double-click setup_windows.bat first.
pause
exit /b 1
