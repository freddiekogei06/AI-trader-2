@echo off
cd /d "%~dp0"
echo ================================
echo GOLD SIGNAL SCANNER TESTS
echo ================================
py -m unittest -v test_api.py test_mt5_live.py test_indicators.py test_candle_validation.py
echo.
pause
