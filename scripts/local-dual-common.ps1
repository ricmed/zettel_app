# Funcoes compartilhadas pelos scripts local-dual-*.ps1.
# Dot-source a partir da raiz do repo (cada script faz Set-Location).

$ErrorActionPreference = 'Stop'

$script:RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$script:HubData = Join-Path $script:RepoRoot '.local-instances\hub\data'
$script:HubVault = Join-Path $script:RepoRoot '.local-instances\hub\vault'
$script:ReplicaRoot = Join-Path $script:RepoRoot '.local-instances\replica'
$script:ReplicaConfig = Join-Path $script:ReplicaRoot 'config\config.yaml'
$script:ReplicaEnv = Join-Path $script:ReplicaRoot '.env'
$script:ReplicaPidFile = Join-Path $script:ReplicaRoot 'uvicorn.pid'
$script:ReplicaLog = Join-Path $script:ReplicaRoot 'uvicorn.log'
$script:HubEnvFile = Join-Path $script:RepoRoot '.env.hub'
$script:RootEnvFile = Join-Path $script:RepoRoot '.env'
$script:VenvPython = Join-Path $script:RepoRoot '.venv\Scripts\python.exe'
$script:HubPort = 5000
$script:ReplicaPort = 5001

function Get-ComposeHubArgs {
    @(
        'compose'
        '--env-file', $script:HubEnvFile
        '-f', 'docker-compose.yml'
        '-f', 'docker-compose.hub-local.yml'
        '-p', 'zettel-hub-local'
    )
}

function Invoke-ComposeHub {
    param([Parameter(Mandatory)][string[]]$ComposeArgs)
    $all = (Get-ComposeHubArgs) + $ComposeArgs
    & docker @all
    if ($LASTEXITCODE -ne 0) {
        throw "docker $($all -join ' ') saiu com $LASTEXITCODE"
    }
}

function Test-PortListening {
    param([int]$Port)
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    return [bool]$conn
}

function Read-DotEnvFile {
    param([string]$Path)
    $map = @{}
    if (-not (Test-Path $Path)) { return $map }
    foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $trim = $line.Trim()
        if (-not $trim -or $trim.StartsWith('#')) { continue }
        $eq = $trim.IndexOf('=')
        if ($eq -lt 1) { continue }
        $key = $trim.Substring(0, $eq).Trim()
        $val = $trim.Substring($eq + 1).Trim()
        if (
            ($val.StartsWith('"') -and $val.EndsWith('"')) -or
            ($val.StartsWith("'") -and $val.EndsWith("'"))
        ) {
            $val = $val.Substring(1, $val.Length - 2)
        }
        $map[$key] = $val
    }
    return $map
}

function Write-DotEnvFile {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][hashtable]$Values,
        [string[]]$KeyOrder = @()
    )
    $dir = Split-Path -Parent $Path
    if ($dir -and -not (Test-Path $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    $keys = @()
    foreach ($k in $KeyOrder) {
        if ($Values.ContainsKey($k)) { $keys += $k }
    }
    foreach ($k in ($Values.Keys | Sort-Object)) {
        if ($keys -notcontains $k) { $keys += $k }
    }
    $lines = @(
        '# Gerado por scripts/local-dual-init.ps1. Nao commit.'
        '# Tokens deste arquivo sao do stack dual local, nao os da VPS.'
        ''
    )
    foreach ($k in $keys) {
        $lines += "$k=$($Values[$k])"
    }
    $utf8 = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllLines($Path, $lines, $utf8)
}

function New-SecretToken {
    & $script:VenvPython -c "import secrets; print(secrets.token_urlsafe(32))"
    if ($LASTEXITCODE -ne 0) { throw 'Falha ao gerar token.' }
}

function Stop-ReplicaUvicorn {
    if (Test-Path $script:ReplicaPidFile) {
        $raw = (Get-Content -LiteralPath $script:ReplicaPidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($raw -match '^\d+$') {
            $procId = [int]$raw
            $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
            if ($proc) {
                Write-Host "Parando uvicorn da replica (PID $procId)..."
                & taskkill /PID $procId /T /F 2>$null | Out-Null
            }
        }
        Remove-Item -LiteralPath $script:ReplicaPidFile -Force -ErrorAction SilentlyContinue
    }
    # Sobras na porta 5001
    $left = Get-NetTCPConnection -LocalPort $script:ReplicaPort -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($owning in $left) {
        if ($owning -and $owning -gt 0) {
            Write-Host "Liberando porta $($script:ReplicaPort) (PID $owning)..."
            & taskkill /PID $owning /T /F 2>$null | Out-Null
        }
    }
}

function Wait-HubHealthy {
    param([int]$TimeoutSeconds = 180)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    Write-Host "Aguardando hub healthy em 127.0.0.1:$($script:HubPort)..."
    while ((Get-Date) -lt $deadline) {
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$($script:HubPort)/login" -UseBasicParsing -TimeoutSec 3
            if ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 500) {
                Write-Host 'Hub respondeu /login.'
                return
            }
        } catch {
            Start-Sleep -Seconds 2
            continue
        }
        Start-Sleep -Seconds 2
    }
    throw "Timeout: hub nao ficou saudavel em ${TimeoutSeconds}s."
}

