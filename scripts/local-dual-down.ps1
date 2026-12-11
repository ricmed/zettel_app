# Para a replica (uvicorn) e o hub Docker do stack dual.
#
#   powershell -ExecutionPolicy Bypass -File scripts\local-dual-down.ps1
#
# Nao apaga .local-instances/ nem .env.hub.
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot 'local-dual-common.ps1')

Stop-ReplicaUvicorn

if (Test-Path $script:HubEnvFile) {
    Write-Host 'Derrubando hub Docker (projeto zettel-hub-local)...'
    try {
        Invoke-ComposeHub @('down')
    } catch {
        Write-Host "Aviso: compose down falhou: $_"
    }
} else {
    Write-Host 'Sem .env.hub; tentando docker compose -p zettel-hub-local down...'
    & docker compose -p zettel-hub-local -f docker-compose.yml -f docker-compose.hub-local.yml down 2>$null
}

Write-Host 'Stack dual parado. Dados em .local-instances/ permanecem.'
