@echo off
setlocal
cd /d "%~dp0"
title Chroniques

if not exist "app\bin\whisper-cli.exe" goto pasextrait

rem --- Python 3.12 ---
set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if exist ".venv\Scripts\python.exe" goto venvok
if not exist "%PY%" set "PY=%ProgramFiles%\Python312\python.exe"
if exist "%PY%" goto pythonok
echo === Premier lancement : installation ===
echo Plusieurs Go sont a telecharger. Laisse cette fenetre ouverte.
echo.
where winget >nul 2>&1
if errorlevel 1 goto paswinget
echo Installation de Python 3.12...
winget install --id Python.Python.3.12 -e --scope user --accept-source-agreements --accept-package-agreements
set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=%ProgramFiles%\Python312\python.exe"
if not exist "%PY%" goto erreur
:pythonok
echo Preparation de Python...
"%PY%" -m venv .venv
if errorlevel 1 goto erreur
:venvok

rem --- Composants : seulement au debut ou apres une mise a jour ---
fc /b requirements.txt ".venv\installe.txt" >nul 2>&1
if not errorlevel 1 goto composantsok
echo Installation des composants...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto erreur
copy /y requirements.txt ".venv\installe.txt" >nul
:composantsok

rem --- Ollama ---
where ollama >nul 2>&1
if not errorlevel 1 goto ollamaok
if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" goto ollamaok
where winget >nul 2>&1
if errorlevel 1 goto paswinget
echo Installation d'Ollama...
winget install --id Ollama.Ollama -e --accept-source-agreements --accept-package-agreements
if not exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" goto erreur
:ollamaok

rem --- Modeles ---
echo Verification des modeles...
".venv\Scripts\python.exe" app\preparer.py
if errorlevel 1 (
  echo.
  echo Un modele manque. L'application va s'ouvrir et reessaiera pendant l'analyse.
  pause
)
start "" ".venv\Scripts\pythonw.exe" app\main.py
exit /b 0

:pasextrait
echo Fichiers manquants. Extrais tout le zip dans un dossier, puis relance Chroniques.bat.
pause
exit /b 1

:paswinget
echo winget est introuvable. Installe toi-meme ces deux programmes, puis relance ce fichier :
echo   Python 3.12 : https://www.python.org/downloads/windows/
echo   Ollama      : https://ollama.com/download
pause
exit /b 1

:erreur
echo.
echo L'installation a echoue. Fais une capture de cette fenetre.
echo Tu peux relancer Chroniques.bat : l'installation reprendra.
pause
exit /b 1
