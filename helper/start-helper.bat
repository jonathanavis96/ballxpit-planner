@echo off
rem Start the BALL x PIT helper from source: opens the web app connected and shows a small status window.
rem The first time it asks where the game runs: answer local.
cd /d "%~dp0.."
set PY=py
where py >nul 2>nul || set PY=python
if not exist helper\config.json %PY% -m helper --setup
%PY% -m helper --open --window
pause
