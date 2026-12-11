# Sobe o hub Docker, faz bootstrap da replica e sobe o uvicorn :5001.
#
#   powershell -ExecutionPolicy Bypass -File scripts\local-dual-up.ps1
#
# Pre-requisitos: local-dual-init.ps1; stack compose normal parado; porta 5000/5001 livres.
param(
    [switch]$SkipBootstrap,
    [switch]$Rebuild
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot 'local-dual-common.ps1')

if (-not (Test-Path $script:HubEnvFile)) {
    throw 'Falta .env.hub. Rode scripts\local-dual-init.ps1 primeiro.'
}
if (-not (Test-Path $script:ReplicaConfig)) {
    throw 'Falta config da replica. Rode scripts\local-dual-init.ps1 primeiro.'
}
$chromaMarker = Join-Path $script:HubData 'chroma\chroma.sqlite3'
if (-not (Test-Path $chromaMarker)) {
    throw "Chroma do hub ausente ($chromaMarker). Rode scripts\local-dual-init.ps1."
}

Write-Host 'Garantindo que a replica (uvicorn) esta parada antes do bootstrap...'
Stop-ReplicaUvicorn

if (Test-PortListening -Port $script:HubPort) {
    # Pode ser o proprio hub dual ja no ar, ou o stack normal.
    Write-Host "Porta $($script:HubPort) em uso. Tentando seguir se for o hub dual..."
} else {
    Write-Host 'Subindo hub Docker...'
}

$upArgs = @('up', '-d')
if ($Rebuild) { $upArgs += '--build' }
Invoke-ComposeHub $upArgs
Wait-HubHealthy

if (-not $SkipBootstrap) {
    Write-Host 'Bootstrap da replica a partir do hub (db-sync --from-hub --config)...'
    $code = Invoke-ReplicaZettel @('db-sync', '--from-hub', '-c', $script:ReplicaConfig)
    if ($code -ne 0) {
        throw "db-sync --from-hub saiu com $code"
    }
} else {
    Write-Host 'SkipBootstrap: nao rodou db-sync --from-hub.'
}

if (Test-PortListening -Port $script:ReplicaPort) {
    throw "Porta $($script:ReplicaPort) ainda em uso. Rode local-dual-down.ps1 ou liberte a porta."
}

Write-Host "Subindo replica uvicorn em 127.0.0.1:$($script:ReplicaPort)..."
Set-ReplicaProcessEnv -ConfigPath $script:ReplicaConfig
$errLog = Join-Path $script:ReplicaRoot 'uvicorn.err.log'
# zettel.web:app chama create_app(); ZETTEL_CONFIG ja aponta para a replica
$proc = Start-Process -FilePath $script:VenvPython `
    -ArgumentList @(
        '-m', 'uvicorn', 'zettel.web:app'
        '--host', '127.0.0.1'
        '--port', "$($script:ReplicaPort)"
    ) `
    -WorkingDirectory $script:RepoRoot `
    -RedirectStandardOutput $script:ReplicaLog `
    -RedirectStandardError $errLog `
    -PassThru `
    -WindowStyle Hidden
Set-Content -LiteralPath $script:ReplicaPidFile -Value $proc.Id -Encoding ascii

$deadline = (Get-Date).AddSeconds(60)
$ready = $false
while ((Get-Date) -lt $deadline) {
    if ($proc.HasExited) {
        throw "uvicorn da replica saiu cedo. Veja $($script:ReplicaLog)"
    }
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$($script:ReplicaPort)/login" -UseBasicParsing -TimeoutSec 2
        if ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 500) {
            $ready = $true
            break
        }
    } catch {
        Start-Sleep -Seconds 1
    }
}
if (-not $ready) {
    throw "Timeout aguardando replica em :$($script:ReplicaPort). Veja $($script:ReplicaLog)"
}

Write-Host ''
Write-Host 'Stack dual no ar.'
Write-Host "  Hub:     http://localhost:$($script:HubPort)   (MCP http://localhost:$($script:HubPort)/mcp)"
Write-Host "  Replica: http://127.0.0.1:$($script:ReplicaPort)"
Write-Host '  Use hostnames distintos no browser para nao misturar cookies.'
Write-Host '  Proximo: scripts\local-dual-doctor.ps1'
