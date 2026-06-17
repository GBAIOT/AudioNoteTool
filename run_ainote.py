"""
AINote BLE Manager — PyInstaller 入口脚本
避免 __main__.py 相对导入在打包后失效的问题。

用法：python run_ainote.py
打包入口：pyinstaller AINote.spec
"""
import sys
from pathlib import Path

# 将项目根目录（本文件所在目录的父目录）加入 sys.path
# 使 from AudioNote_Tool import main 在任意位置执行时生效
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from AINoteTool import main

if __name__ == "__main__":
    main()
