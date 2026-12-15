param(
    [string]$Model = "qwen3.5:4b",
    [int]$NumCtx = 16384,
    [int]$Port = 8100
)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$agent = Join-Path $root ".venv\Scripts\gare-agent.exe"

if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    throw "Ollama non è installato o non è nel PATH."
}
if (-not (Test-Path $agent)) {
    throw "Ambiente virtuale non trovato: eseguire prima l'installazione descritta nel README."
}

$recommended = @{ OLLAMA_FLASH_ATTENTION = "1"; OLLAMA_KV_CACHE_TYPE = "q8_0"; OLLAMA_NUM_PARALLEL = "1" }
foreach ($name in $recommended.Keys) {
    $value = [Environment]::GetEnvironmentVariable($name, "User")
    if ($value -ne $recommended[$name]) {
        Write-Warning "$name non è impostata a $($recommended[$name]): vedere docs/MODELLI_LOCALI.md, punto 3."
    }
}

$installed = (ollama list) -match ("^" + [regex]::Escape($Model) + "(:latest)?\s")
if (-not $installed) {
    Write-Host "Scarico il modello $Model…" -ForegroundColor Cyan
    ollama pull $Model
    if ($LASTEXITCODE -ne 0) { throw "Download non riuscito: $Model" }
}

$env:GARE_OLLAMA_THINK = "false"
$env:GARE_OLLAMA_KEEP_ALIVE = "-1"
$env:GARE_OLLAMA_NUM_CTX = "$NumCtx"
$env:GARE_OLLAMA_WARM_UP = "true"

Write-Host "Modello ollama:$Model · contesto $NumCtx token · ragionamento spento" -ForegroundColor Cyan
Write-Host "Quando il frontend mostra la pastiglia verde, 'ollama ps' dice quanta parte del modello è sulla GPU." -ForegroundColor DarkGray

Push-Location $root
try {
    & $agent serve --model "ollama:$Model" --port $Port
}
finally {
    Pop-Location
}
