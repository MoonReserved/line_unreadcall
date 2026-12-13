@echo off
chcp 65001 >nul
cd /d "%~dp0.."
where py >nul 2>&1
if errorlevel 1 goto python
py -3 -B "程式\啟動.py" %*
goto finish
:python
where python >nul 2>&1
if errorlevel 1 goto missing
python -B "程式\啟動.py" %*
goto finish
:missing
echo 請先安裝 Python 3.9 或更新版本，再重新開啟。
pause
exit /b 1
:finish
if errorlevel 1 pause
