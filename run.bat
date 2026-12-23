@echo off
rem Analyse any PGNs in pgn\ that are not in data\games.json yet, then rebuild the reports in reports\.
rem Extra arguments go to analyze.py, e.g.  run.bat --workers 6
cd /d "%~dp0"
python fairplay\analyze.py %*
if errorlevel 1 exit /b 1
python fairplay\build_report.py
if errorlevel 1 exit /b 1
start "" reports\all.html
