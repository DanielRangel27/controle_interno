<#
.SYNOPSIS
    Configura a instalacao do Controle Interno na maquina de destino.

.DESCRIPTION
    Chamado pelo instalador (Inno Setup) apos copiar os arquivos. Cria um
    ambiente virtual local, instala as dependencias (offline, a partir dos
    wheels empacotados), gera o arquivo .env com os parametros escolhidos no
    assistente e com os padroes embutidos (deploy_defaults.env), aplica as
    migrations, coleta os arquivos estaticos e cria as tarefas agendadas de
    sincronizacao e de atualizacao automatica.

    Objetivo: instalacao quase zero-config. A URL do Supabase (backup), o
    repositorio Git e a URL de atualizacao vem embutidos no bundle
    (deploy_defaults.env). Supabase nao e mais hub de sincronizacao: o sync
    por minuto fica desligado por padrao; backup offline e opcional.

.PARAMETER InstallDir
    Pasta onde o programa foi instalado (ex.: C:\Program Files\ControleInterno).

.PARAMETER NodeId
    Identificador unico desta maquina (ex.: servidor-pgm, estacao-maria).

.PARAMETER NodeRole
    "server" ou "workstation".

.PARAMETER Remote
    URL do repositorio Git privado de backup/sincronizacao. Quando vazio, usa o
    valor de BACKUP_GIT_REMOTE do deploy_defaults.env, se houver.

.PARAMETER Bind
    Endereco:porta do Waitress (ex.: 127.0.0.1:8088 ou 0.0.0.0:8088).

.PARAMETER DbEngine
    "sqlite" (padrao) ou "postgres". Com "postgres" o .env aponta para um
    PostgreSQL local/Supabase usando os parametros DbHost/DbPort/DbName/etc.

.PARAMETER SupabaseUrl
    Connection string do Supabase para backup offline. Quando vazio, usa o valor
    de SUPABASE_DB_URL do deploy_defaults.env, se houver. O backup so sobe com
    SUPABASE_BACKUP_ENABLED=true; o sync legado fica desligado.

.PARAMETER DefaultsFile
    Caminho do arquivo de padroes embutido (padrao: InstallDir\deploy_defaults.env).

.PARAMETER ServiceName
    Nome do servico do Windows (padrao: ControleInterno). Usado para reiniciar
    apos atualizacoes.
#>
param(
    [Parameter(Mandatory = $true)][string]$InstallDir,
    [Parameter(Mandatory = $true)][string]$NodeId,
    [ValidateSet("server", "workstation")][string]$NodeRole = "workstation",
    [string]$Remote = "",
    [string]$Bind = "127.0.0.1:8088",
    [ValidateSet("sqlite", "postgres")][string]$DbEngine = "sqlite",
    [string]$DbHost = "127.0.0.1",
    [string]$DbPort = "5432",
    [string]$DbName = "controle_interno",
    [string]$DbUser = "postgres",
    [string]$DbPassword = "",
    [string]$DbSslMode = "prefer",
    [string]$SupabaseUrl = "",
    [string]$DefaultsFile = "",
    [string]$ServiceName = "ControleInterno"
)

$ErrorActionPreference = "Stop"

$appDir = Join-Path $InstallDir "app"
$venvDir = Join-Path $InstallDir ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$wheelsDir = Join-Path $InstallDir "vendor\wheels"
$requirements = Join-Path $InstallDir "requirements.txt"

if (-not $DefaultsFile) {
    $DefaultsFile = Join-Path $InstallDir "deploy_defaults.env"
}

function Read-DefaultsFile([string]$path) {
    $map = @{}
    if (Test-Path $path) {
        foreach ($raw in Get-Content -Path $path -Encoding UTF8) {
            $line = $raw.Trim()
            if (-not $line -or $line.StartsWith("#")) { continue }
            $idx = $line.IndexOf("=")
            if ($idx -lt 1) { continue }
            $key = $line.Substring(0, $idx).Trim()
            $val = $line.Substring($idx + 1).Trim()
            $map[$key] = $val
        }
    }
    return $map
}

function Get-Default([hashtable]$map, [string]$key, [string]$fallback) {
    if ($map.ContainsKey($key) -and $map[$key]) { return $map[$key] }
    return $fallback
}

$defaults = Read-DefaultsFile $DefaultsFile

# Escolher o Python base: embeddable empacotado, ou o do sistema.
# Preferir SEMPRE o embeddable: o Python da Microsoft Store nao roda como
# servico do Windows (SYSTEM) e deixa o NSSM em SERVICE_PAUSED.
$basePython = Join-Path $InstallDir "python\python.exe"
if (-not (Test-Path $basePython)) {
    Write-Warning "Python embeddable nao encontrado em $InstallDir\python. Usando o Python do sistema (pode falhar como servico)."
    $basePython = "python"
}

