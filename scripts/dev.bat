@echo off
setlocal
for %%I in ("%~dp0..") do set "PROJECT_DIR=%%~fI"
set "PYTHON=python"
if exist "%PROJECT_DIR%\.venv\Scripts\python.exe" set "PYTHON=%PROJECT_DIR%\.venv\Scripts\python.exe"

cd /d "%PROJECT_DIR%" || (
    echo [ERRO] Diretorio do projeto nao encontrado: %PROJECT_DIR%
    pause
    exit /b 1
)

echo ========================================================
echo   Controle Interno PGM - Servidor de Desenvolvimento
echo ========================================================
echo  * Auto-reload ativado (alteracoes no codigo entram na hora)
echo  * URL de Acesso: http://localhost:8080/
echo  * Painel Admin:   http://localhost:8080/admin/
echo ========================================================
echo Pressione Ctrl+C para encerrar.
echo.

"%PYTHON%" manage.py runserver 8080

if errorlevel 1 (
    echo.
    echo [ERRO] O servidor encerrou com falha.
    pause
)

endlocal
