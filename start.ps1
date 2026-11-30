$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "             STARTING PHOTOCAD STUDIO (v1.0)              " -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan

$ROOT_DIR = $PSScriptRoot
$BACKEND_DIR = Join-Path $ROOT_DIR 'backend'
$FRONTEND_DIR = Join-Path $ROOT_DIR 'frontend'
$LOG_DIR = Join-Path $ROOT_DIR 'storage\logs'
New-Item -ItemType Directory -Force -Path $LOG_DIR | Out-Null

function Show-LogTail {
    param([string] $Path)
    if (Test-Path $Path) {
        Write-Host "--- $Path ---" -ForegroundColor DarkGray
        Get-Content $Path -Tail 25 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host $_ -ForegroundColor DarkGray }
    }
}

function Wait-ForService {
    param(
        [Parameter(Mandatory = $true)] $Process,
        [Parameter(Mandatory = $true)] [string] $Name,
        [Parameter(Mandatory = $true)] [string] $Url,
        [int] $TimeoutSeconds = 60
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if ($Process.HasExited) {
            throw "$Name exited during startup with code $($Process.ExitCode)."
        }
        try {
            $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
            if ([int] $response.StatusCode -ge 200 -and [int] $response.StatusCode -lt 400) {
                Write-Host "[ok] $Name responded at $Url" -ForegroundColor Green
                return
            }
        } catch {
            # Service is not listening yet; keep polling.
        }
        Start-Sleep -Milliseconds 500
    }
    throw "Timed out waiting for $Name at $Url."
}

$backendProcess = $null
$frontendProcess = $null

try {
    if (-not (Test-Path "$ROOT_DIR\.env") -and (Test-Path "$ROOT_DIR\.env.example")) {
        Write-Host "[!] No .env detected - running in Zero-Heat Local Fallback mode." -ForegroundColor Yellow
        Write-Host "    Copy .env.example to .env to enable Modal L4 GPU & live Gemini/Claude models." -ForegroundColor DarkGray
    }

    if ($env:VIRTUAL_ENV -and -not (Test-Path (Join-Path $env:VIRTUAL_ENV 'Scripts\python.exe'))) {
        Write-Host "[!] Ignoring broken VIRTUAL_ENV: $env:VIRTUAL_ENV" -ForegroundColor Yellow
        Remove-Item Env:VIRTUAL_ENV -ErrorAction SilentlyContinue
    }

    $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if (-not $uvCmd) {
        throw "'uv' was not found on PATH. Install it from https://docs.astral.sh/uv/getting-started/installation/."
    }
    $npmCmd = Get-Command npm -ErrorAction SilentlyContinue
    if (-not $npmCmd) {
        throw "'npm' was not found on PATH. Install Node.js 20+ from https://nodejs.org/."
    }

    Write-Host "[1/4] Syncing backend environment with uv..." -ForegroundColor Green
    Push-Location $BACKEND_DIR
    try {
        & $uvCmd.Source sync --extra dev
        if ($LASTEXITCODE -ne 0) { throw "uv sync failed with exit code $LASTEXITCODE." }
    } finally {
        Pop-Location
    }

    Write-Host "[2/4] Installing frontend dependencies..." -ForegroundColor Green
    if (Test-Path (Join-Path $FRONTEND_DIR 'package-lock.json')) {
        & $npmCmd.Source --prefix $FRONTEND_DIR ci
    } else {
        & $npmCmd.Source --prefix $FRONTEND_DIR install
    }
    if ($LASTEXITCODE -ne 0) { throw "npm dependency install failed with exit code $LASTEXITCODE." }

    $backendOut = Join-Path $LOG_DIR 'backend.out.log'
    $backendErr = Join-Path $LOG_DIR 'backend.err.log'
    $frontendOut = Join-Path $LOG_DIR 'frontend.out.log'
    $frontendErr = Join-Path $LOG_DIR 'frontend.err.log'

    Write-Host "[3/4] Launching FastAPI + LangGraph Backend on http://localhost:8000..." -ForegroundColor Green
    $backendProcess = Start-Process `
        -FilePath $uvCmd.Source `
        -ArgumentList @('run', 'uvicorn', 'app.main:app', '--reload', '--port', '8000') `
        -WorkingDirectory $BACKEND_DIR `
        -RedirectStandardOutput $backendOut `
        -RedirectStandardError $backendErr `
        -PassThru

    Write-Host "[4/4] Launching React Three Fiber Studio on http://localhost:5173..." -ForegroundColor Green
    $frontendProcess = Start-Process `
        -FilePath $npmCmd.Source `
        -ArgumentList @('--prefix', $FRONTEND_DIR, 'run', 'dev') `
        -WorkingDirectory $FRONTEND_DIR `
        -RedirectStandardOutput $frontendOut `
        -RedirectStandardError $frontendErr `
        -PassThru

    Wait-ForService -Process $backendProcess -Name 'FastAPI backend' -Url 'http://127.0.0.1:8000/health' -TimeoutSeconds 60
    Wait-ForService -Process $frontendProcess -Name 'Vite frontend' -Url 'http://127.0.0.1:5173/' -TimeoutSeconds 60

    Write-Host "`nPhotoCAD Studio v1.0 is up and running!" -ForegroundColor Cyan
    Write-Host "3D CAD Studio:      http://localhost:5173" -ForegroundColor Yellow
    Write-Host "FastAPI Swagger:    http://localhost:8000/docs" -ForegroundColor Yellow
    Write-Host "Cloud Tier Health:  http://localhost:8000/api/health/cloud" -ForegroundColor Yellow
    Write-Host "`nPress Ctrl+C or close the opened windows to stop." -ForegroundColor DarkGray
} catch {
    Write-Host "`n[x] PhotoCAD failed to start: $($_.Exception.Message)" -ForegroundColor Red
    foreach ($process in @($backendProcess, $frontendProcess)) {
        if ($process -and -not $process.HasExited) {
            Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
        }
    }
    Show-LogTail -Path (Join-Path $LOG_DIR 'backend.err.log')
    Show-LogTail -Path (Join-Path $LOG_DIR 'frontend.err.log')
    exit 1
}
