@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
set "NoDefaultCurrentDirectoryInExePath=1"
set "probe=import sys, sqlite3, ctypes; sys.exit(sys.version_info < (3, 9))"
py -3 -E -S -B -X utf8 -c "%probe%" >nul 2>&1
if not errorlevel 1 goto launcher
python -E -S -B -X utf8 -c "%probe%" >nul 2>&1
if not errorlevel 1 goto python
echo 找不到可用的 Python 3.9 以上版本。請從 https://www.python.org/downloads/windows/ 安裝完整版本，並啟用 py 啟動器或加入 PATH。
set "result=1"
goto finish
:launcher
py -3 -E -S -B -X utf8 "程式\啟動.py" %*
set "result=%errorlevel%"
goto finish
:python
python -E -S -B -X utf8 "程式\啟動.py" %*
set "result=%errorlevel%"
:finish
if not "%result%"=="0" if "%~1"=="" pause
exit /b %result%
