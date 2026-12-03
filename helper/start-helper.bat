@echo off
rem Start the BALL x PIT helper from source: opens the web app connected and shows a small status window.
rem The first time it asks where the game runs: answer local.
cd /d "%~dp0.."
set PY=py
where py >nul 2>nul || set PY=python
if not exist helper\config.json %PY% -m helper --setup
rem Saving a running game through its pause menu, and the harvest job, read the screen: NumPy, SciPy, Pillow.
%PY% -c "import numpy, scipy, PIL" >nul 2>nul
if errorlevel 1 (
  echo.
  echo Saving a running game before closing it, and the harvest job, need NumPy, SciPy and Pillow.
  choice /m "Install them now with pip"
  if not errorlevel 2 %PY% -m pip install numpy scipy pillow
)
%PY% -m helper --open --window
pause
