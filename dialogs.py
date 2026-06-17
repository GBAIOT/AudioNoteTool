"""
AINote 录音笔蓝牙管理工具 - 对话框组件
"""

from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QVBoxLayout, QHBoxLayout,
    QLabel, QLineEdit, QFrame, QMessageBox,
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QPixmap

from .constants import COLORS, APP_NAME, APP_VERSION
from .styles import input_style


class AppConfig:
    def __init__(self):
        import os, json
        self.data = {
            "auto_connect_mac": "",
            "name_filter": "",
            "save_dir": os.path.expanduser("~"),
            "scan_duration": 8,
            "keepalive_interval": 60,
            "show_all_devices": False,
        }
        self._config_file = os.path.join(os.path.expanduser("~"), ".ai_pen_gui.json")
        self.load()

    def load(self):
        import json, os
        try:
            if os.path.exists(self._config_file):
                with open(self._config_file, "r", encoding="utf-8") as f:
                    self.data.update(json.load(f))
        except Exception:
            pass

    def save(self):
        import json
        try:
            with open(self._config_file, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


class ConnectConfigDialog(QDialog):
    def __init__(self, config: AppConfig, parent=None):
        super().__init__(parent)
        self.config = config
        self.setWindowTitle("连接管理 / 自动连接配置")
        self.setMinimumWidth(420)
        self.setStyleSheet(
            f"""
            QDialog {{ background-color: {COLORS['bg_panel']}; color: {COLORS['text_main']}; }}
            QLabel {{ color: {COLORS['text_main']}; }}
            QLineEdit {{ {input_style()} }}
        """
        )
        layout = QFormLayout(self)
        layout.setSpacing(14)
        layout.setContentsMargins(20, 20, 20, 20)

        self.mac_edit = QLineEdit(config.get("auto_connect_mac", ""))
        self.mac_edit.setPlaceholderText("例: AA:BB:CC:DD:EE:FF（留空则不自动连接）")
        self.mac_edit.setStyleSheet(input_style())

        self.scan_dur = QLineEdit(str(config.get("scan_duration", 8)))
        self.scan_dur.setStyleSheet(input_style())

        self.keepalive = QLineEdit(str(config.get("keepalive_interval", 60)))
        self.keepalive.setStyleSheet(input_style())

        layout.addRow("自动连接 MAC:", self.mac_edit)
        layout.addRow("扫描时长 (秒):", self.scan_dur)
        layout.addRow("保活间隔 (秒):", self.keepalive)

        hint = QLabel("💡 设置 MAC 后，扫描完成将自动尝试连接该设备")
        hint.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        layout.addRow(hint)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addRow(btns)

    def get_values(self):
        return {
            "auto_connect_mac": self.mac_edit.text().strip().upper(),
            "scan_duration": int(self.scan_dur.text().strip() or 8),
        }


class WifiInfoDialog(QDialog):
    def __init__(self, info: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("WiFi 连接信息")
        self.setMinimumWidth(420)
        self.setStyleSheet(f"""
            QDialog {{ background-color: {COLORS['bg_panel']}; color: {COLORS['text_main']}; }}
            QLabel {{ color: {COLORS['text_main']}; padding: 4px; }}
        """)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(20, 20, 20, 20)

        layout.addWidget(QLabel("📡  设备 WiFi 信息"))
        for label, key in [
            ("WiFi SSID", "ssid"),
            ("WiFi 密码", "wifi_password"),
            ("FTP IP", "ftp_ip"),
            ("FTP 端口", "ftp_port"),
            ("FTP 用户", "ftp_user"),
            ("FTP 密码", "ftp_password"),
        ]:
            val = info.get(key, "--")
            row = QHBoxLayout()
            row.addWidget(QLabel(f"{label}:"))
            v = QLabel(str(val))
            v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            v.setStyleSheet(f"color: {COLORS['accent2']}; font-weight: bold;")
            row.addWidget(v)
            row.addStretch()
            layout.addLayout(row)

        close_btn = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_btn.rejected.connect(self.reject)
        layout.addWidget(close_btn)


class StatusCard(QFrame):
    def __init__(self, icon: str, title: str, value: str = "--", color: str = None):
        super().__init__()
        self._color = color or COLORS["accent"]
        self.setStyleSheet(f"""
            QFrame {{
                background-color: {COLORS['bg_card']};
                border: 1px solid {COLORS['border']};
                border-left: 3px solid {self._color};
                border-radius: 8px;
                padding: 2px;
            }}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(2)

        top = QHBoxLayout()
        self._icon_lbl = QLabel(icon)
        self._icon_lbl.setStyleSheet(f"font-size: 16px; color: {self._color};")
        self._title_lbl = QLabel(title)
        self._title_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 11px;")
        top.addWidget(self._icon_lbl)
        top.addWidget(self._title_lbl)
        top.addStretch()

        self._val_lbl = QLabel(value)
        self._val_lbl.setStyleSheet(f"color: {COLORS['text_main']}; font-size: 15px; font-weight: bold;")

        layout.addLayout(top)
        layout.addWidget(self._val_lbl)

    def set_value(self, v: str):
        self._val_lbl.setText(v)


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"关于 {APP_NAME}")
        self.setModal(True)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)
        self.setMinimumSize(450, 320)
        self.setMaximumSize(450, 320)
        self._setup_ui()

    def _setup_ui(self):
        self.setStyleSheet(f"""
            QDialog {{
                background-color: {COLORS['bg_panel']};
                color: {COLORS['text_main']};
            }}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 24, 30, 24)
        layout.setSpacing(6)

        title = QLabel(APP_NAME)
        title.setStyleSheet(f"font-size: 20px; font-weight: bold; color: {COLORS['accent']};")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        ver = QLabel(f"版本: {APP_VERSION}    |    协议: V1.0.3")
        ver.setStyleSheet(f"font-size: 13px; color: {COLORS['text_muted']};")
        ver.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout.addStretch()
        layout.addWidget(title)
        layout.addWidget(ver)
        layout.addSpacing(16)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"background: {COLORS['border']}; max-height: 1px;")
        layout.addWidget(sep)
        layout.addSpacing(16)

        for txt in [
            "蓝牙录音笔管理工具",
            "支持双模 OTA（DSP + MCU）",
        ]:
            lbl = QLabel(txt)
            lbl.setStyleSheet(f"font-size: 12px; color: {COLORS['text_muted']};")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(lbl)

        layout.addSpacing(20)

        copyright_lbl = QLabel("© 2025 AI-Pen. All rights reserved.")
        copyright_lbl.setStyleSheet(f"font-size: 11px; color: {COLORS['text_muted']};")
        copyright_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(copyright_lbl)

        layout.addStretch()

        close_btn = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_btn.setStyleSheet("""
            QPushButton {
                background-color: #4a4a6a; color: #e2e8f0;
                border: none; border-radius: 4px; padding: 6px 20px;
            }
            QPushButton:hover { background-color: #5a5a7a; }
        """)
        close_btn.rejected.connect(self.reject)
        layout.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignCenter)
