<#
.SYNOPSIS
    Executa uma passada de sincronizacao usando o ambiente instalado.

.DESCRIPTION
    Alvo da tarefa agendada criada pelo instalador. Usa o Python do venv
    local e roda "manage.py sync_git" na pasta do app.

.PARAMETER InstallDir
    Pasta de instalacao (padrao: pasta pai deste script).
#>
param(
    [string]$InstallDir = $PSScriptRoot
)

$ErrorActionPreference = "Stop"

$venvPython = Join-Path $InstallDir ".venv\Scripts\python.exe"
$appDir = Join-Path $InstallDir "app"

Push-Location $appDir
try {
    & $venvPython manage.py sync_git
}
finally {
    Pop-Location
}
