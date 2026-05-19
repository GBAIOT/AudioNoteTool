"""
AI-PEN BLE Manager — PyInstaller 入口脚本
避免 __main__.py 相对导入在打包后失效的问题。

用法：python tools/AINote/run_ainote.py
打包入口：pyinstaller tools/AINote/AINote.spec
"""
import sys
from pathlib import Path

# 将项目根目录加入 sys.path，使绝对导入生效
ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from tools.AINote import main

if __name__ == "__main__":
    main()
