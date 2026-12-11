# Confere papéis, epoch e smoke MCP (POST initialize + tools/list) no hub.
#
#   powershell -ExecutionPolicy Bypass -File scripts\local-dual-doctor.ps1
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot 'local-dual-common.ps1')

if (-not (Test-Path $script:HubEnvFile)) {
    throw 'Falta .env.hub. Rode local-dual-init.ps1 e local-dual-up.ps1.'
}
if (-not (Test-Path $script:ReplicaConfig)) {
    throw 'Falta config da replica.'
}

$failed = $false

Write-Host '=== Hub (docker compose exec) ==='
try {
    Invoke-ComposeHub @('exec', '-T', 'zettel', 'python', '-m', 'zettel', 'doctor')
} catch {
    Write-Host "doctor hub falhou: $_"
    $failed = $true
}
try {
    Invoke-ComposeHub @('exec', '-T', 'zettel', 'python', '-m', 'zettel', 'db-sync')
} catch {
    Write-Host "db-sync hub falhou: $_"
    $failed = $true
}

Write-Host ''
Write-Host '=== Replica (CLI --config) ==='
$code = Invoke-ReplicaZettel @('doctor', '-c', $script:ReplicaConfig)
if ($code -ne 0) {
    Write-Host "doctor replica saiu com $code"
    $failed = $true
}
$code = Invoke-ReplicaZettel @('db-sync', '-c', $script:ReplicaConfig)
if ($code -ne 0) {
    Write-Host "db-sync replica saiu com $code"
    $failed = $true
}

Write-Host ''
Write-Host '=== Papel / epoch (comparacao) ==='
$hubEnv = Read-DotEnvFile $script:HubEnvFile
function Get-SyncEpoch([string]$Text) {
    if ($Text -match 'sync_epoch:\s*([0-9A-HJKMNP-TV-Z]{26})') {
        return $Matches[1]
    }
    return $null
}
$dbSyncArgs = (Get-ComposeHubArgs) + @('exec', '-T', 'zettel', 'python', '-m', 'zettel', 'db-sync')
$hubSyncOut = & docker @dbSyncArgs 2>&1 | Out-String
Set-ReplicaProcessEnv -ConfigPath $script:ReplicaConfig
$repSyncOut = & $script:VenvPython @('-m', 'zettel', 'db-sync', '-c', $script:ReplicaConfig) 2>&1 | Out-String
Write-Host $hubSyncOut
Write-Host $repSyncOut
$hubEpoch = Get-SyncEpoch $hubSyncOut
$repEpoch = Get-SyncEpoch $repSyncOut
if ($hubEpoch -and $repEpoch -and ($hubEpoch -eq $repEpoch)) {
    Write-Host "epoch igual: $hubEpoch"
} else {
    Write-Host "epoch divergente ou incompleto: hub=$hubEpoch replica=$repEpoch"
    $failed = $true
}

Write-Host ''
Write-Host '=== Smoke MCP no hub (POST initialize + tools/list) ==='
$mcpToken = $hubEnv['ZETTEL_MCP_TOKEN']
if (-not $mcpToken) {
    Write-Host 'ZETTEL_MCP_TOKEN ausente em .env.hub'
    $failed = $true
} else {
    $tokenFile = Join-Path $script:ReplicaRoot 'mcp-token.tmp'
    Set-Content -LiteralPath $tokenFile -Value $mcpToken -Encoding ascii -NoNewline
    & $script:VenvPython -c @"
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

token = Path(r'$tokenFile').read_text(encoding='utf-8').strip()
url = 'http://127.0.0.1:5000/mcp'
headers = {
    'Authorization': f'Bearer {token}',
    'Content-Type': 'application/json',
    'Accept': 'application/json, text/event-stream',
}

def post(method: str, params: dict) -> tuple[int, str]:
    body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}).encode()
    req = urllib.request.Request(url, data=body, headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode('utf-8', errors='replace')
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode('utf-8', errors='replace')

init_params = {
    'protocolVersion': '2024-11-05',
    'capabilities': {},
    'clientInfo': {'name': 'local-dual-doctor', 'version': '0.1'},
}
code, text = post('initialize', init_params)
print(f'initialize -> HTTP {code}')
print(text[:500])
if code != 200:
    sys.exit(1)
code2, text2 = post('tools/list', {})
print(f'tools/list -> HTTP {code2}')
print(text2[:800])
if code2 != 200:
    sys.exit(1)
if 'tools' not in text2 and 'result' not in text2:
    print('Resposta sem tools/result reconhecivel')
    sys.exit(1)
print('MCP smoke ok')
"@
    $mcpExit = $LASTEXITCODE
    Remove-Item -LiteralPath $tokenFile -Force -ErrorAction SilentlyContinue
    if ($mcpExit -ne 0) {
        Write-Host "MCP smoke falhou (exit $mcpExit)."
        $failed = $true
    }
}

Write-Host ''
if ($failed) {
    Write-Host 'doctor: FALHAS (veja acima).'
    exit 1
}
Write-Host 'doctor: OK'
exit 0
