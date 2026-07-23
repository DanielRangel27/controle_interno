<#
.SYNOPSIS
    Executa uma passada de sincronizacao com o hub Supabase.

.DESCRIPTION
    Alvo da tarefa agendada criada pelo instalador quando o modo avancado
    (PostgreSQL + Supabase) e escolhido. Usa o Python do venv local e roda
    "manage.py sync_supabase" na pasta do app. Se o Supabase estiver
    indisponivel e SUPABASE_SYNC_FALLBACK_GIT=true, o comando cai no sync_git.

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
    & $venvPython manage.py sync_supabase
}
finally {
    Pop-Location
}
