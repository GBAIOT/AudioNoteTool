"""
AINote 录音笔蓝牙管理工具 - 常量与配色
"""

import os

# ── BLE UUID ────────────────────────────────────────────────
UUID_FFF1 = "0000fff1-0000-1000-8000-00805f9b34fb"
UUID_FFE1 = "0000ffe1-0000-1000-8000-00805f9b34fb"
UUID_FFE2 = "0000ffe2-0000-1000-8000-00805f9b34fb"

# ── 协议常量 ────────────────────────────────────────────────
FRAME_HEADER = 0x5A
TIMEOUT_SEC = 10.0
FILE_FORMAT = {0x00: "MP3", 0x01: "WAV", 0x02: "OPUSv1", 0x03: "OPUSv2"}
STORAGE_CAPACITY = {0: "1GB", 1: "2GB", 2: "4GB", 3: "8GB", 4: "16GB", 5: "32GB", 6: "64GB"}

# fmt_code → 每包音频数据大小（字节），对应固件 MP3_DATA_LEN
DATA_SIZE_MAP = {0x00: 320, 0x01: 497, 0x02: 240, 0x03: 288}

# 完整音频包大小列表 = data + 6B帧头 + 2B CRC16（用于粘包解析）
def audio_packet_sizes() -> list:
    return sorted({v + 6 + 2 for v in DATA_SIZE_MAP.values()})

# ── 应用信息 ────────────────────────────────────────────────
APP_NAME = "AINote BLE Manager"
APP_VERSION = "v1.2.0"
CONFIG_FILE = os.path.join(os.path.expanduser("~"), ".ai_pen_gui.json")

# ── 配色方案 ────────────────────────────────────────────────
COLORS = {
    "bg_dark": "#1e1e2e",
    "bg_panel": "#252535",
    "bg_card": "#2d2d45",
    "bg_input": "#1a1a2a",
    "accent": "#7c6af7",
    "accent2": "#56d4c8",
    "success": "#4ade80",
    "warning": "#facc15",
    "danger": "#f87171",
    "text_main": "#e2e8f0",
    "text_muted": "#94a3b8",
    "border": "#3d3d5c",
    "hover": "#3a3a58",
    "selected": "#4a3f8a",
    "log_tx": "#7c6af7",
    "log_rx": "#56d4c8",
    "log_ok": "#4ade80",
    "log_warn": "#facc15",
    "log_err": "#f87171",
    "log_info": "#94a3b8",
}

# ── 全局样式 ────────────────────────────────────────────────
STYLE_MAIN = f"""
QMainWindow, QWidget {{
    background-color: {COLORS['bg_dark']};
    color: {COLORS['text_main']};
    font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    font-size: 13px;
}}
QMenuBar {{
    background-color: {COLORS['bg_panel']};
    color: {COLORS['text_main']};
    border-bottom: 1px solid {COLORS['border']};
    padding: 2px;
}}
QMenuBar::item:selected {{
    background-color: {COLORS['accent']};
    border-radius: 4px;
}}
QMenu {{
    background-color: {COLORS['bg_card']};
    color: {COLORS['text_main']};
    border: 1px solid {COLORS['border']};
    border-radius: 6px;
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 20px;
    border-radius: 4px;
}}
QMenu::item:selected {{
    background-color: {COLORS['accent']};
}}
QMenu::separator {{
    height: 1px;
    background: {COLORS['border']};
    margin: 4px 8px;
}}
QStatusBar {{
    background-color: {COLORS['bg_panel']};
    color: {COLORS['text_muted']};
    border-top: 1px solid {COLORS['border']};
    font-size: 12px;
}}
QSplitter::handle {{
    background-color: {COLORS['border']};
    width: 2px;
}}
QScrollBar:vertical {{
    background: {COLORS['bg_input']};
    width: 8px;
    border-radius: 4px;
}}
QScrollBar::handle:vertical {{
    background: {COLORS['border']};
    border-radius: 4px;
    min-height: 20px;
}}
QScrollBar::handle:vertical:hover {{
    background: {COLORS['accent']};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{
    background: {COLORS['bg_input']};
    height: 8px;
    border-radius: 4px;
}}
QScrollBar::handle:horizontal {{
    background: {COLORS['border']};
    border-radius: 4px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ height: 0; }}
QToolTip {{
    background-color: {COLORS['bg_card']};
    color: {COLORS['text_main']};
    border: 1px solid {COLORS['border']};
    border-radius: 4px;
    padding: 4px 8px;
}}
"""
