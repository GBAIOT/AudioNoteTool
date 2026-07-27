@echo off
setlocal

cd /d "%~dp0"

echo [1/3] 检查 Python...
python --version >nul 2>&1
if errorlevel 1 (
    echo 错误: 未找到 python，请先安装 Python 3.10+ 并加入 PATH
    exit /b 1
)

echo [2/3] 安装依赖...
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 exit /b 1

echo [3/3] 打包 AINote.exe ...
python -m PyInstaller AINote-win.spec --noconfirm
if errorlevel 1 exit /b 1

echo.
echo 完成: dist\AINote.exe
endlocal
