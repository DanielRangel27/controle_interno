<#
.SYNOPSIS
    Monta a pasta distribuivel do Controle Interno para gerar o instalador.

.DESCRIPTION
    Executado UMA vez na maquina de build (com internet). Copia o app,
    baixa as dependencias como wheels para instalacao offline nas maquinas
    de destino e reune os scripts de instalacao. O resultado (pasta
    "packaging\dist\ControleInterno") e o que o Inno Setup empacota.

.PARAMETER ProjectRoot
    Raiz do projeto (padrao: pasta pai deste script).

.PARAMETER OutputDir
    Pasta de saida (padrao: packaging\dist\ControleInterno).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File packaging\prepare_bundle.ps1
#>
param(
    [string]$ProjectRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$OutputDir = (Join-Path $PSScriptRoot "dist\ControleInterno")
)

$ErrorActionPreference = "Stop"

Write-Host "== Preparando bundle do Controle Interno ==" -ForegroundColor Cyan
Write-Host "Projeto: $ProjectRoot"
Write-Host "Saida:   $OutputDir"

# Diretorios de trabalho.
$appDir = Join-Path $OutputDir "app"
$wheelsDir = Join-Path $OutputDir "vendor\wheels"

if (Test-Path $OutputDir) {
    Write-Host "Limpando saida anterior..."
    Remove-Item -Recurse -Force $OutputDir
}
New-Item -ItemType Directory -Force -Path $appDir | Out-Null
New-Item -ItemType Directory -Force -Path $wheelsDir | Out-Null

# 1. Copiar o codigo da aplicacao, excluindo artefatos locais.
Write-Host "Copiando aplicacao..."
$exclude = @(
    ".git", ".venv", "_backup_repo", "backups_local",
    "staticfiles", "db.sqlite3", ".sync_state.json",
    ".supabase_sync_state.json",
    ".backup_auto_last_run", "packaging", "__pycache__"
)
robocopy $ProjectRoot $appDir /E /XD @($exclude | ForEach-Object { Join-Path $ProjectRoot $_ }) /XF "db.sqlite3" ".env" /NFL /NDL /NJH /NJS | Out-Null

# 2. Baixar dependencias como wheels (instalacao offline no destino).
Write-Host "Baixando dependencias (wheels) para instalacao offline..."
$requirements = Join-Path $ProjectRoot "requirements.txt"
python -m pip download -r $requirements -d $wheelsDir
Copy-Item $requirements (Join-Path $OutputDir "requirements.txt") -Force

# 3. Reunir os scripts de instalacao ao lado do app.
Write-Host "Copiando scripts de instalacao..."
foreach ($file in @("post_install.ps1", "install_service.ps1", "launcher.bat", "run_sync.ps1", "run_sync_supabase.ps1")) {
    Copy-Item (Join-Path $PSScriptRoot $file) (Join-Path $OutputDir $file) -Force
}

Write-Host ""
Write-Host "Bundle pronto em: $OutputDir" -ForegroundColor Green
Write-Host "Proximos passos:"
Write-Host "  1. Baixe o nssm.exe (https://nssm.cc/) e coloque em $OutputDir\nssm.exe"
Write-Host "  2. (Opcional) Baixe o Python embeddable e extraia em $OutputDir\python\"
Write-Host "  3. Compile o instalador: iscc packaging\inno_setup.iss"
