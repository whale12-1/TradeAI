param(
    [switch]$HttpMoex,
    [switch]$WebOnly
)

$ErrorActionPreference = "Stop"

# Ensure Cargo / Rust toolchain is available in PATH for Tauri builds.
$CargoBin = Join-Path $env:USERPROFILE ".cargo\bin"
if ((Test-Path $CargoBin) -and -not ($env:PATH -split ";" | Where-Object { $_ -eq $CargoBin })) {
    $env:PATH = "$CargoBin;$env:PATH"
}

if ($HttpMoex) {
    $env:TRADECURSOR_MOEX_BASE_URL = "http://iss.moex.com/iss"
    Write-Host "[TradeCursor] MOEX base URL set to HTTP: $env:TRADECURSOR_MOEX_BASE_URL" -ForegroundColor Cyan
}

$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$BackendDir = Join-Path $RepoRoot "backend"
$DesktopDir = Join-Path $RepoRoot "desktop"

if ($WebOnly) {
    Write-Host "[TradeCursor] Starting FastAPI (127.0.0.1:8765) and Vite (127.0.0.1:1420)..." -ForegroundColor Green
    $BackendProc = Start-Process -FilePath "uv" `
        -ArgumentList @("run", "uvicorn", "src.api.app:app", "--host", "127.0.0.1", "--port", "8765", "--reload") `
        -WorkingDirectory $BackendDir `
        -PassThru

    try {
        Push-Location $DesktopDir
        npm run dev
    } finally {
        Pop-Location
        if ($BackendProc -and -not $BackendProc.HasExited) {
            Write-Host "[TradeCursor] Stopping FastAPI (PID $($BackendProc.Id))..." -ForegroundColor Yellow
            Stop-Process -Id $BackendProc.Id -Force -ErrorAction SilentlyContinue
        }
    }
} else {
    Write-Host "[TradeCursor] Launching native Tauri desktop app..." -ForegroundColor Green
    Push-Location $DesktopDir
    try {
        npm run tauri dev
    } finally {
        Pop-Location
    }
}
