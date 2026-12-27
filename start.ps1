# Starts G1RESQ on http://localhost:8000
#   .\start.ps1 -Setup    first time (needs internet): installs everything
#   .\start.ps1           normal start, works offline
param([switch]$Setup, [int]$Port = 8000)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$python = @(".venv\Scripts\python.exe", "..\.venv\Scripts\python.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $python) {
    if (-not $Setup) { throw "No .venv found. Run: .\start.ps1 -Setup" }
    py -3.12 -m venv .venv
    $python = ".venv\Scripts\python.exe"
}
$python = (Resolve-Path $python).Path

function Invoke-Step([string]$Name, [scriptblock]$Command) {
    Write-Host "== $Name"
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$Name failed (exit code $LASTEXITCODE)" }
}

if ($Setup) {
    Invoke-Step "Python packages" { & $python -m pip install -q -r requirements.txt }
    Invoke-Step "Whisper speech model" { & $python backend\scripts\setup_models.py }
    Invoke-Step "Gemma 3n model" { ollama pull gemma3n:e2b }
    Invoke-Step "Website packages" { npm --prefix frontend ci }
}

# Rebuild the website only when its source is newer than the last build
$built = Get-Item frontend\dist\index.html -ErrorAction SilentlyContinue
$newest = Get-ChildItem frontend\src, frontend\public, frontend\index.html, frontend\vite.config.js -Recurse -File |
    Sort-Object LastWriteTime | Select-Object -Last 1
if (-not $built -or $newest.LastWriteTime -gt $built.LastWriteTime) {
    Invoke-Step "Building website" { npm --prefix frontend run build }
}

try {
    $models = (Invoke-RestMethod "http://localhost:11434/api/tags" -TimeoutSec 3).models.name
    if ($models -notcontains "gemma3n:e2b") { Write-Warning "Gemma is not installed. Run: ollama pull gemma3n:e2b" }
} catch {
    Write-Warning "Ollama is not running. Reports still arrive with safety rules only, and are assessed once Ollama starts."
}

Write-Host "`nG1RESQ: http://localhost:$Port   (Ctrl+C to stop)`n"
& $python -m uvicorn backend.app.main:app --host 127.0.0.1 --port $Port
