$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$PyInstaller = Join-Path $ProjectRoot ".venv\Scripts\pyinstaller.exe"
if (-not (Test-Path $PyInstaller)) {
    throw "PyInstaller not found at $PyInstaller. Install requirements first."
}

if (Get-Command npm -ErrorAction SilentlyContinue) {
    Write-Host "Building NOVA 2026 Studio UI..."
    npm --prefix (Join-Path $ProjectRoot "web") run build
}

Write-Host "Generating NOVA icon..."
& $VenvPython -c "from app.utils.windows_app import DEFAULT_ICON_PNG, DEFAULT_ICON_ICO, build_ico_from_png; build_ico_from_png(DEFAULT_ICON_PNG, DEFAULT_ICON_ICO)"

Write-Host "Compiling standalone NOVA.exe with PyInstaller..."
& $PyInstaller --noconfirm --clean (Join-Path $ProjectRoot "nova.spec")

$ExePath = Join-Path $ProjectRoot "dist\NOVA\NOVA.exe"
if (-not (Test-Path $ExePath)) {
    throw "Expected compiled executable missing at $ExePath"
}

Write-Host "Updating Desktop, Start Menu, and Windows Startup shortcuts to NOVA.exe..."
& $VenvPython -c "from app.utils.windows_app import install_nova_shortcuts; paths = install_nova_shortcuts(install_startup=True); print('\n'.join(f'{k}: {v}' for k, v in paths.items()))"

Write-Host "Build complete: $ExePath"
