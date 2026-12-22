@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv || goto falha
)
".venv\Scripts\python.exe" -c "import uvicorn,fastapi,pymupdf,playwright" 2>nul
if errorlevel 1 (
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto falha
)
".venv\Scripts\python.exe" iniciar.py
if errorlevel 1 goto falha
exit /b
:falha
echo Nao foi possivel iniciar o Sinai Connect. Confira as mensagens acima.
pause
exit /b 1
