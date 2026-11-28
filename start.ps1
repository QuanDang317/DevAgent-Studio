# Khởi chạy Team AI Studio (Backend + Frontend)
Set-Location $PSScriptRoot

if (!(Test-Path ".env") -and (Test-Path ".env.example")) {
    Copy-Item ".env.example" ".env"
}

if (!(Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Đang tạo môi trường Python (.venv)..." -ForegroundColor Cyan
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    .\.venv\Scripts\pip.exe install -r backend\requirements.txt
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

if (!(Test-Path "frontend\dist\index.html")) {
    Write-Host "Đang build giao diện Frontend..." -ForegroundColor Cyan
    Push-Location frontend
    if (!(Test-Path "node_modules")) {
        npm install
        if ($LASTEXITCODE -ne 0) { Pop-Location; exit $LASTEXITCODE }
    }
    npm run build
    $buildCode = $LASTEXITCODE
    Pop-Location
    if ($buildCode -ne 0) {
        Write-Host "[LOI] Build Frontend thất bại." -ForegroundColor Red
        exit $buildCode
    }
}

$port = 8899
if (Test-Path ".env") {
    $line = Get-Content ".env" | Where-Object { $_ -match '^\s*APP_PORT\s*=\s*(\d+)' } | Select-Object -First 1
    if ($line -match '(\d+)') { $port = [int]$matches[1] }
}

Write-Host ""
Write-Host "=================================================" -ForegroundColor Green
Write-Host "  Team AI Studio đang chạy tại: http://localhost:$port" -ForegroundColor Green
Write-Host "  Bấm Ctrl+C để dừng server." -ForegroundColor Yellow
Write-Host "=================================================" -ForegroundColor Green
Write-Host ""

.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port $port --reload --reload-dir backend
