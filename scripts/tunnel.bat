@echo off
setlocal

REM Configuracao do tunel ngrok
set "DOMAIN=plow-marbling-dancing.ngrok-free.dev"
set "PORT=8088"

echo ========================================================
echo   Iniciando Tunel Ngrok (Controle Interno)
echo   Dominio: https://%DOMAIN%
echo   Apontando para porta local: %PORT%
echo ========================================================
echo.

REM Localiza o executavel do ngrok
set "NGROK_CMD=ngrok"
where ngrok >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    if exist "%LOCALAPPDATA%\Microsoft\WinGet\Packages\Ngrok.Ngrok_Microsoft.Winget.Source_8wekyb3d8bbwe\ngrok.exe" (
        set "NGROK_CMD=%LOCALAPPDATA%\Microsoft\WinGet\Packages\Ngrok.Ngrok_Microsoft.Winget.Source_8wekyb3d8bbwe\ngrok.exe"
    )
)

REM Garante o authtoken configurado
"%NGROK_CMD%" config add-authtoken 3KvIxCSbc7krU5jSkh6fasbx6h3_7UtTKndqpCPcn6nRCL3ao >nul 2>&1

REM Verifica se ja existe uma instancia do ngrok rodando
tasklist /fi "imagename eq ngrok.exe" 2>nul | find /i "ngrok.exe" >nul
if not errorlevel 1 (
    echo [INFO] O tunel Ngrok ja esta ativo e conectado!
    echo Acesse: https://%DOMAIN%
    echo.
    echo Pressione qualquer tecla para fechar este aviso...
    pause >nul
    exit /b 0
)

"%NGROK_CMD%" http --url=https://%DOMAIN% %PORT%

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERRO] O tunel encerrou com codigo %ERRORLEVEL%.
    pause
)

endlocal
