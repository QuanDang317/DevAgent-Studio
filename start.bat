@echo off
setlocal EnableDelayedExpansion
title Team AI Studio
cd /d "%~dp0"

set "APP_PORT=8899"
if exist ".env" (
    for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
        if /I "%%~A"=="APP_PORT" if not "%%~B"=="" (
            set "RAW_PORT=%%~B"
            set "RAW_PORT=!RAW_PORT: =!"
            set "RAW_PORT=!RAW_PORT:"=!"
            for /f "delims=0123456789" %%X in ("!RAW_PORT!") do set "RAW_PORT="
            if not "!RAW_PORT!"=="" set "APP_PORT=!RAW_PORT!"
        )
    )
)

echo =====================================================
echo   TEAM AI STUDIO - Khoi chay doi ngu AI Agents
echo =====================================================
echo.

REM Kiem tra neu server da chay san tren cong %APP_PORT%
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-WebRequest -Uri ('http://127.0.0.1:' + '%APP_PORT%' + '/api/health') -TimeoutSec 2 -UseBasicParsing | Out-Null; exit 0 } catch { exit 1 }"
if %errorlevel%==0 goto ALREADY_RUNNING

if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        echo [INFO] Da tao file .env tu .env.example
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] Dang tao moi truong Python .venv ...
    python -m venv .venv
    if errorlevel 1 goto ERR
    ".venv\Scripts\pip.exe" install -r backend\requirements.txt
    if errorlevel 1 goto ERR
)

if not exist "frontend\dist\index.html" (
    echo [INFO] Dang build giao dien Frontend ...
    pushd frontend
    if not exist "node_modules" (
        call npm install
        if errorlevel 1 (
            popd
            goto ERR
        )
    )
    call npm run build
    if errorlevel 1 (
        popd
        goto ERR
    )
    popd
)

echo [OK] Dang khoi dong server tai: http://localhost:%APP_PORT%
echo [INFO] Trinh duyet se tu dong mo sau 2 giay...
echo [INFO] Giu cua so nay mo khi dang dung app. Dong cua so nay de tat server.
echo.

start "" /b powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process ('http://localhost:' + '%APP_PORT%')"

"%~dp0.venv\Scripts\python.exe" -m uvicorn backend.main:app --host 127.0.0.1 --port %APP_PORT%
goto END

:ALREADY_RUNNING
echo [OK] Server dang chay san tai http://localhost:%APP_PORT%
echo Dang mo trinh duyet...
start "" "http://localhost:%APP_PORT%"
ping -n 3 127.0.0.1 >nul
exit /b 0

:ERR
echo.
echo [LOI] Khong the khoi dong Team AI Studio. Xem thong bao loi o tren.
pause
exit /b 1

:END
echo.
echo Server da dung.
pause