Write-Host "Criando ambiente virtual em $venvDir ..."
if (Test-Path $venvDir) {
    Remove-Item -Recurse -Force $venvDir
}
# Embeddable nao tem ensurepip/venv completo; virtualenv e o caminho suportado.
$created = $false
try {
    & $basePython -m virtualenv $venvDir
    if ($LASTEXITCODE -eq 0 -and (Test-Path $venvPython)) { $created = $true }
} catch {
    $created = $false
}
if (-not $created) {
    & $basePython -m venv $venvDir
}

Write-Host "Instalando dependencias (offline)..."
& $venvPython -m pip install --no-index --find-links $wheelsDir -r $requirements
if ($LASTEXITCODE -ne 0) {
    Write-Warning "Instalacao offline falhou; tentando baixar do PyPI..."
    & $venvPython -m pip install -r $requirements
    if ($LASTEXITCODE -ne 0) {
        throw "Falha ao instalar dependencias (offline e online)."
    }
}
# Resolver os valores efetivos: o que veio do assistente tem prioridade; o
# resto vem dos padroes embutidos (deploy_defaults.env).
$gitRemote = if ($Remote) { $Remote } else { Get-Default $defaults "BACKUP_GIT_REMOTE" "" }
$gitToken = Get-Default $defaults "BACKUP_GIT_TOKEN" ""
$gitTimeout = Get-Default $defaults "BACKUP_GIT_TIMEOUT_SECONDS" "60"
$supabaseUrl = if ($SupabaseUrl) { $SupabaseUrl } else { Get-Default $defaults "SUPABASE_DB_URL" "" }

# Legacy hub sync stays OFF on new installs (Supabase is backup-only now).
$legacySupabaseSync = Get-Default $defaults "SUPABASE_SYNC_ENABLED" "false"
$supabaseEnabled = "false"
$supabaseInterval = Get-Default $defaults "SUPABASE_SYNC_INTERVAL_SECONDS" "60"
$supabaseFallback = Get-Default $defaults "SUPABASE_SYNC_FALLBACK_GIT" "true"
$supabaseBackupEnabled = Get-Default $defaults "SUPABASE_BACKUP_ENABLED" "false"
$supabaseBackupRetention = Get-Default $defaults "SUPABASE_BACKUP_RETENTION" "30"

$updateEnabled = Get-Default $defaults "UPDATE_CHECK_ENABLED" "false"
$updateUrl = Get-Default $defaults "UPDATE_MANIFEST_URL" ""

# Gerar SECRET_KEY e montar o .env se ainda nao existir. Em atualizacoes o .env
# e preservado (NODE_ID, secrets, etc.), mas o motor de banco escolhido no
# assistente (DbEngine) e reaplicado — evita ficar preso em um Postgres local
# de uma instalacao anterior incompleta.
$envFile = Join-Path $appDir ".env"
if (-not (Test-Path $envFile)) {
    Write-Host "Gerando .env ..."
    $secret = & $venvPython -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"

    $allowed = if ($NodeRole -eq "server") { "*" } else { "localhost,127.0.0.1" }
    $syncEnabled = if ($gitRemote) { "true" } else { "false" }

    $lines = @(
        "DJANGO_SECRET_KEY=$secret",
        "DJANGO_DEBUG=false",
        "DJANGO_ALLOWED_HOSTS=$allowed",
        "DJANGO_CSRF_TRUSTED_ORIGINS=",
        "DB_ENGINE=$DbEngine"
    )

    if ($DbEngine -eq "postgres") {
        $lines += @(
            "DB_HOST=$DbHost",
            "DB_PORT=$DbPort",
            "DB_NAME=$DbName",
            "DB_USER=$DbUser",
            "DB_PASSWORD=$DbPassword",
            "DB_SSLMODE=$DbSslMode"
        )
    }

    $lines += @(
        "BACKUP_GIT_REMOTE=$gitRemote",
        "BACKUP_GIT_BRANCH=main",
        "BACKUP_GIT_TOKEN=$gitToken",
        "BACKUP_GIT_TIMEOUT_SECONDS=$gitTimeout",
        "SYNC_NODE_ID=$NodeId",
        "SYNC_NODE_ROLE=$NodeRole",
        "SYNC_ENABLED=$syncEnabled",
        "SYNC_INTERVAL_MINUTES=15",
        "SUPABASE_SYNC_ENABLED=$supabaseEnabled",
        "SUPABASE_DB_URL=$supabaseUrl",
        "SUPABASE_SYNC_INTERVAL_SECONDS=$supabaseInterval",
        "SUPABASE_SYNC_FALLBACK_GIT=$supabaseFallback",
        "SUPABASE_BACKUP_ENABLED=$supabaseBackupEnabled",
        "SUPABASE_BACKUP_RETENTION=$supabaseBackupRetention",
        "UPDATE_CHECK_ENABLED=$updateEnabled",
        "UPDATE_MANIFEST_URL=$updateUrl",
        "DJANGO_LOG_LEVEL=INFO"
    )
    Set-Content -Path $envFile -Value $lines -Encoding UTF8
}
else {
    Write-Host ".env ja existe: preservando secrets/NODE_ID; reaplicando DB_ENGINE=$DbEngine."
    $existing = Get-Content $envFile | Where-Object {
        $_ -notmatch '^(DB_ENGINE|DB_HOST|DB_PORT|DB_NAME|DB_USER|DB_PASSWORD|DB_SSLMODE)='
    }
    $rebuilt = @()
    $dbInserted = $false
    foreach ($line in $existing) {
        $rebuilt += $line
        if (-not $dbInserted -and $line -match '^DJANGO_CSRF_TRUSTED_ORIGINS=') {
            $rebuilt += "DB_ENGINE=$DbEngine"
            if ($DbEngine -eq "postgres") {
                $rebuilt += @(
                    "DB_HOST=$DbHost",
                    "DB_PORT=$DbPort",
                    "DB_NAME=$DbName",
                    "DB_USER=$DbUser",
                    "DB_PASSWORD=$DbPassword",
                    "DB_SSLMODE=$DbSslMode"
                )
            }
            $dbInserted = $true
        }
    }
    if (-not $dbInserted) {
        $rebuilt = @("DB_ENGINE=$DbEngine") + $rebuilt
    }
    Set-Content -Path $envFile -Value $rebuilt -Encoding UTF8
}

