@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
rem 用 PyInstaller 打包成單一 exe（雙擊即會跳出 UAC 要求管理員權限）
cd /d "%~dp0"
python -m pip install --upgrade pyinstaller || goto :err
set ADDBIN=
if exist inpoutx64.dll set ADDBIN=--add-binary "inpoutx64.dll;."
rem PawnIO 官方簽章模組（從 github.com/namazso/PawnIO.Modules/releases 取得），有就一併內嵌
for %%M in (IntelMSR.bin LpcThinkpadEC.bin LpcACPIEC.bin) do if exist %%M set ADDBIN=!ADDBIN! --add-binary "%%M;."
rem 先把 src\fancontrol 套件合併成單一檔案（與正式發佈版相同）
python tools\build_single.py build\fancontrol.py || goto :err
python -m PyInstaller --noconfirm --onefile --windowed --uac-admin --name FanControl %ADDBIN% build\fancontrol.py || goto :err
echo.
echo 完成：dist\FanControl.exe
if exist inpoutx64.dll (echo 已內嵌 inpoutx64.dll，exe 單獨即可使用。) else (echo 未找到 inpoutx64.dll：exe 未內嵌驅動，請把 DLL 放在 exe 同一個資料夾。)
pause
exit /b 0
:err
echo 打包失敗。
pause
exit /b 1
