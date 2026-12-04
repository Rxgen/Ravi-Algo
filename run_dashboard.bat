@echo off
title Ravi VWAP Indian Option Algo Dashboard - Alice Blue
cd /d "%~dp0"

echo =====================================================================
echo    Ravi VWAP Strategy Lab - Alice Blue Indian Option Dashboard
echo =====================================================================
echo.
echo Starting Algo Server on http://localhost:8000 ...
echo.

start http://localhost:8000

"C:\Users\DELL\AppData\Local\Programs\Python\Python312\python.exe" server.py

pause
