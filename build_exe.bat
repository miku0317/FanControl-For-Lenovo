@echo off
chcp 65001 >nul
rem 用 PyInstaller 打包成單一 exe（雙擊即會跳出 UAC 要求管理員權限）
cd /d "%~dp0"
python -m pip install --upgrade pyinstaller || goto :err
set ADDBIN=
if exist inpoutx64.dll set ADDBIN=--add-binary "inpoutx64.dll;."
python -m PyInstaller --noconfirm --onefile --windowed --uac-admin --name FanControl %ADDBIN% fancontrol.py || goto :err
echo.
echo 完成：dist\FanControl.exe
if exist inpoutx64.dll (echo 已內嵌 inpoutx64.dll，exe 單獨即可使用。) else (echo 未找到 inpoutx64.dll：exe 未內嵌驅動，請把 DLL 放在 exe 同一個資料夾。)
pause
exit /b 0
:err
echo 打包失敗。
pause
exit /b 1
