@echo off
setlocal
echo ========================================================
echo   Atualizacao do Sistema - Controle Interno PGM
echo ========================================================
echo.
echo Solicitando permissao de Administrador...
echo (Clique em "SIM" na janela do Windows que abrir)
echo.

powershell -Command "Start-Process powershell -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"C:\Users\pgm-a\controle_interno\scripts\atualizar_sistema.ps1\"' -Verb RunAs"

echo Processo disparado. Acompanhe o progresso na janela aberta.
timeout /t 5 >nul
endlocal
exit /b 0
