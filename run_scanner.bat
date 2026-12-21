@echo off
cd /d "%~dp0"
echo ================================
echo GOLD SIGNAL SCANNER
echo Local Deriv MT5 dashboard
echo Live trading is opt-in and disabled by default
echo ================================
py api.py
echo.
pause
