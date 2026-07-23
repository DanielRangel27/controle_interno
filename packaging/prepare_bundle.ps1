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

# 2b. Embutir Python oficial (embeddable). O Python da Microsoft Store NAO
#     funciona como servico do Windows (SYSTEM); sem isto o NSSM fica pausado.
$pyDir = Join-Path $OutputDir "python"
$pyZip = Join-Path $env:TEMP "python-embed-controle.zip"
$pyUrl = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip"
if (-not (Test-Path (Join-Path $pyDir "python.exe"))) {
    Write-Host "Baixando Python embeddable 3.12.10..."
    New-Item -ItemType Directory -Force -Path $pyDir | Out-Null
    Invoke-WebRequest -Uri $pyUrl -OutFile $pyZip -UseBasicParsing
    Expand-Archive -Path $pyZip -DestinationPath $pyDir -Force
    $pth = Get-ChildItem $pyDir -Filter "python*._pth" | Select-Object -First 1
    if ($pth) {
        $lines = Get-Content $pth.FullName | ForEach-Object {
            if ($_ -match '^#\s*import site') { "import site" } else { $_ }
        }
        if ($lines -notcontains "import site") { $lines += "import site" }
        Set-Content $pth.FullName $lines -Encoding ASCII
    }
    Write-Host "Baixando get-pip.py..."
    Invoke-WebRequest -Uri "https://bootstrap.pypa.io/get-pip.py" -OutFile (Join-Path $pyDir "get-pip.py") -UseBasicParsing
    & (Join-Path $pyDir "python.exe") (Join-Path $pyDir "get-pip.py") --no-warn-script-location
    & (Join-Path $pyDir "python.exe") -m pip install virtualenv --no-warn-script-location
    # Rebaixar wheels para cp312 (o python do sistema pode ser 3.13).
    Write-Host "Rebaixando wheels para Python 3.12 (compatível com o embeddable)..."
    Remove-Item (Join-Path $wheelsDir "*") -Force -ErrorAction SilentlyContinue
    & (Join-Path $pyDir "python.exe") -m pip download -r $requirements -d $wheelsDir
} else {
    Write-Host "Python embeddable ja presente em $pyDir"
}

# 3. Reunir os scripts de instalacao ao lado do app.
Write-Host "Copiando scripts de instalacao..."
foreach ($file in @(
    "post_install.ps1", "install_service.ps1", "launcher.bat",
    "run_sync.ps1", "run_sync_supabase.ps1", "run_check_updates.ps1"
)) {
    Copy-Item (Join-Path $PSScriptRoot $file) (Join-Path $OutputDir $file) -Force
}

# 4. Embutir os padroes de implantacao (Supabase, Git, atualizacao), se houver.
#    Assim o instalador grava o .env de cada PC sem digitacao manual.
$defaults = Join-Path $PSScriptRoot "deploy_defaults.env"
if (Test-Path $defaults) {
    Write-Host "Embutindo deploy_defaults.env no bundle..."
    Copy-Item $defaults (Join-Path $OutputDir "deploy_defaults.env") -Force
} else {
    Write-Warning "deploy_defaults.env nao encontrado. O instalador pedira os dados no assistente."
    Write-Warning "Crie-o a partir de packaging\deploy_defaults.env.example para uma instalacao zero-config."
}

# 5. Versionamento: ler a versao do app (fonte unica) e propagar para o Inno
#    (version.iss) e para o bundle (version.txt).
$versionPy = Join-Path $ProjectRoot "controle_interno\version.py"
$appVersion = "0.0.0"
if (Test-Path $versionPy) {
    $match = Select-String -Path $versionPy -Pattern '__version__\s*=\s*"([^"]+)"' | Select-Object -First 1
    if ($match) { $appVersion = $match.Matches[0].Groups[1].Value }
}
Write-Host "Versao do app: $appVersion"
Set-Content -Path (Join-Path $PSScriptRoot "version.iss") -Value "#define AppVersion `"$appVersion`"" -Encoding ASCII
Set-Content -Path (Join-Path $OutputDir "version.txt") -Value $appVersion -Encoding ASCII

Write-Host ""
Write-Host "Bundle pronto em: $OutputDir" -ForegroundColor Green
Write-Host "Proximos passos:"
Write-Host "  1. Baixe o nssm.exe (https://nssm.cc/) e coloque em $OutputDir\nssm.exe"
Write-Host "  2. Compile o instalador: iscc packaging\inno_setup.iss"
Write-Host "  3. Gere o manifesto de atualizacao: packaging\make_manifest.ps1 -SetupExe <caminho do .exe> -BaseUrl <URL publica>"
