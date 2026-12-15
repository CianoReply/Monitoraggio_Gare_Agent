param(
    [Parameter(Mandatory = $true)][string[]]$Models,
    [int]$Limit = 0
)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    throw "Ollama non è installato o non è nel PATH."
}
if (-not (Test-Path $python)) {
    throw "Ambiente virtuale non trovato: eseguire prima l'installazione descritta nel README."
}

$env:GARE_OLLAMA_THINK = "false"
$env:GARE_OLLAMA_KEEP_ALIVE = "10m"

$arguments = @("-m", "evals.run")
foreach ($model in $Models) {
    Write-Host "== $model" -ForegroundColor Cyan
    ollama pull $model
    if ($LASTEXITCODE -ne 0) { throw "Download non riuscito: $model" }
    ollama run $model "Rispondi solo: pronto." | Out-Null
    $arguments += @("--model", "ollama:$model")
}
if ($Limit -gt 0) { $arguments += @("--limit", "$Limit") }

Push-Location $root
try {
    & $python @arguments
}
finally {
    Pop-Location
}
