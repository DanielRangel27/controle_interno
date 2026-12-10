@echo off
REM Inicia o servidor de producao local da rede interna.
REM Edite IP/PORTA conforme necessario.

setlocal

for %%I in ("%~dp0..") do set "PROJECT_DIR=%%~fI"
set "PYTHON=python"
if exist "%PROJECT_DIR%\.venv\Scripts\python.exe" set "PYTHON=%PROJECT_DIR%\.venv\Scripts\python.exe"
set "BIND=0.0.0.0:8088"

cd /d "%PROJECT_DIR%" || (
    echo [ERRO] Diretorio do projeto nao encontrado: %PROJECT_DIR%
    pause
    exit /b 1
)

REM Libera qualquer host na rede interna para evitar cadastro de IP individual.
REM OBS: para ambiente exposto fora da rede local, restrinja no .env.
set "DJANGO_ALLOWED_HOSTS=*"

REM Verifica se o servico oficial do Windows ja esta rodando na porta 8088
sc query ControleInterno 2>nul | find "RUNNING" >nul
if not errorlevel 1 goto :service_already_running

echo Servindo o sistema em http://%COMPUTERNAME%:8088/  (Ctrl+C para parar)
echo Iniciando tunel ngrok para acesso externo...
start "Ngrok Tunnel - Controle Interno" "%PROJECT_DIR%\scripts\tunnel.bat"

"%PYTHON%" -m waitress --trusted-proxy=* --no-clear-untrusted-proxy-headers --listen=%BIND% controle_interno.wsgi:application

if errorlevel 1 (
    echo.
    echo [ERRO] O servidor encerrou com falha.
    pause
)

endlocal
exit /b 0

:service_already_running
echo ========================================================
echo   Servico Oficial - Controle Interno PGM ja esta ATIVO!
echo ========================================================
echo O sistema ja esta rodando em segundo plano pelo Windows Service.
echo Banco de dados de producao: C:\Program Files\ControleInterno\app\db.sqlite3
echo.
echo Iniciando o tunel Ngrok para acesso externo...
start "Ngrok Tunnel - Controle Interno" "%PROJECT_DIR%\scripts\tunnel.bat"
echo.
echo ========================================================
echo   Links de Acesso:
echo   - Acesso Local:    http://localhost:8088/
echo   - Acesso na Rede:  http://%COMPUTERNAME%:8088/
echo   - Acesso Externo:  https://plow-marbling-dancing.ngrok-free.dev
echo ========================================================
echo.
echo DICA:
echo - Para atualizar o servico com alteracoes recentes do codigo: execute scripts\atualizar_sistema.bat
echo - Para testar em desenvolvimento com auto-reload: execute scripts\dev.bat (porta 8080)
echo.
echo Pressione qualquer tecla para fechar esta janela (o servico continuara ativo)...
pause >nul
endlocal
exit /b 0
