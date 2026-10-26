@echo off
setlocal
cd /d "C:\Users\pgm-a\controle_interno"

echo ========================================================
echo   Controle Interno PGM - Servidor de Desenvolvimento
echo ========================================================
echo  * Auto-reload ativado (alteracoes no codigo entram na hora)
echo  * URL de Acesso: http://localhost:8080/
echo  * Painel Admin:   http://localhost:8080/admin/
echo ========================================================
echo Pressione Ctrl+C para encerrar.
echo.

python manage.py runserver 8080

if errorlevel 1 (
    echo.
    echo [ERRO] O servidor encerrou com falha.
    pause
)

endlocal
