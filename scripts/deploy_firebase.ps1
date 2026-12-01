[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[a-z][a-z0-9-]{4,28}[a-z0-9]$')]
    [string]$ProjectId,

    [Parameter(Mandatory = $true)]
    [string]$AllowedEmails,

    [string]$Region = 'asia-south1'
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$webConfig = Join-Path $projectRoot 'web\.env.local'
$requiredWebKeys = @(
    'VITE_FIREBASE_API_KEY',
    'VITE_FIREBASE_AUTH_DOMAIN',
    'VITE_FIREBASE_PROJECT_ID',
    'VITE_FIREBASE_APP_ID'
)

foreach ($commandName in @('gcloud', 'firebase', 'npm')) {
    if (-not (Get-Command $commandName -ErrorAction SilentlyContinue)) {
        throw "Install and sign in to '$commandName' before deploying."
    }
}
if (-not (Test-Path -LiteralPath $webConfig -PathType Leaf)) {
    throw 'Create web\.env.local from web\.env.example and fill in the Firebase Web App config.'
}
foreach ($keyName in $requiredWebKeys) {
    if (-not (Select-String -LiteralPath $webConfig -Pattern "^$([regex]::Escape($keyName))=.+$" -Quiet)) {
        throw "Set $keyName in web\.env.local before deploying."
    }
}
if ($ProjectId -ne (Select-String -LiteralPath $webConfig -Pattern '^VITE_FIREBASE_PROJECT_ID=(.+)$' | Select-Object -First 1).Matches[0].Groups[1].Value.Trim()) {
    throw 'The Firebase project ID must match VITE_FIREBASE_PROJECT_ID in web\.env.local.'
}
$emailList = @($AllowedEmails -split '[;,]' | ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { $_ })
$invalidEmails = @($emailList | Where-Object { $_ -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$' })
if ($emailList.Count -eq 0 -or $invalidEmails.Count -gt 0) {
    throw 'Pass one or more invited Google account emails, separated by semicolons.'
}

Push-Location $projectRoot
try {
    gcloud config set project $ProjectId | Out-Null
    gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com --project $ProjectId
    if ($LASTEXITCODE -ne 0) { throw 'Could not enable the Cloud Run deployment services.' }

    $secretName = 'nova-gemini-api-key'
    gcloud secrets describe $secretName --project $ProjectId *> $null
    if ($LASTEXITCODE -ne 0) {
        throw "Create Secret Manager secret '$secretName' and add a Gemini Developer API key version before deploying. Keep the key out of .env.local and source files."
    }

    $serviceAccountName = 'nova-runtime'
    $serviceAccount = "$serviceAccountName@$ProjectId.iam.gserviceaccount.com"
    gcloud iam service-accounts describe $serviceAccount --project $ProjectId *> $null
    if ($LASTEXITCODE -ne 0) {
        gcloud iam service-accounts create $serviceAccountName --display-name 'NOVA Cloud Runtime' --project $ProjectId
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the NOVA Cloud Run service account.' }
    }
    gcloud secrets add-iam-policy-binding $secretName --member "serviceAccount:$serviceAccount" --role roles/secretmanager.secretAccessor --project $ProjectId | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not grant the NOVA runtime access to its Gemini API key secret.' }

    $allowedValue = $emailList -join ';'
    $envValues = "^~^FIREBASE_PROJECT_ID=$ProjectId~FIREBASE_ALLOWED_EMAILS=$allowedValue~NOVA_CORS_ORIGINS=https://nova-ai-04.web.app,https://nova-ai-04.firebaseapp.com~NOVA_PRIMARY_PROVIDER=gemini~NOVA_FALLBACK_PROVIDER=none~NOVA_WEB_SEARCH_ENABLED=false"
    gcloud run deploy nova-api --source . --region $Region --project $ProjectId --service-account $serviceAccount --allow-unauthenticated --max 1 --min 0 --cpu 1 --memory 1Gi --timeout 60 --concurrency 5 --set-env-vars $envValues --set-secrets 'GEMINI_API_KEY=nova-gemini-api-key:latest'
    if ($LASTEXITCODE -ne 0) { throw 'Cloud Run deployment failed. Review the gcloud output above.' }

    Push-Location (Join-Path $projectRoot 'web')
    try {
        npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw 'React production build failed.' }
    }
    finally { Pop-Location }

    firebase deploy --project $ProjectId --only hosting
    if ($LASTEXITCODE -ne 0) { throw 'Firebase Hosting deployment failed.' }

    Write-Host 'NOVA presentation site: https://nova-ai-04.web.app'
    Write-Host "Only these signed-in Google accounts can use chat: $($emailList -join ', ')"
}
finally {
    Pop-Location
}
