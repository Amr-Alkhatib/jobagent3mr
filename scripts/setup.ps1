# One-time setup on Windows. Run from the project folder:
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
    Write-Host "Claude Code is not installed yet. Install it with:  irm https://claude.ai/install.ps1 | iex" -ForegroundColor Yellow
}
if (-not (Test-Path .venv)) { py -3 -m venv .venv }
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\pip install -e ".[dev]"

foreach ($pair in @(@(".env.example", ".env"), @("config.example.yaml", "config.yaml"), @("profile.example.yaml", "profile.yaml"))) {
    if (-not (Test-Path $pair[1])) { Copy-Item $pair[0] $pair[1]; Write-Host "Created $($pair[1]) - fill it in." }
}
New-Item -ItemType Directory -Force cv | Out-Null
Write-Host ""
Write-Host "Next:"
Write-Host "  1. Fill IMAP_USER and TUM_ID in .env, and the TODOs in profile.yaml"
Write-Host "  2. Sign in once:  .\.venv\Scripts\jobagent login claude   (Claude + Canva)   and   .\.venv\Scripts\jobagent login mail"
Write-Host "     Check:  .\.venv\Scripts\jobagent doctor"
Write-Host "  3. Try it:  .\.venv\Scripts\jobagent run"
Write-Host "  4. Daily at 7:30:  powershell -ExecutionPolicy Bypass -File scripts\schedule-daily.ps1"
