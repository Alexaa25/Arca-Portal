@echo off
echo ==========================================
echo   Arca Continental Portal - Iniciando...
echo ==========================================

cd /d "%~dp0backend"

REM Check if DB needs seeding
if not exist "arca_portal.db" (
    echo [1/3] Inicializando base de datos...
    python seed_db.py
    echo.
)

REM Train ML model if not trained
if not exist "ml\model.pkl" (
    echo [2/3] Entrenando modelo predictivo...
    python ml\train_model.py
    echo.
)

echo [3/3] Iniciando servidor en http://localhost:8000
echo.
echo Cuentas demo:
echo   Cliente:  cliente@demo.com  / demo123
echo   Operador: operador@demo.com / demo123
echo.
echo Presiona Ctrl+C para detener el servidor.
echo.

python -m uvicorn main:app --host 0.0.0.0 --port 8000 --reload
