@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ======================================================================
echo   MODULE 1 - API + DASHBOARD
echo   Dashboard : http://localhost:8000/dashboard
echo   API docs  : http://localhost:8000/docs
echo   Dung      : Ctrl+C
echo ======================================================================
echo.
REM Che do LLM doc tu module_1\.env (LLM_MODE=live la TON TIEN khi gui yeu cau).
REM Demo khong ton tien:   run_server.bat mock
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY (
    where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
    echo [LOI] Khong tim thay Python. Xem huong dan trong run_research.bat
    goto :end
)
if /i "%~1"=="mock" (
    set "LLM_MODE=mock"
    set "SEARCH_PROVIDER=mock"
    set "OPENCLAW_MODE=mock"
    echo [MOCK] Khong goi LLM va search that, khong ton tien.
    echo.
)
start "" "http://localhost:8000/dashboard"
"%PY%" -X utf8 -m uvicorn module_1.main:app --host 127.0.0.1 --port 8000
:end
echo.
pause
