#!/usr/bin/env python3
"""
AINote BLE Manager — PyInstaller 打包脚本
用法:
    pyinstaller AINote.spec

生成单文件可执行文件 (dist/AINote).
"""
import os
import sys
from pathlib import Path

block_cipher = None

# SPECPATH 由 PyInstaller 自动注入，指向 spec 文件所在目录
# spec 与 run_ainote.py 在同一目录，ROOT 即 SPECPATH 自身
ROOT = Path(SPECPATH).resolve()

a = Analysis(
    [str(ROOT / "run_ainote.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=[
        "AudioNote_Tool",
        "AudioNote_Tool.constants",
        "AudioNote_Tool.styles",
        "AudioNote_Tool.utils",
        "AudioNote_Tool.protocol",
        "AudioNote_Tool.worker",
        "AudioNote_Tool.dialogs",
        "AudioNote_Tool.mcu_ota",
        "AudioNote_Tool.main_window",
        "pywifi",
        "pywifi.const",
        "pywifi._wifiutil_win",
        "comtypes",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "PIL",
        "numpy",
        "scipy",
        "pandas",
        "notebook",
        "IPython",
        "PyQt6.QtQml",
        "PyQt6.QtWebEngine",
        "PyQt6.QtWebEngineWidgets",
        "PyQt6.QtMultimedia",
        "PyQt6.QtSensors",
        "PyQt6.QtSerialPort",
        "PyQt6.QtSql",
        "PyQt6.QtTest",
        "PyQt6.QtXml",
        "PyQt6.QtDBus",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="AINote",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
