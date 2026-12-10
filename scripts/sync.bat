@echo off
REM Script de sincronizacao entre nos - Controle Interno PGM.
REM
REM Cada maquina (servidor ou estacao) roda o sistema localmente e troca dados
REM com as outras atraves do repositorio Git privado configurado no .env.
REM
REM Como usar:
REM   1. Ajuste PROJECT_DIR para o caminho real do projeto nesta maquina.
REM   2. Garanta que SYNC_NODE_ID seja unico por maquina (definido no .env).
REM   3. Garanta credenciais do GitHub no Windows Credential Manager (PAT).
REM   4. Cadastre uma tarefa no "Agendador de Tarefas" do Windows que execute
REM      este .bat no intervalo desejado (ex.: a cada 15 minutos), marcando
REM      "Iniciar a tarefa apenas se o computador estiver conectado a rede".

setlocal

for %%I in ("%~dp0..") do set "PROJECT_DIR=%%~fI"
set "PYTHON=python"
if exist "%PROJECT_DIR%\.venv\Scripts\python.exe" set "PYTHON=%PROJECT_DIR%\.venv\Scripts\python.exe"

cd /d "%PROJECT_DIR%" || (
    echo [ERRO] Diretorio do projeto nao encontrado: %PROJECT_DIR%
    exit /b 1
)

echo [%date% %time%] Iniciando sincronizacao...
"%PYTHON%" manage.py sync_git
set "EXITCODE=%ERRORLEVEL%"

if "%EXITCODE%"=="0" (
    echo [%date% %time%] Sincronizacao concluida.
) else (
    echo [%date% %time%] Sincronizacao falhou com codigo %EXITCODE%.
)

endlocal & exit /b %EXITCODE%
