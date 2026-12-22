@echo off
setlocal
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
set "PY=%~dp0.venv-mcp\Scripts\python.exe"
if not exist "%PY%" (
  echo Execute primeiro 05_INSTALAR_MCP.cmd na pasta instalada.
  pause
  exit /b 1
)
 "%PY%" "%~dp0mcp_local.py" bloquear-capturas
pause
