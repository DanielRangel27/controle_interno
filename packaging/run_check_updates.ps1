<#
.SYNOPSIS
    Verifica atualizacoes e, se houver, instala a nova versao silenciosamente.

.DESCRIPTION
    Alvo da tarefa agendada "ControleInterno-CheckUpdates" criada pelo
    instalador. Usa o Python do venv local para rodar "manage.py check_updates
    --download", que baixa e valida (SHA-256) o instalador. Se um instalador
    validado for retornado, executa-o em modo silencioso (upgrade no mesmo
    AppId, preservando .env e banco) e reinicia o servico do Windows.

    Sem rede ou sem atualizacao, o comando apenas registra e sai sem alterar
    nada. O .env NUNCA e sobrescrito (post_install.ps1 so cria se nao existir).

.PARAMETER InstallDir
    Pasta de instalacao (padrao: pasta pai deste script).

.PARAMETER ServiceName
    Nome do servico do Windows (padrao: ControleInterno).
#>
param(
    [string]$InstallDir = $PSScriptRoot,
    [string]$ServiceName = "ControleInterno"
)

$ErrorActionPreference = "Stop"

$venvPython = Join-Path $InstallDir ".venv\Scripts\python.exe"
$appDir = Join-Path $InstallDir "app"
$downloadDir = Join-Path $env:TEMP "ControleInternoUpdate"

Push-Location $appDir
try {
    $output = & $venvPython manage.py check_updates --download "$downloadDir" 2>&1
}
finally {
    Pop-Location
}

$output | ForEach-Object { Write-Host $_ }

$line = $output | Where-Object { $_ -match "^DOWNLOADED=" } | Select-Object -Last 1
if (-not $line) {
    Write-Host "Nenhuma atualizacao para instalar."
    exit 0
}

$installer = ($line -replace "^DOWNLOADED=", "").Trim()
if (-not (Test-Path $installer)) {
    Write-Warning "Instalador informado nao encontrado: $installer"
    exit 1
}

Write-Host "Instalando atualizacao a partir de $installer ..."
# Upgrade in-place: mesmo AppId, silencioso, sem reinicio automatico da maquina.
$proc = Start-Process -FilePath $installer `
    -ArgumentList "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/NOCANCEL" `
    -Wait -PassThru
if ($proc.ExitCode -ne 0) {
    Write-Warning "Instalador terminou com codigo $($proc.ExitCode)."
    exit $proc.ExitCode
}

Write-Host "Reiniciando o servico $ServiceName ..."
$nssm = Join-Path $InstallDir "nssm.exe"
if (Test-Path $nssm) {
    & $nssm restart $ServiceName | Out-Null
} else {
    Restart-Service -Name $ServiceName -ErrorAction SilentlyContinue
}

Remove-Item $installer -ErrorAction SilentlyContinue
Write-Host "Atualizacao concluida." -ForegroundColor Green
