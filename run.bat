@echo off
chcp 65001 >nul
rem 啟動 FanControl（程式會自動要求系統管理員權限）
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0fancontrol.py" %*
) else (
    python "%~dp0fancontrol.py" %*
)
