@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ======================================================================
echo   MODULE 1 - RESEARCH INSIGHT SERVICE
echo ======================================================================
echo.
REM Uu tien Python cua moi truong ao .venv: thu vien (langgraph, fastapi...)
REM duoc cai o day. Ban truoc goi "python" trong PATH, tuc Python he thong,
REM von KHONG co langgraph nen lenh nay hong ngay khi chay (tim ra 27/11/2026).
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY (
    where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
    echo [LOI] Khong tim thay Python. Tao moi truong ao:
    echo     py -m venv .venv
    echo     .venv\Scripts\python.exe -m pip install -r module_1\requirements.txt
    goto :end
)
"%PY%" -X utf8 -c "import langgraph, fastapi" >nul 2>&1
if errorlevel 1 (
    echo [LOI] %PY% thieu thu vien. Cai bang:
    echo     %PY% -m pip install -r module_1\requirements.txt
    goto :end
)
"%PY%" -X utf8 "module_1\scripts\run_research.py" %*
:end
echo.
pause
