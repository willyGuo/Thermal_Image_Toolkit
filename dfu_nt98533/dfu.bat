@echo off
cd /d "%~dp0"

set "CONFIG_FILE=dfu.cfg"
set "IMAGE_DIR=dfu_image"

if not exist "%CONFIG_FILE%" (
    echo [ERROR] Config file not found: %CONFIG_FILE%
    goto ERROR_EXIT
)

for %%k in (FW bootloader dts u-boot kernel rootfs appfs uenv) do set "CFG_%%k="
for /f "usebackq eol=# tokens=1,2" %%a in ("%CONFIG_FILE%") do set "CFG_%%a=%%~b"

if not defined CFG_FW (
    echo [ERROR] FW version is missing in %CONFIG_FILE%
    goto ERROR_EXIT
)
set "FW_VERSION=%CFG_FW%"

set "UPDATE_TOTAL=0"
set "UPDATE_INDEX=0"

call :CHECK_ITEM bootloader LD98533A.bin
if errorlevel 1 goto ERROR_EXIT
call :CHECK_ITEM dts nvt-evb.bin
if errorlevel 1 goto ERROR_EXIT
call :CHECK_ITEM u-boot u-boot.lzma.bin
if errorlevel 1 goto ERROR_EXIT
call :CHECK_ITEM kernel uImage.bin
if errorlevel 1 goto ERROR_EXIT
call :CHECK_ITEM rootfs rootfs.squash.bin.raw
if errorlevel 1 goto ERROR_EXIT
call :CHECK_ITEM appfs appfs.jffs2.nor.bin.raw
if errorlevel 1 goto ERROR_EXIT
call :CHECK_ITEM uenv uenv.bin
if errorlevel 1 goto ERROR_EXIT

echo ========================================
echo Config: %CONFIG_FILE%
echo   FW_VERSION = %FW_VERSION%
echo   bootloader = %CFG_bootloader%
echo   dts        = %CFG_dts%
echo   u-boot     = %CFG_u-boot%
echo   kernel     = %CFG_kernel%
echo   rootfs     = %CFG_rootfs%
echo   appfs      = %CFG_appfs%
echo   uenv       = %CFG_uenv%

echo ========================================
echo Please restart the device and enter DFU mode...
echo Waiting for USB device (07b4:0109) to connect...
echo ========================================

:WAIT_LOOP
:: Check if the USB device exists
dfu-util-static.exe -d 07b4:0109 -l | findstr "07b4:0109" >nul
if %errorlevel% equ 0 (
    echo.
    echo [OK] DFU device detected! Starting the update process...
    goto START_UPDATE
)

:: Wait 1 second and print a dot
powershell -Command "Write-Host -NoNewline '.'"
ping -n 2 127.0.0.1 >nul
goto WAIT_LOOP

:START_UPDATE
echo ========================================
echo Starting partition flashing...
echo ========================================

call :FLASH bootloader 0 LD98533A.bin
if errorlevel 1 goto ERROR_EXIT

call :FLASH dts 1 nvt-evb.bin
if errorlevel 1 goto ERROR_EXIT

call :FLASH u-boot 2 u-boot.lzma.bin
if errorlevel 1 goto ERROR_EXIT

call :FLASH kernel 3 uImage.bin
if errorlevel 1 goto ERROR_EXIT

call :FLASH rootfs 4 rootfs.squash.bin.raw
if errorlevel 1 goto ERROR_EXIT

call :FLASH appfs 5 appfs.jffs2.nor.bin.raw
if errorlevel 1 goto ERROR_EXIT

::如果要更新uenv.bin必須註解update_done -D update_done.bin -R才有效
call :FLASH uenv 7 uenv.bin
if errorlevel 1 goto ERROR_EXIT

if "%CFG_uenv%"=="1" (
    echo [SKIP] update_done: uenv = 1
    echo ========================================
    echo [SUCCESS] Selected firmware updated successfully. Device was not rebooted.
    echo ========================================
    echo.
    echo [ACTION REQUIRED] Please enter Ctrl+C to exit and type "reset" in the U-Boot console to reboot the device and apply the new uenv settings.
    echo.
    pause
    exit /b 0
)

echo.
echo ----------------------------------------
echo [FINAL] Sending update_done marker (FW %FW_VERSION%) and rebooting ...
echo ----------------------------------------
powershell -Command "[System.IO.File]::WriteAllBytes('update_done.bin', [System.Text.Encoding]::ASCII.GetBytes('UPDATE_DONE:' + $env:FW_VERSION))"
if errorlevel 1 goto ERROR_EXIT

dfu-util-static.exe -d 07b4:0109 -a update_done -D update_done.bin -R
if errorlevel 1 goto ERROR_EXIT

del /f /q update_done.bin >nul 2>&1
if exist update_done.bin echo [WARN] Could not delete update_done.bin

echo ========================================
echo [SUCCESS] Selected firmware updated successfully, device rebooted!
echo ========================================
pause
exit /b 0

:ERROR_EXIT
echo.
echo [ERROR] Flashing process failed or was interrupted!
pause
exit /b 1

:: %1 = config key, %2 = image file name
:CHECK_ITEM
set "FLAG="
call set "FLAG=%%CFG_%~1%%"
if "%FLAG%"=="0" exit /b 0
if not "%FLAG%"=="1" (
    echo [ERROR] "%~1" must be 0 or 1 in %CONFIG_FILE%, got "%FLAG%"
    exit /b 1
)
if not exist "%IMAGE_DIR%\%~2" (
    echo [ERROR] "%~1" is enabled but image not found: %IMAGE_DIR%\%~2
    exit /b 1
)
set /a UPDATE_TOTAL+=1
exit /b 0

:: %1 = config key, %2 = DFU alt setting, %3 = image file name
:FLASH
set "FLAG="
call set "FLAG=%%CFG_%~1%%"
if not "%FLAG%"=="1" (
    echo [SKIP] %~1: %~3
    exit /b 0
)
set /a UPDATE_INDEX+=1
echo.
echo ----------------------------------------
echo [UPDATE %UPDATE_INDEX%/%UPDATE_TOTAL%] Updating %~1 ...
echo   File      : %IMAGE_DIR%\%~3
echo   Partition : alt %~2
echo ----------------------------------------
dfu-util-static.exe -d 07b4:0109 -a %~2 -D "%IMAGE_DIR%\%~3"
if errorlevel 1 (
    echo [FAIL] %~1 update failed: %~3
    exit /b 1
)
echo [DONE %UPDATE_INDEX%/%UPDATE_TOTAL%] %~1 updated
exit /b 0