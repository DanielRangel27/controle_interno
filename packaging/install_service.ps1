<#
.SYNOPSIS
    Registra o Controle Interno como servico do Windows (via NSSM).

.DESCRIPTION
    Cria/atualiza um servico que sobe o Waitress no boot, servindo o app em
    localhost (estacao) ou em toda a rede (servidor). Usa o nssm.exe
    empacotado ao lado deste script.

.PARAMETER InstallDir
    Pasta de instalacao (ex.: C:\Program Files\ControleInterno).

.PARAMETER Bind
    Endereco:porta do Waitress (ex.: 127.0.0.1:8088).

.PARAMETER ServiceName
    Nome do servico do Windows (padrao: ControleInterno).
#>
param(
    [Parameter(Mandatory = $true)][string]$InstallDir,
    [string]$Bind = "127.0.0.1:8088",
    [string]$ServiceName = "ControleInterno"
)

$ErrorActionPreference = "Stop"

$nssm = Join-Path $InstallDir "nssm.exe"
if (-not (Test-Path $nssm)) {
    throw "nssm.exe nao encontrado em $InstallDir. Baixe em https://nssm.cc/ e reinstale."
}

$appDir = Join-Path $InstallDir "app"
$venvPython = Join-Path $InstallDir ".venv\Scripts\python.exe"
$logDir = Join-Path $InstallDir "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# Remover instalacao anterior do servico, se existir.
# nssm escreve em stderr quando o servico ainda nao existe; nao tratar como erro fatal.
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& $nssm stop $ServiceName 2>$null | Out-Null
& $nssm remove $ServiceName confirm 2>$null | Out-Null
$ErrorActionPreference = $prevEap
$global:LASTEXITCODE = 0

Write-Host "Registrando servico '$ServiceName' (bind $Bind)..."
& $nssm install $ServiceName $venvPython "-m" "waitress" "--listen=$Bind" "controle_interno.wsgi:application"
& $nssm set $ServiceName AppDirectory $appDir
& $nssm set $ServiceName DisplayName "Controle Interno PGM"
& $nssm set $ServiceName Description "Servidor local do Controle Interno de Processos."
& $nssm set $ServiceName Start SERVICE_AUTO_START
& $nssm set $ServiceName AppStdout (Join-Path $logDir "service-out.log")
& $nssm set $ServiceName AppStderr (Join-Path $logDir "service-err.log")
& $nssm set $ServiceName AppRotateFiles 1
& $nssm set $ServiceName AppRotateBytes 5242880

Write-Host "Iniciando servico..."
& $nssm start $ServiceName

Write-Host "Servico '$ServiceName' instalado e iniciado." -ForegroundColor Green
