# One-time Patriot robot setup. Right-click this file > "Run with PowerShell".
# Installs what it needs into %LOCALAPPDATA%\PracticeOps\patriot-setup (first run takes a few minutes),
# then opens the browser and the setup window.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$home_ = Join-Path $env:LOCALAPPDATA 'PracticeOps\patriot-setup'
$venv = Join-Path $home_ 'venv'
$py = Join-Path $venv 'Scripts\python.exe'

if (-not (Test-Path $py)) {
    Write-Host 'Setting up (first run only)...'
    New-Item -ItemType Directory -Force $home_ | Out-Null
    $base = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $base) { throw 'Python is not installed. Install it from python.org, then run this again.' }
    & $base -m venv $venv
}
& $py -m pip install --quiet --disable-pip-version-check -r (Join-Path $here 'requirements.txt')
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $home_ 'browsers'
if ($args -notcontains '--show-key') { & $py -m playwright install chromium }
& $py (Join-Path $here 'patriot_setup.py') @args
