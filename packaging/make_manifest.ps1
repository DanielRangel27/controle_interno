<#
.SYNOPSIS
    Gera o manifesto de atualizacao (latest.json) a partir do instalador gerado.

.DESCRIPTION
    Executado na maquina de build, DEPOIS de compilar o instalador com o Inno
    Setup. Calcula o SHA-256 do .exe e escreve um latest.json pronto para
    publicar na URL apontada por UPDATE_MANIFEST_URL. As maquinas instaladas
    comparam a versao deste manifesto com a versao local e, se for mais nova,
    baixam o .exe, validam o hash e instalam silenciosamente.

.PARAMETER SetupExe
    Caminho do instalador gerado (ex.: Output\ControleInterno-Setup.exe).

.PARAMETER BaseUrl
    URL publica (sem o nome do arquivo) onde o .exe sera hospedado.
    Ex.: https://exemplo.com/controle-interno

.PARAMETER Notes
    Notas da versao (texto livre) exibidas no painel de sincronizacao.

.PARAMETER OutputDir
    Pasta de saida do latest.json (padrao: pasta do instalador).
#>
param(
    [Parameter(Mandatory = $true)][string]$SetupExe,
    [Parameter(Mandatory = $true)][string]$BaseUrl,
    [string]$Notes = "",
    [string]$OutputDir = ""
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $SetupExe)) {
    throw "Instalador nao encontrado: $SetupExe"
}

# Versao: fonte unica em controle_interno\version.py.
$versionPy = Join-Path (Split-Path -Parent $PSScriptRoot) "controle_interno\version.py"
$appVersion = "0.0.0"
if (Test-Path $versionPy) {
    $match = Select-String -Path $versionPy -Pattern '__version__\s*=\s*"([^"]+)"' | Select-Object -First 1
    if ($match) { $appVersion = $match.Matches[0].Groups[1].Value }
}

$fileName = "ControleInterno-Setup-$appVersion.exe"
$sha = (Get-FileHash -Path $SetupExe -Algorithm SHA256).Hash.ToLower()
$url = ($BaseUrl.TrimEnd("/")) + "/" + $fileName

if (-not $OutputDir) { $OutputDir = Split-Path -Parent $SetupExe }
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

$manifest = [ordered]@{
    version = $appVersion
    url     = $url
    sha256  = $sha
    notes   = $Notes
}
$json = $manifest | ConvertTo-Json -Depth 3
$manifestPath = Join-Path $OutputDir "latest.json"
Set-Content -Path $manifestPath -Value $json -Encoding UTF8

# Copia o instalador com o nome versionado esperado pela URL do manifesto.
$publishExe = Join-Path $OutputDir $fileName
Copy-Item $SetupExe $publishExe -Force

Write-Host "Manifesto gerado: $manifestPath" -ForegroundColor Green
Write-Host "Instalador publicavel: $publishExe"
Write-Host ""
Write-Host "Publique os dois arquivos em: $BaseUrl"
Write-Host "  - $fileName"
Write-Host "  - latest.json  (deve responder em UPDATE_MANIFEST_URL)"
