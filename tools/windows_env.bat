@echo off
rem Prepares this window to use the GNU Radio in folder %1 (used by setup_windows.bat and run_windows.bat).
rem Clears settings that other GNU Radio, UHD or Python installs leave behind, because they break this one.
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
set "GR_PREFIX="
set "GRC_BLOCKS_PATH="
set "UHD_PKG_PATH="
set "UHD_IMAGES_DIR="
set "VOLK_PREFIX="
set "QT_PLUGIN_PATH="
set "QT_QPA_PLATFORM_PLUGIN_PATH="
set "CONDA_PREFIX=%~1"
set "PATH=%~1;%~1\Library\mingw-w64\bin;%~1\Library\usr\bin;%~1\Library\bin;%~1\Scripts;%~1\bin;%SystemRoot%\System32;%PATH%"
if exist "%~1\etc\conda\activate.d\*.bat" for /f "delims=" %%F in ('dir /b "%~1\etc\conda\activate.d\*.bat"') do call "%~1\etc\conda\activate.d\%%F" >nul 2>&1
rem Firmware from our setup, in a folder that needs no administrator rights
if exist "%LOCALAPPDATA%\walkie-talkie\uhd_images\usrp_b200_fw.hex" set "UHD_IMAGES_DIR=%LOCALAPPDATA%\walkie-talkie\uhd_images"
exit /b 0
