[CmdletBinding()]
param(
    [string]$AllowedEmails
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'NOVA Python environment not found. Create .venv and install requirements.txt first.'
}
$emails = @($AllowedEmails -split '[;,]' | ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { $_ })
if (@($emails | Where-Object { $_ -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$' }).Count -gt 0) {
    throw 'Pass valid Google account emails, separated by semicolons, or omit the parameter for public sign-in.'
}

$env:FIREBASE_PROJECT_ID = 'nova-ai-14f10'
$env:FIREBASE_ALLOWED_EMAILS = $emails -join ';'
$env:NOVA_PRESENTATION_PUBLIC = if ($emails.Count -eq 0) { 'true' } else { 'false' }
$env:NOVA_CORS_ORIGINS = 'https://nova-ai-04.web.app'
$env:NOVA_PRESENTATION_MODE = 'true'
$env:NOVA_PRIMARY_PROVIDER = 'ollama'
$env:NOVA_FALLBACK_PROVIDER = 'none'
$env:NOVA_WEB_SEARCH_ENABLED = 'false'
$env:NOVA_API_HOST = '127.0.0.1'
$env:NOVA_API_PORT = '8000'

if ($emails.Count -eq 0) {
    Write-Host 'Starting NOVA presentation API for guest sessions (no Google sign-in; Ollama only; presentation-safe skills).'
}
else {
    Write-Host "Starting NOVA presentation API for: $($emails -join ', ') (Ollama only; presentation-safe skills)."
}
Write-Host 'Leave this window open during the demo. Start the Cloudflare tunnel in another window.'
Push-Location $projectRoot
try { & $python scripts\run_api.py }
finally { Pop-Location }
