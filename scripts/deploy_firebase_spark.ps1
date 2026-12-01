[CmdletBinding()]
param(
    [string]$ProjectId = 'nova-ai-14f10',

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^https://[a-z0-9-]+\.trycloudflare\.com/?$')]
    [string]$ApiUrl
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$webRoot = Join-Path $projectRoot 'web'
$webConfig = Join-Path $webRoot '.env.local'
if (-not (Get-Command firebase -ErrorAction SilentlyContinue)) {
    throw 'Firebase CLI is missing. Install it with: npm install -g firebase-tools'
}
if (-not (Test-Path -LiteralPath $webConfig -PathType Leaf)) {
    throw 'Create web\.env.local from web\.env.example and enter the Firebase Web App config.'
}
foreach ($keyName in @('VITE_FIREBASE_API_KEY','VITE_FIREBASE_AUTH_DOMAIN','VITE_FIREBASE_PROJECT_ID','VITE_FIREBASE_APP_ID')) {
    if (-not (Select-String -LiteralPath $webConfig -Pattern "^$([regex]::Escape($keyName))=.+$" -Quiet)) {
        throw "Set $keyName in web\.env.local before publishing."
    }
}
$configuredProject = (Select-String -LiteralPath $webConfig -Pattern '^VITE_FIREBASE_PROJECT_ID=(.+)$' | Select-Object -First 1).Matches[0].Groups[1].Value.Trim().Trim('"').Trim("'")
if ($ProjectId -ne $configuredProject) {
    throw 'ProjectId must match VITE_FIREBASE_PROJECT_ID in web\.env.local.'
}
if ($ApiUrl -match 'YOUR-TUNNEL') {
    throw 'Replace YOUR-TUNNEL with the actual trycloudflare.com URL printed by cloudflared.'
}

Push-Location $webRoot
try {
    $env:VITE_NOVA_API_URL = $ApiUrl.TrimEnd('/')
    npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw 'React production build failed.' }
}
finally {
    Remove-Item Env:VITE_NOVA_API_URL -ErrorAction SilentlyContinue
    Pop-Location
}

Push-Location $projectRoot
try {
    firebase deploy --config firebase.spark.json --project $ProjectId --only hosting
    if ($LASTEXITCODE -ne 0) { throw 'Firebase Hosting deployment failed.' }
    Write-Host 'NOVA presentation site: https://nova-ai-04.web.app'
    Write-Host "The API tunnel must remain running at $($ApiUrl.TrimEnd('/')) during the demo."
}
finally { Pop-Location }
