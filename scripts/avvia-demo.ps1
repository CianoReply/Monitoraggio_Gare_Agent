param(
    [string]$Model = "qwen3.5:4b",
    [int]$Days = 3,
    [switch]$SkipIngestion
)

$ErrorActionPreference = "Continue"
$agentRoot = Split-Path -Parent $PSScriptRoot
$radar = Split-Path -Parent $agentRoot
$be = Join-Path $radar "Monitoraggio_Gare_BE"
$fe = Join-Path $radar "Monitoraggio_Gare_FE"

function Step($text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }

function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}

function Check($what) {
    if ($LASTEXITCODE -ne 0) { throw "$what non riuscito (codice $LASTEXITCODE)." }
}

function Ensure-Package($id, [scriptblock]$present) {
    if (-not (& $present)) {
        Write-Host "Installo $id…"
        winget install --id $id -e --accept-source-agreements --accept-package-agreements
        Refresh-Path
        if (-not (& $present)) { throw "$id installato: chiudere e riaprire PowerShell, poi rilanciare lo script." }
    }
}

function Has-Python {
    if (-not (Get-Command py -ErrorAction SilentlyContinue)) { return $false }
    & py -3.12 -c "print(1)" *> $null
    return ($LASTEXITCODE -eq 0)
}

function Has-Node {
    if (-not (Get-Command node -ErrorAction SilentlyContinue)) { return $false }
    $version = (& node --version) -replace '^v', ''
    return ([int]($version.Split('.')[0]) -ge 20)
}

function Wait-Url($url, $seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 3 | Out-Null
            return $true
        } catch {
            Start-Sleep -Seconds 2
        }
    }
    return $false
}

foreach ($path in @($be, $fe)) {
    if (-not (Test-Path $path)) { throw "Cartella non trovata: $path. I tre repository devono stare nella stessa cartella." }
}

Step "Programmi necessari"
Ensure-Package "Python.Python.3.12" { Has-Python }
Ensure-Package "OpenJS.NodeJS.LTS" { Has-Node }
Ensure-Package "Ollama.Ollama" { [bool](Get-Command ollama -ErrorAction SilentlyContinue) }

Step "Impostazioni di Ollama per la scheda video"
$settings = @{ OLLAMA_FLASH_ATTENTION = "1"; OLLAMA_KV_CACHE_TYPE = "q8_0"; OLLAMA_NUM_PARALLEL = "1" }
$changed = $false
foreach ($name in $settings.Keys) {
    if ([Environment]::GetEnvironmentVariable($name, "User") -ne $settings[$name]) {
        [Environment]::SetEnvironmentVariable($name, $settings[$name], "User")
        $changed = $true
    }
    Set-Item -Path "env:$name" -Value $settings[$name]
}
$running = Wait-Url "http://127.0.0.1:11434/api/version" 1
if ($changed -or -not $running) {
    Stop-Process -Name "ollama app", "ollama" -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    $app = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama app.exe"
    if (Test-Path $app) { Start-Process $app } else { Start-Process ollama -ArgumentList "serve" -WindowStyle Hidden }
    if (-not (Wait-Url "http://127.0.0.1:11434/api/version" 60)) { throw "Ollama non si avvia." }
}

Step "Modelli: $Model e qwen3-embedding:0.6b"
ollama pull $Model; Check "Download di $Model"
ollama pull qwen3-embedding:0.6b; Check "Download del modello di embedding"

$dbUrl = "sqlite:///" + ((Join-Path $radar "radar.db") -replace '\\', '/')
$embeddingUrl = "http://localhost:11434/v1"
$env:EMBEDDING_TIMEOUT = "120"

Step "Backend"
Push-Location $be
try {
    if (-not (Test-Path ".venv")) { py -3.12 -m venv .venv; Check "Ambiente del backend" }
    .venv\Scripts\python.exe -m pip install -q -e ".[dev]"; Check "Installazione del backend"
    $env:DATABASE_URL = $dbUrl
    $env:EMBEDDING_URL = $embeddingUrl
    .venv\Scripts\alembic.exe -c backend/domain/alembic.ini upgrade head; Check "Migrazioni del database"
    if (-not $SkipIngestion) {
        $ok = 0
        for ($i = $Days; $i -ge 1; $i--) {
            $day = (Get-Date).AddDays(-$i).ToString("yyyy-MM-dd")
            Write-Host "Raccolta da TED del $day…"
            .venv\Scripts\python.exe -m backend.ingestion.pipeline --date $day
            if ($LASTEXITCODE -eq 0) { $ok++ }
        }
        if ($ok -eq 0) {
            Write-Warning "Raccolta da TED non riuscita: carico 20 gare FITTIZIE, da non mostrare come dati reali."
            .venv\Scripts\python.exe -m backend.domain.seed; Check "Dati di prova"
        }
        .venv\Scripts\python.exe -m backend.ingestion.embeddings
        if ($LASTEXITCODE -ne 0) { Write-Warning "Vettori non calcolati: la ricerca per significato resta spenta." }
    }
} finally {
    Pop-Location
}

Step "Agente"
Push-Location $agentRoot
try {
    if (-not (Test-Path ".venv")) { py -3.12 -m venv .venv; Check "Ambiente dell'agente" }
    .venv\Scripts\python.exe -m pip install -q -c constraints.txt -e ".[dev]"; Check "Installazione dell'agente"
} finally {
    Pop-Location
}

Step "Frontend"
Push-Location $fe
try {
    npm install --no-audit --no-fund; Check "Installazione del frontend"
} finally {
    Pop-Location
}

Step "Avvio dei tre servizi in tre finestre"
$backendCommand = "Set-Location '$be'; `$env:DATABASE_URL = '$dbUrl'; `$env:EMBEDDING_URL = '$embeddingUrl'; `$env:EMBEDDING_TIMEOUT = '120'; .venv\Scripts\uvicorn.exe backend.api.main:app --host 127.0.0.1 --port 8000 --workers 1"
$agentCommand = "Set-Location '$agentRoot'; `$env:GARE_BACKEND_URL = 'http://127.0.0.1:8000'; .\scripts\avvia-assistente.ps1 -Model '$Model'"
$frontendCommand = "Set-Location '$fe'; `$env:VITE_USE_MOCKS = 'false'; `$env:VITE_API_BASE_URL = 'http://localhost:8000/api'; npm run dev"
foreach ($command in @($backendCommand, $agentCommand, $frontendCommand)) {
    Start-Process powershell -ArgumentList "-NoExit", "-ExecutionPolicy", "Bypass", "-Command", $command
    Start-Sleep -Seconds 3
}

if (Wait-Url "http://localhost:5173" 120) {
    Start-Process "http://localhost:5173/assistente"
    Write-Host ""
    Write-Host "Pronto. Quando la pastiglia sotto il titolo diventa verde si possono fare domande." -ForegroundColor Green
    Write-Host "Per vedere quanta parte del modello è sulla scheda video: ollama ps" -ForegroundColor DarkGray
} else {
    Write-Warning "Il frontend non risponde ancora: controllare la terza finestra."
}
