@echo off
setlocal
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
set "PY=%~dp0.venv-mcp\Scripts\python.exe"
if not exist "%PY%" (
  echo Execute primeiro 05_INSTALAR_MCP.cmd.
  echo O ambiente isolado do Bob Agua nao foi encontrado.
  pause
  exit /b 1
)
"%PY%" -m unittest discover -s "%~dp0" -p "test_*.py" -v
if errorlevel 1 goto falha
"%PY%" "%~dp0demo.py"
if errorlevel 1 goto falha
echo Operacao terminada. Veja o caminho do relatorio acima.
pause
exit /b 0
:falha
echo Operacao pausada ou com erro. Verifique o resultado acima.
pause
exit /b 1
