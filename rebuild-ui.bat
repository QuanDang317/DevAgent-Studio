@echo off
setlocal EnableDelayedExpansion
title Rebuild Giao Dien - Team AI Studio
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
echo   REBUILD GIAO DIEN FRONTEND - Team AI Studio
echo =====================================================
echo.

pushd frontend
if not exist "node_modules" (
    echo [INFO] Dang cai dependencies npm...
    call npm install
    if errorlevel 1 (
        echo.
        echo [LOI] npm install that bai!
        popd
        pause
        exit /b 1
    )
)
echo [INFO] Dang build ban moi...
call npm run build
if errorlevel 1 (
    echo.
    echo [LOI] Build that bai! Kiem tra thong bao o tren.
    popd
    pause
    exit /b 1
)
popd

echo.
echo [OK] Build giao dien thanh cong!
echo Hay tai lai trang F5 tren http://localhost:%APP_PORT% hoac chay start.bat.
echo.
pause
