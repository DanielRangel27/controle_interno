@echo off
setlocal
echo ========================================================
echo   Atualizando Servico de Producao do Controle Interno
echo ========================================================
echo.
echo Solicitando permissao de Administrador (clique em SIM na janela que abrir)...
echo.

powershell -Command "Start-Process powershell -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"%~dp0atualizar_servico_ngrok.ps1\"' -Verb RunAs"

echo.
echo Processo iniciado. Verifique a janela que foi aberta.
pause
