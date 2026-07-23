@echo off
REM Atalho do Controle Interno PGM.
REM Garante que o servico esteja rodando e abre o navegador no sistema local.

setlocal

set "SERVICE_NAME=ControleInterno"
set "URL=http://localhost:8088/"

REM Le a porta configurada na instalacao, se existir (bind.txt = host:porta).
set "INSTALL_DIR=%~dp0"
if exist "%INSTALL_DIR%bind.txt" (
    set /p BIND=<"%INSTALL_DIR%bind.txt"
)
if defined BIND (
    for /f "tokens=2 delims=:" %%P in ("%BIND%") do set "PORT=%%P"
)
if not defined PORT set "PORT=8088"
set "URL=http://localhost:%PORT%/"

REM Iniciar o servico se estiver parado (ignora erro se ja estiver rodando).
sc query "%SERVICE_NAME%" | find "RUNNING" >nul
if errorlevel 1 (
    echo Iniciando o servico do Controle Interno...
    net start "%SERVICE_NAME%" >nul 2>&1
)

echo Abrindo %URL%
start "" "%URL%"

endlocal
