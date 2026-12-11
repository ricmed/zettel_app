# Prepara o stack dual local: pastas, .env.hub, config/.env da replica e init do hub.
#
#   powershell -ExecutionPolicy Bypass -File scripts\local-dual-init.ps1
#
# Idempotente para pastas. Regenera tokens do dual se .env.hub ainda nao existir;
# se .env.hub ja existir, reutiliza os tokens (nao sobrescreve sem -Force).
param(
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot 'local-dual-common.ps1')

if (-not (Test-Path $script:VenvPython)) {
    throw "Falta $($script:VenvPython). Rode scripts\setup.ps1 antes."
}
if (-not (Test-Path $script:RootEnvFile)) {
    throw 'Falta .env na raiz. Copie de .env.example e preencha as chaves (GOOGLE_API_KEY).'
}
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'docker nao esta no PATH.'
}

$rootEnv = Read-DotEnvFile $script:RootEnvFile
if (-not $rootEnv['GOOGLE_API_KEY'] -and -not $rootEnv['GEMINI_API_KEY']) {
    throw 'GOOGLE_API_KEY (ou GEMINI_API_KEY) ausente no .env. O hub precisa dela para criar o Chroma no init.'
}

Write-Host 'Criando pastas .local-instances/...'
@(
    $script:HubData
    $script:HubVault
    (Join-Path $script:ReplicaRoot 'data')
    (Join-Path $script:ReplicaRoot 'vault')
    (Join-Path $script:ReplicaRoot 'config')
    (Join-Path $script:ReplicaRoot 'data\inbox')
    (Join-Path $script:ReplicaRoot 'data\cache')
) | ForEach-Object {
    New-Item -ItemType Directory -Path $_ -Force | Out-Null
}

$apiKeys = @(
    'OPENAI_API_KEY'
    'GOOGLE_API_KEY'
    'GEMINI_API_KEY'
    'ANTHROPIC_API_KEY'
    'DEEPSEEK_API_KEY'
    'OPENROUTER_API_KEY'
    'CHROMA_OPENAI_API_KEY'
    'TYPESAFE_API_KEY'
    'GOOGLE_BOOKS_API_KEY'
)

if ((Test-Path $script:HubEnvFile) -and -not $Force) {
    Write-Host ".env.hub ja existe; reutilizando tokens (-Force para regenerar)."
    $hubEnv = Read-DotEnvFile $script:HubEnvFile
    $syncToken = $hubEnv['ZETTEL_SYNC_TOKEN']
    $hubSession = $hubEnv['SESSION_SECRET']
    $hubMcp = $hubEnv['ZETTEL_MCP_TOKEN']
    if (-not $syncToken -or -not $hubSession -or -not $hubMcp) {
        throw '.env.hub incompleto. Rode com -Force para regenerar.'
    }
} else {
    Write-Host 'Gerando tokens do stack dual (nao reutiliza os da VPS)...'
    $syncToken = (New-SecretToken).Trim()
    $hubSession = (New-SecretToken).Trim()
    $hubMcp = (New-SecretToken).Trim()
}

$hubValues = @{
    TORCH_EXTRA                   = 'cpu'
    ZETTEL_PUBLISH_PORT           = '5000'
    ZETTEL_SYNC_ROLE              = 'hub'
    ZETTEL_SYNC_UPSTREAM_URL      = ''
    ZETTEL_SYNC_CARRY_NOTE_BODIES = 'true'
    ZETTEL_SYNC_INTERVAL_SECONDS  = ''
    ZETTEL_SYNC_TOKEN             = $syncToken
    SESSION_SECRET                = $hubSession
    ZETTEL_MCP_TOKEN              = $hubMcp
}
foreach ($k in $apiKeys) {
    if ($rootEnv.ContainsKey($k) -and $rootEnv[$k]) {
        $hubValues[$k] = $rootEnv[$k]
    }
}
$hubKeyOrder = @(
    'TORCH_EXTRA'
    'ZETTEL_PUBLISH_PORT'
    'ZETTEL_SYNC_ROLE'
    'ZETTEL_SYNC_UPSTREAM_URL'
    'ZETTEL_SYNC_CARRY_NOTE_BODIES'
    'ZETTEL_SYNC_INTERVAL_SECONDS'
    'ZETTEL_SYNC_TOKEN'
    'SESSION_SECRET'
    'ZETTEL_MCP_TOKEN'
) + $apiKeys
Write-DotEnvFile -Path $script:HubEnvFile -Values $hubValues -KeyOrder $hubKeyOrder
Write-Host "Gravado $($script:HubEnvFile)"

$replicaSession = (New-SecretToken).Trim()
$replicaMcp = (New-SecretToken).Trim()
if ((Test-Path $script:ReplicaEnv) -and -not $Force) {
    $existingReplica = Read-DotEnvFile $script:ReplicaEnv
    if ($existingReplica['SESSION_SECRET']) { $replicaSession = $existingReplica['SESSION_SECRET'] }
    if ($existingReplica['ZETTEL_MCP_TOKEN']) { $replicaMcp = $existingReplica['ZETTEL_MCP_TOKEN'] }
}

