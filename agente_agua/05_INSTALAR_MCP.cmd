@echo off
setlocal
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
if not exist "%~dp0instalar_bob_agua.py" goto pacote
if exist "%~dp0.venv-mcp\Scripts\python.exe" goto mcp
if exist "%~dp0..\.venv\Scripts\python.exe" goto original
if exist "%USERPROFILE%\Pictures\Projeto fatura AGUA\.venv\Scripts\python.exe" goto padrao
where py.exe >nul 2>nul
if not errorlevel 1 goto launcher
where python.exe >nul 2>nul
if not errorlevel 1 goto path
echo Python nao localizado. Abra o projeto original e confirme a instalacao do Python.
pause
exit /b 1
:mcp
"%~dp0.venv-mcp\Scripts\python.exe" "%~dp0instalar_bob_agua.py"
goto resultado
:original
"%~dp0..\.venv\Scripts\python.exe" "%~dp0instalar_bob_agua.py"
goto resultado
:padrao
"%USERPROFILE%\Pictures\Projeto fatura AGUA\.venv\Scripts\python.exe" "%~dp0instalar_bob_agua.py"
goto resultado
:launcher
py -3 "%~dp0instalar_bob_agua.py"
goto resultado
:path
python "%~dp0instalar_bob_agua.py"
goto resultado
:pacote
echo Extraia todos os arquivos do ZIP antes de executar.
pause
exit /b 1
:resultado
if errorlevel 1 goto falha
pause
exit /b 0
:falha
echo Instalacao nao concluida. Envie a mensagem de erro, sem credenciais.
pause
exit /b 1
