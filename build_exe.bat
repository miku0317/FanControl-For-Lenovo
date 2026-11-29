@echo off
chcp 65001 >nul
rem 用 PyInstaller 打包成單一 exe（雙擊即會跳出 UAC 要求管理員權限）
cd /d "%~dp0"
python -m pip install --upgrade pyinstaller || goto :err
python -m PyInstaller --noconfirm --onefile --windowed --uac-admin --name FanControl fancontrol.py || goto :err
if exist inpoutx64.dll copy /y inpoutx64.dll dist\ >nul
echo.
echo 完成：dist\FanControl.exe
echo 請確認 inpoutx64.dll 與 exe 放在同一個資料夾。
pause
exit /b 0
:err
echo 打包失敗。
pause
exit /b 1