function Clear-ZettelProcessEnv {
    # Variaveis ja no processo vencem o .env da instancia (load_dotenv override=False).
    @(
        'ZETTEL_CONFIG'
        'ZETTEL_SYNC_ROLE'
        'ZETTEL_SYNC_UPSTREAM_URL'
        'ZETTEL_SYNC_CARRY_NOTE_BODIES'
        'ZETTEL_SYNC_INTERVAL_SECONDS'
        'ZETTEL_SYNC_TOKEN'
        'ZETTEL_MCP_TOKEN'
        'SESSION_SECRET'
        'ZETTEL_CLOUDSYNC_EXTENSION'
        'ZETTEL_PUBLISH_PORT'
    ) | ForEach-Object {
        Remove-Item -Path "Env:$_" -ErrorAction SilentlyContinue
    }
}

function Set-ReplicaProcessEnv {
    # db-sync importa zettel.web.security; o __init__ do pacote web chama
    # create_app() e load_config(ZETTEL_CONFIG ou default). Sem ZETTEL_CONFIG e
    # sem o token da replica no ambiente, o bootstrap usa o .env da raiz (VPS).
    param([Parameter(Mandatory)][string]$ConfigPath)
    Clear-ZettelProcessEnv
    # Config em .../replica/config/config.yaml -> raiz da instancia = .../replica
    $instanceRoot = Split-Path (Split-Path $ConfigPath -Parent) -Parent
    $envFile = Join-Path $instanceRoot '.env'
    $map = Read-DotEnvFile $envFile
    foreach ($k in @(
            'ZETTEL_SYNC_ROLE'
            'ZETTEL_SYNC_UPSTREAM_URL'
            'ZETTEL_SYNC_CARRY_NOTE_BODIES'
            'ZETTEL_SYNC_INTERVAL_SECONDS'
            'ZETTEL_SYNC_TOKEN'
            'ZETTEL_MCP_TOKEN'
            'SESSION_SECRET'
            'OPENAI_API_KEY'
            'GOOGLE_API_KEY'
            'GEMINI_API_KEY'
            'ANTHROPIC_API_KEY'
            'DEEPSEEK_API_KEY'
        )) {
        if ($map.ContainsKey($k) -and $map[$k]) {
            Set-Item -Path "Env:$k" -Value $map[$k]
        }
    }
    $env:ZETTEL_CONFIG = $ConfigPath
}

function Invoke-ReplicaZettel {
    param([Parameter(Mandatory)][string[]]$ZettelArgs)
    Set-ReplicaProcessEnv -ConfigPath $script:ReplicaConfig
    $all = @('-m', 'zettel') + $ZettelArgs
    # INFO no stderr vira NativeCommandError com $ErrorActionPreference=Stop.
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $script:VenvPython @all 2>&1 | ForEach-Object { Write-Host $_ }
    $code = [int]$LASTEXITCODE
    $ErrorActionPreference = $prev
    return $code
}
