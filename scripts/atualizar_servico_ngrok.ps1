# Script para atualizar o Servico Windows do Controle Interno com suporte a proxy/ngrok
$ErrorActionPreference = "Stop"

try {
    $workspaceDir = "C:\Users\pgm-a\controle_interno"
    $installDir = "C:\Program Files\ControleInterno"
    $appDir = Join-Path $installDir "app"
    $envFile = Join-Path $appDir ".env"
    $settingsFile = Join-Path $appDir "controle_interno\settings.py"
    $sourceSettings = Join-Path $workspaceDir "controle_interno\settings.py"
    $nssm = Join-Path $installDir "nssm.exe"

    Write-Host "========================================================" -ForegroundColor Cyan
    Write-Host "   Atualizando Servico de Producao do Controle Interno" -ForegroundColor Cyan
    Write-Host "========================================================" -ForegroundColor Cyan

    Write-Host "`n1. Atualizando settings.py no servico de producao..." -ForegroundColor Yellow
    Copy-Item -Path $sourceSettings -Destination $settingsFile -Force
    Write-Host "   [OK] settings.py copiado com sucesso." -ForegroundColor Green

    Write-Host "`n2. Atualizando .env em C:\Program Files\ControleInterno\app..." -ForegroundColor Yellow
    $envContent = Get-Content $envFile -Raw
    $origins = "DJANGO_CSRF_TRUSTED_ORIGINS=https://plow-marbling-dancing.ngrok-free.dev,http://plow-marbling-dancing.ngrok-free.dev,https://*.ngrok-free.dev,https://*.ngrok-free.app"

    if ($envContent -match "DJANGO_CSRF_TRUSTED_ORIGINS=.*") {
        $envContent = $envContent -replace "DJANGO_CSRF_TRUSTED_ORIGINS=.*", $origins
    } else {
        $envContent += "`r`n$origins"
    }
    Set-Content -Path $envFile -Value $envContent -NoNewline
    Write-Host "   [OK] .env atualizado com as origens confiaveis do Ngrok." -ForegroundColor Green

    Write-Host "`n3. Configurando parametros do Waitress no NSSM..." -ForegroundColor Yellow
    $waitressParams = '-m waitress --trusted-proxy=* --no-clear-untrusted-proxy-headers --listen=0.0.0.0:8088 controle_interno.wsgi:application'
    & $nssm set ControleInterno AppParameters $waitressParams
    Write-Host "   [OK] Parametros do Waitress ajustados com sucesso." -ForegroundColor Green

    Write-Host "`n4. Reiniciando o servico ControleInterno..." -ForegroundColor Yellow
    Restart-Service -Name ControleInterno
    Start-Sleep -Seconds 3
    $service = Get-Service -Name ControleInterno
    if ($service.Status -eq "Running") {
        Write-Host "   [OK] Servico em execucao (Status: Running)!" -ForegroundColor Green
    } else {
        Write-Host "   [AVISO] Status atual do servico: $($service.Status)" -ForegroundColor Yellow
    }

    Write-Host "`n========================================================" -ForegroundColor Green
    Write-Host ">>> SUCESSO! O servico do Controle Interno foi atualizado." -ForegroundColor Green
    Write-Host "    Agora o sistema e o Ngrok funcionarao sem erro 403." -ForegroundColor Green
    Write-Host "========================================================" -ForegroundColor Green
}
catch {
    Write-Host "`n[ERRO OCORRIDO]: $_" -ForegroundColor Red
}
finally {
    Write-Host "`nPressione ENTER para fechar esta janela..."
    Read-Host
}
