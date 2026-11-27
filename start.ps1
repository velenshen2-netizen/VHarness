# One-command start (Windows). First run installs dependencies and builds the web UI.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".venv")) {
    python -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt
}
if (-not (Test-Path "web\dist")) {
    Push-Location web
    npm install
    npm run build
    Pop-Location
}
if (-not (Test-Path ".env")) { Copy-Item .env.example .env }

.venv\Scripts\python -m server
