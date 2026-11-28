@echo off
setlocal EnableDelayedExpansion
title Dung Team AI Studio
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
echo   DANG DUNG TEAM AI STUDIO - Cong %APP_PORT%
echo =====================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -Command "$port = [int]'%APP_PORT%'; $conns = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue; if ($conns) { $pids = $conns | Select-Object -ExpandProperty OwningProcess -Unique; $stopped = $false; foreach ($p in $pids) { $proc = Get-Process -Id $p -ErrorAction SilentlyContinue; if ($proc -and $proc.ProcessName -match '^(python|python3|uvicorn)$') { Write-Host ('Dang dung tien trinh ' + $proc.ProcessName + ' (PID ' + $p + ')...'); Stop-Process -Id $p -Force -ErrorAction SilentlyContinue; $stopped = $true } else { Write-Host ('[BO QUA] Tien trinh PID ' + $p + ' khong phai python/uvicorn.') -ForegroundColor Yellow } }; if ($stopped) { Write-Host '[OK] Da dung Team AI Studio thanh cong!' -ForegroundColor Green } } else { Write-Host ('[INFO] Khong co server nao dang chay tren cong ' + $port + '.') -ForegroundColor Yellow }"

echo.
pause
