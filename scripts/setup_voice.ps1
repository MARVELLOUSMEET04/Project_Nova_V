param(
    [ValidateSet("vosk", "whisper")]
    [string]$Engine = "vosk"
)

$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
$modelsDirectory = Join-Path $projectRoot "models"
$modelName = "vosk-model-small-en-us-0.15"
$modelDirectory = Join-Path $modelsDirectory $modelName
$archivePath = Join-Path ([System.IO.Path]::GetTempPath()) "$modelName.zip"
$modelUrl = "https://alphacephei.com/vosk/models/$modelName.zip"

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Project virtual environment not found. Create it first with: py -3.11 -m venv .venv"
}

& $python -m pip install -r (Join-Path $projectRoot "requirements-voice.txt")
if ($LASTEXITCODE -ne 0) {
    throw "Voice package installation failed with exit code $LASTEXITCODE."
}

if ($Engine -eq "whisper") {
    & $python -m pip install -r (Join-Path $projectRoot "requirements-whisper.txt")
    if ($LASTEXITCODE -ne 0) {
        throw "Whisper package installation failed with exit code $LASTEXITCODE."
    }

    $modelCache = Join-Path $modelsDirectory "whisper-cache"
    Write-Host "Preparing the local Whisper base.en model (one-time download, about 150 MB)..."
    & $python -c "from faster_whisper import WhisperModel; WhisperModel('base.en', device='cpu', compute_type='int8', download_root=r'$modelCache')"
    if ($LASTEXITCODE -ne 0) {
        throw "Whisper model download failed with exit code $LASTEXITCODE."
    }

    $envPath = Join-Path $projectRoot ".env"
    if (-not (Test-Path -LiteralPath $envPath -PathType Leaf)) {
        Copy-Item -LiteralPath (Join-Path $projectRoot ".env.example") -Destination $envPath
    }
    $lines = [System.Collections.Generic.List[string]]::new()
    $engineUpdated = $false
    $modelUpdated = $false
    foreach ($line in Get-Content -LiteralPath $envPath) {
        if ($line -match '^NOVA_STT_ENGINE=') {
            $lines.Add("NOVA_STT_ENGINE=whisper")
            $engineUpdated = $true
        }
        elseif ($line -match '^NOVA_WHISPER_MODEL=') {
            $lines.Add("NOVA_WHISPER_MODEL=base.en")
            $modelUpdated = $true
        }
        else {
            $lines.Add($line)
        }
    }
    if (-not $engineUpdated) { $lines.Add("NOVA_STT_ENGINE=whisper") }
    if (-not $modelUpdated) { $lines.Add("NOVA_WHISPER_MODEL=base.en") }
    [System.IO.File]::WriteAllLines($envPath, $lines, [System.Text.UTF8Encoding]::new($false))
    Write-Host "Configured NOVA to use local Whisper on CPU (int8)."
}

if (Test-Path -LiteralPath $modelDirectory -PathType Container) {
    Write-Host "Vosk model already exists at $modelDirectory."
} else {
    $null = New-Item -ItemType Directory -Path $modelsDirectory -Force
    try {
        [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12
        Write-Host "Downloading the 40 MB local English speech model..."
        Invoke-WebRequest -Uri $modelUrl -OutFile $archivePath -UseBasicParsing
        Expand-Archive -LiteralPath $archivePath -DestinationPath $modelsDirectory
        if (-not (Test-Path -LiteralPath $modelDirectory -PathType Container)) {
            throw "The downloaded archive did not contain the expected model folder."
        }
    }
    finally {
        Remove-Item -LiteralPath $archivePath -Force -ErrorAction SilentlyContinue
    }
}

Write-Host "NOVA local voice setup is ready. Start NOVA, then use /listen or /voice on."
