@echo off
title BarrCreations Preflight Checker
echo Running the preflight checker...
echo.
python preflight.py
if errorlevel 1 (
  echo.
  echo Python was not found. Install Python 3 free from python.org
  echo and tick "Add Python to PATH", then double-click this again.
)
echo.
pause
