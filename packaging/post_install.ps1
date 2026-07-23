<#
.SYNOPSIS
    Configura a instalacao do Controle Interno na maquina de destino.

.DESCRIPTION
    Chamado pelo instalador (Inno Setup) apos copiar os arquivos. Cria um
    ambiente virtual local, instala as dependencias (offline, a partir dos
    wheels empacotados), gera o arquivo .env com os parametros escolhidos no
    assistente, aplica as migrations e coleta os arquivos estaticos.

.PARAMETER InstallDir
    Pasta onde o programa foi instalado (ex.: C:\Program Files\ControleInterno).

.PARAMETER NodeId
    Identificador unico desta maquina (ex.: servidor-pgm, estacao-maria).

.PARAMETER NodeRole
    "server" ou "workstation".

.PARAMETER Remote
    URL do repositorio Git privado de backup/sincronizacao.

.PARAMETER Bind
    Endereco:porta do Waitress (ex.: 127.0.0.1:8088 ou 0.0.0.0:8088).

.PARAMETER DbEngine
    "sqlite" (padrao) ou "postgres". Com "postgres" o .env aponta para um
    PostgreSQL local/Supabase usando os parametros DbHost/DbPort/DbName/etc.

.PARAMETER SupabaseUrl
    Connection string do Supabase para o sync do hub (opcional). Quando
    informada, habilita SUPABASE_SYNC no .env.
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
    [string]$SupabaseUrl = ""
)

$ErrorActionPreference = "Stop"

$appDir = Join-Path $InstallDir "app"
$venvDir = Join-Path $InstallDir ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$wheelsDir = Join-Path $InstallDir "vendor\wheels"
$requirements = Join-Path $InstallDir "requirements.txt"

# Escolher o Python base: embeddable empacotado, ou o do sistema.
$basePython = Join-Path $InstallDir "python\python.exe"
if (-not (Test-Path $basePython)) {
    $basePython = "python"
}

Write-Host "Criando ambiente virtual em $venvDir ..."
& $basePython -m venv $venvDir

Write-Host "Instalando dependencias (offline)..."
& $venvPython -m pip install --no-index --find-links $wheelsDir -r $requirements

# Gerar SECRET_KEY e montar o .env se ainda nao existir.
$envFile = Join-Path $appDir ".env"
if (-not (Test-Path $envFile)) {
    Write-Host "Gerando .env ..."
    $secret = & $venvPython -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"

    $allowed = if ($NodeRole -eq "server") { "*" } else { "localhost,127.0.0.1" }
    $syncEnabled = if ($Remote) { "true" } else { "false" }
    $supabaseEnabled = if ($SupabaseUrl) { "true" } else { "false" }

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
        "BACKUP_GIT_REMOTE=$Remote",
        "BACKUP_GIT_BRANCH=main",
        "SYNC_NODE_ID=$NodeId",
        "SYNC_NODE_ROLE=$NodeRole",
        "SYNC_ENABLED=$syncEnabled",
        "SYNC_INTERVAL_MINUTES=15",
        "SUPABASE_SYNC_ENABLED=$supabaseEnabled",
        "SUPABASE_DB_URL=$SupabaseUrl",
        "SUPABASE_SYNC_INTERVAL_SECONDS=60",
        "SUPABASE_SYNC_FALLBACK_GIT=true",
        "DJANGO_LOG_LEVEL=INFO"
    )
    Set-Content -Path $envFile -Value $lines -Encoding UTF8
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

# Registrar o intervalo de sync escolhido para o instalador criar a tarefa.
Set-Content -Path (Join-Path $InstallDir "bind.txt") -Value $Bind -Encoding ASCII

Write-Host "Configuracao concluida." -ForegroundColor Green