Push-Location $appDir
try {
    Write-Host "Aplicando migrations..."
    & $venvPython manage.py migrate --noinput

    Write-Host "Coletando arquivos estaticos..."
    & $venvPython manage.py collectstatic --noinput
}
finally {
    Pop-Location
}

# Registrar o bind escolhido para o launcher/instalador.
Set-Content -Path (Join-Path $InstallDir "bind.txt") -Value $Bind -Encoding ASCII

# ------------------------------------------------------------------------- #
# Tarefas agendadas (criadas aqui porque so o post_install conhece os padroes
# embutidos; o assistente do Inno permanece minimo).
# ------------------------------------------------------------------------- #
function New-SyncTask([string]$name, [string]$scriptFile, [string[]]$scheduleArgs) {
    # Wrappers .bat evitam falha do schtasks com espacos em "Program Files".
    $batName = [System.IO.Path]::GetFileNameWithoutExtension($scriptFile) + ".bat"
    $batPath = Join-Path $InstallDir $batName
    $batBody = @"
@echo off
powershell.exe -ExecutionPolicy Bypass -File "%~dp0$scriptFile" -InstallDir "%~dp0."
"@
    Set-Content -Path $batPath -Value $batBody -Encoding ASCII

    $minutes = 15
    if ($scheduleArgs -contains "/MO") {
        $moIdx = [array]::IndexOf($scheduleArgs, "/MO")
        if ($moIdx -ge 0 -and ($moIdx + 1) -lt $scheduleArgs.Count) {
            [void][int]::TryParse($scheduleArgs[$moIdx + 1], [ref]$minutes)
        }
    }
    if ($minutes -lt 1) { $minutes = 15 }

    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
    $action = New-ScheduledTaskAction -Execute $batPath
    $trigger = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(1)) `
        -RepetitionInterval (New-TimeSpan -Minutes $minutes) `
        -RepetitionDuration (New-TimeSpan -Days 3650)
    $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -RunLevel Highest -LogonType ServiceAccount
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    try {
        Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger `
            -Principal $principal -Settings $settings -Force | Out-Null
    } catch {
        Write-Warning "Nao foi possivel criar a tarefa agendada '$name': $_"
    }
}

if ($gitRemote) {
    Write-Host "Criando tarefa de sync Git (a cada 15 min)..."
    New-SyncTask "ControleInterno-Sync" "run_sync.ps1" @("/SC", "MINUTE", "/MO", "15")
}

# Do not create ControleInterno-SyncSupabase on new installs. Supabase is
# backup-only; schedule backup_supabase manually after operator approval.
if ($legacySupabaseSync -eq "true" -and $supabaseUrl) {
    Write-Warning (
        "SUPABASE_SYNC_ENABLED=true nos padroes foi ignorado: instalacoes novas " +
        "gravam SUPABASE_SYNC_ENABLED=false e nao criam a tarefa de 1 min " +
        "ControleInterno-SyncSupabase. Use backup_supabase apos OK."
    )
}

if ($updateEnabled -eq "true" -and $updateUrl) {
    Write-Host "Criando tarefa de verificacao de atualizacoes (diaria)..."
    New-SyncTask "ControleInterno-CheckUpdates" "run_check_updates.ps1" @("/SC", "DAILY", "/ST", "03:00")
}

Write-Host "Configuracao concluida." -ForegroundColor Green
