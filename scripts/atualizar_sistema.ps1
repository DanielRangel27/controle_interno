# Script para atualizar a aplicacao em producao (C:\Program Files\ControleInterno)
# com os arquivos mais recentes do desenvolvimento (C:\Users\pgm-a\controle_interno).

$ErrorActionPreference = "Stop"

function Check-IsAdmin {
    $currentPrincipal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $currentPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Check-IsAdmin)) {
    Write-Host "[ERRO] Este script precisa ser executado como Administrador." -ForegroundColor Red
    Write-Host "Por favor, execute o arquivo 'atualizar_sistema.bat'." -ForegroundColor Yellow
    Write-Host "`nPressione ENTER para sair..."
    Read-Host
    exit 1
}

try {
    $workspaceDir = "C:\Users\pgm-a\controle_interno"
    $installDir = "C:\Program Files\ControleInterno"
    $appDir = Join-Path $installDir "app"
    $venvPython = Join-Path $installDir ".venv\Scripts\python.exe"
    $nssm = Join-Path $installDir "nssm.exe"
    $serviceName = "ControleInterno"

    Write-Host "========================================================" -ForegroundColor Cyan
    Write-Host "   Atualizacao do Sistema - Controle Interno PGM" -ForegroundColor Cyan
    Write-Host "========================================================" -ForegroundColor Cyan
    Write-Host "Origem:  $workspaceDir"
    Write-Host "Destino: $appDir`n"

    if (-not (Test-Path $appDir)) {
        throw "Diretorio de destino nao encontrado: $appDir"
    }
    if (-not (Test-Path $venvPython)) {
        throw "Python do ambiente de producao nao encontrado: $venvPython"
    }

    # 1. Copiar arquivos atualizados para a pasta de producao
    Write-Host "1. Sincronizando arquivos da aplicacao..." -ForegroundColor Yellow
    $excludeDirs = @(".git", ".venv", "_backup_repo", "backups_local", "staticfiles", "packaging", "__pycache__", ".cursor")
    $excludeFiles = @("db.sqlite3", ".env", ".backup_auto_last_run", ".sync_state.json", ".supabase_sync_state.json", "query", "*.pyc")

    $robocopyArgs = @(
        $workspaceDir,
        $appDir,
        "/E",
        "/XD"
    ) + $excludeDirs + @("/XF") + $excludeFiles + @("/NFL", "/NDL", "/NJH", "/NJS")

    & robocopy.exe @robocopyArgs | Out-Null
    # Robocopy codigos 0 a 7 indicam sucesso (0=sem mudancas, 1-7=arquivos copiados/extras)
    if ($LASTEXITCODE -ge 8) {
        throw "Falha ao copiar arquivos com o Robocopy (Codigo: $LASTEXITCODE)."
    }
    Write-Host "   [OK] Codigo e templates atualizados com sucesso." -ForegroundColor Green

    # 2. Aplicar migracoes de banco de dados
    Write-Host "`n2. Aplicando migracoes no banco de dados..." -ForegroundColor Yellow
    Push-Location $appDir
    try {
        & $venvPython manage.py migrate --noinput
        if ($LASTEXITCODE -ne 0) {
            throw "Erro ao aplicar migracoes (Codigo: $LASTEXITCODE)."
        }
    } finally {
        Pop-Location
    }
    Write-Host "   [OK] Migracoes aplicadas com sucesso." -ForegroundColor Green

    # 3. Coletar arquivos estaticos
    Write-Host "`n3. Coletando arquivos estaticos..." -ForegroundColor Yellow
    Push-Location $appDir
    try {
        & $venvPython manage.py collectstatic --noinput | Out-Null
    } finally {
        Pop-Location
    }
    Write-Host "   [OK] Arquivos estaticos atualizados." -ForegroundColor Green

    # 4. Reiniciar o servico do Windows
    Write-Host "`n4. Reiniciando o servico $serviceName..." -ForegroundColor Yellow
    if (Test-Path $nssm) {
        & $nssm restart $serviceName | Out-Null
    } else {
        Restart-Service -Name $serviceName -Force
    }

    Start-Sleep -Seconds 3

    # 5. Validar status do servico
    $service = Get-Service -Name $serviceName -ErrorAction SilentlyContinue
    if ($service -and $service.Status -eq "Running") {
        Write-Host "   [OK] Servico $serviceName ativo e rodando (Status: Running)!" -ForegroundColor Green
    } else {
        Write-Host "   [AVISO] O servico esta com status: $($service.Status)" -ForegroundColor Yellow
    }

    Write-Host "`n========================================================" -ForegroundColor Green
    Write-Host ">>> SUCESSO! O sistema de producao foi atualizado!" -ForegroundColor Green
    Write-Host "========================================================" -ForegroundColor Green
    Write-Host "Links de acesso:"
    Write-Host "  - Local:   http://localhost:8088/"
    Write-Host "  - Admin:   http://localhost:8088/admin/"
    Write-Host "========================================================" -ForegroundColor Green
}
catch {
    Write-Host "`n[ERRO NA ATUALIZACAO]: $_" -ForegroundColor Red
}
finally {
    Write-Host "`nPressione ENTER para fechar esta janela..."
    Read-Host
}
