@echo off
rem Start the BALL x PIT helper. The first time it asks where the game runs: answer local.
cd /d "%~dp0.."
set PY=py
where py >/dev/null 2>/dev/null || set PY=python
if not exist helper\config.json %PY% -m helper --setup
%PY% -m helper
pause
