$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    throw "Virtual environment Python not found at $VenvPython"
}

if (Get-Command npm -ErrorAction SilentlyContinue) {
    Write-Host "Building NOVA 2026 Studio UI bundle..."
    npm --prefix (Join-Path $ProjectRoot "web") run build
}

Write-Host "Installing NOVA Desktop, Start Menu, and Windows Startup shortcuts..."
& $VenvPython -c "from app.utils.windows_app import install_nova_shortcuts; paths = install_nova_shortcuts(install_startup=True); print('\n'.join(f'{k}: {v}' for k, v in paths.items()))"

Write-Host "Done. NOVA is ready in zero-click mode: it will start quietly on Windows sign-in and open cleanly from Desktop/Start Menu without any terminal."