$replicaValues = @{
    ZETTEL_SYNC_ROLE              = 'replica'
    ZETTEL_SYNC_UPSTREAM_URL      = "http://127.0.0.1:$($script:HubPort)"
    ZETTEL_SYNC_CARRY_NOTE_BODIES = 'true'
    ZETTEL_SYNC_INTERVAL_SECONDS  = '5'
    ZETTEL_SYNC_TOKEN             = $syncToken
    SESSION_SECRET                = $replicaSession
    ZETTEL_MCP_TOKEN              = $replicaMcp
}
foreach ($k in $apiKeys) {
    if ($rootEnv.ContainsKey($k) -and $rootEnv[$k]) {
        $replicaValues[$k] = $rootEnv[$k]
    }
}
$replicaKeyOrder = @(
    'ZETTEL_SYNC_ROLE'
    'ZETTEL_SYNC_UPSTREAM_URL'
    'ZETTEL_SYNC_CARRY_NOTE_BODIES'
    'ZETTEL_SYNC_INTERVAL_SECONDS'
    'ZETTEL_SYNC_TOKEN'
    'SESSION_SECRET'
    'ZETTEL_MCP_TOKEN'
) + $apiKeys
Write-DotEnvFile -Path $script:ReplicaEnv -Values $replicaValues -KeyOrder $replicaKeyOrder
Write-Host "Gravado $($script:ReplicaEnv)"

Write-Host 'Gerando config da replica (paths de prompts/taxonomia absolutos ao repo)...'
& $script:VenvPython -c @"
from pathlib import Path
import yaml

repo = Path(r'$($script:RepoRoot)').resolve()
src = repo / 'config' / 'config.yaml'
dst = Path(r'$($script:ReplicaConfig)')
data = yaml.safe_load(src.read_text(encoding='utf-8'))
# data/vault/cache relativos a raiz da instancia (.local-instances/replica)
data['vault_path'] = './vault'
data['inbox_path'] = './data/inbox'
data['chroma_path'] = './data/chroma'
data['state_db_path'] = './data/state.db'
data['cache_path'] = './data/cache'
# Assets compartilhados do working tree (posix evita escapes de \\ no YAML)
data['prompts_path'] = (repo / 'prompts').as_posix()
data.setdefault('domain', {})['examples_path'] = (
    repo / 'config' / 'domain_examples.yaml'
).as_posix()
data.setdefault('gardener', {})['topics_path'] = (
    repo / 'config' / 'moc_topics.yaml'
).as_posix()
data.setdefault('retrieval', {}).setdefault('article', {})['personalities_path'] = (
    repo / 'config' / 'personalities.yaml'
).as_posix()
data.setdefault('library', {})['rating_path'] = (
    repo / 'config' / 'library.yaml'
).as_posix()
# Papel no YAML; o .env da replica sobrescreve de qualquer forma
data.setdefault('sync', {})
data['sync']['role'] = 'replica'
data['sync']['upstream_url'] = 'http://127.0.0.1:5000'
data['sync']['carry_note_bodies'] = True
data['sync']['interval_seconds'] = 5
dst.parent.mkdir(parents=True, exist_ok=True)
dst.write_text(
    yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False),
    encoding='utf-8',
    newline='\n',
)
print(dst)
"@
if ($LASTEXITCODE -ne 0) { throw 'Falha ao gerar config da replica.' }

Write-Host 'Build da imagem do hub (cpu)...'
Invoke-ComposeHub @('build')

$chromaMarker = Join-Path $script:HubData 'chroma\chroma.sqlite3'
$alreadyInited = Test-Path $chromaMarker
if ($alreadyInited -and -not $Force) {
    Write-Host 'Chroma do hub ja existe; pulando init (-Force para reinicializar).'
} else {
    if ($Force -and $alreadyInited) {
        Write-Host 'Force: rode zettel init --reset no hub se precisar apagar o estado.'
    }
    Write-Host 'Rodando zettel init no hub...'
    Invoke-ComposeHub @('run', '--rm', 'zettel', 'python', '-m', 'zettel', 'init')
}

if (-not (Test-Path $chromaMarker)) {
    throw @"
Chroma ausente em $chromaMarker apos init.
Confira GOOGLE_API_KEY no .env.hub. Sem embedding o init nao cria o indice e o bootstrap responde 409.
"@
}

Write-Host ''
Write-Host 'Init ok. Proximo: scripts\local-dual-up.ps1'
Write-Host "  Hub UI:     http://localhost:$($script:HubPort)  (MCP /mcp)"
Write-Host "  Replica UI: http://127.0.0.1:$($script:ReplicaPort)"
Write-Host "  MCP token (hub): veja ZETTEL_MCP_TOKEN em .env.hub"
