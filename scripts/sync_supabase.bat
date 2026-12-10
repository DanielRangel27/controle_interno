@echo off
REM Script de sincronizacao com o hub Supabase - Controle Interno PGM.
REM
REM Cada maquina roda o sistema localmente e, quando ha rede, troca dados com
REM as outras atraves do banco Postgres do Supabase (paralelo ao sync_git).
REM
REM Como usar:
REM   1. Ajuste PROJECT_DIR para o caminho real do projeto nesta maquina.
REM   2. Configure no .env: SUPABASE_SYNC_ENABLED=true, SUPABASE_DB_URL=...
REM   3. Cadastre uma tarefa no "Agendador de Tarefas" do Windows que execute
REM      este .bat no intervalo desejado (ex.: a cada 1 minuto), marcando
REM      "Iniciar a tarefa apenas se o computador estiver conectado a rede".
REM
REM Se o Supabase estiver indisponivel e SUPABASE_SYNC_FALLBACK_GIT=true, o
REM comando cai automaticamente no sync via Git.

setlocal

for %%I in ("%~dp0..") do set "PROJECT_DIR=%%~fI"
set "PYTHON=python"
if exist "%PROJECT_DIR%\.venv\Scripts\python.exe" set "PYTHON=%PROJECT_DIR%\.venv\Scripts\python.exe"

cd /d "%PROJECT_DIR%" || (
    echo [ERRO] Diretorio do projeto nao encontrado: %PROJECT_DIR%
    exit /b 1
)

echo [%date% %time%] Iniciando sincronizacao com o Supabase...
"%PYTHON%" manage.py sync_supabase
set "EXITCODE=%ERRORLEVEL%"

if "%EXITCODE%"=="0" (
    echo [%date% %time%] Sincronizacao concluida.
) else (
    echo [%date% %time%] Sincronizacao falhou com codigo %EXITCODE%.
)

endlocal & exit /b %EXITCODE%
