"""
AI-PEN 录音笔蓝牙管理工具 - 主窗口
"""

import os, datetime, struct
from typing import Optional, List, Dict

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QSplitter, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QLineEdit, QListWidget, QListWidgetItem, QTableWidget,
    QTableWidgetItem, QHeaderView, QTextEdit, QProgressBar, QFileDialog, QDialog,
    QFormLayout, QMenuBar, QMenu, QStatusBar, QGroupBox, QTabWidget, QCheckBox,
    QAbstractItemView, QScrollArea, QSizePolicy, QComboBox, QRadioButton,
    QMessageBox, QSpinBox,
)
from PyQt6.QtCore import Qt, QTimer, QSize
from PyQt6.QtGui import QFont, QColor, QTextCursor, QAction

from .constants import COLORS, STYLE_MAIN, APP_NAME, APP_VERSION
from .styles import btn_style, group_style, progress_style, input_style, list_style, table_style
from .utils import fmt_size, fmt_dur, crc16
from .dialogs import AppConfig, StatusCard, ConnectConfigDialog, AboutDialog
from .worker import BleWorker, AsyncThread
from .mcu_ota import McuOtaThread


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.config = AppConfig()
        self.worker = BleWorker()
        self.async_thread = AsyncThread(self.worker)
        self._devices: Dict[str, dict] = {}
        self._files: List[Dict] = []
        self._current_device: Optional[dict] = None
        self._scanning = False
        self._connected = False
        self._stream_total_bytes = 0
        self._firmware_path = ""
        self._firmware_crc = None
        self._mcu_firmware_path = ""
        self._pending_wifi_ota = False
        self._pending_downloads: List[Dict] = []

        # WiFi FTP文件管理相关
        self._wifi_ftp_info: Optional[Dict] = None
        self._transfer_mode = "bluetooth"
        self._wifi_info_fetching = False

        self.async_thread.start()
        self._setup_ui()
        self._connect_signals()
        self._apply_styles()
        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
        self.resize(1280, 780)
        self.status_bar.showMessage("就绪  |  请扫描蓝牙设备")

    # ── UI 构建 ──────────────────────────────────────────────
    def _setup_ui(self):
        self._build_menubar()
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(2)
        left = self._build_left_panel()
        splitter.addWidget(left)
        right_splitter = QSplitter(Qt.Orientation.Vertical)
        right_splitter.setHandleWidth(2)
        self._func_panel = self._build_func_panel()
        right_splitter.addWidget(self._func_panel)
        log_panel = self._build_log_panel()
        right_splitter.addWidget(log_panel)
        right_splitter.setSizes([520, 220])
        splitter.addWidget(right_splitter)
        splitter.setSizes([280, 1000])
        root.addWidget(splitter)

    def _build_menubar(self):
        mb = self.menuBar()
        m_conn = mb.addMenu("🔗 连接管理")
        self._act_auto_cfg = QAction("配置自动连接 MAC...", self)
        m_conn.addAction(self._act_auto_cfg)
        m_help = mb.addMenu("❓ 帮助")
        self._act_about = QAction("ℹ️ 关于", self)
        self._act_about.triggered.connect(self._show_about)
        m_help.addAction(self._act_about)

    def _build_left_panel(self) -> QWidget:
        panel = QWidget()
        panel.setMinimumWidth(240)
        panel.setMaximumWidth(320)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(6)
        title = QLabel("🔍  蓝牙设备")
        title.setStyleSheet(f"color: {COLORS['accent']}; font-size: 14px; font-weight: bold; padding: 6px 0;")
        layout.addWidget(title)
        filter_row = QHBoxLayout()
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("过滤设备名...")
        self.filter_edit.setStyleSheet(input_style())
        self.show_all_cb = QCheckBox("全部")
        self.show_all_cb.setStyleSheet(f"color: {COLORS['text_muted']};")
        filter_row.addWidget(self.filter_edit, 1)
        filter_row.addWidget(self.show_all_cb)
        layout.addLayout(filter_row)
        scan_row = QHBoxLayout()
        self.btn_scan = QPushButton("🔍  扫描")
        self.btn_scan.setStyleSheet(btn_style(COLORS["accent"]))
        self.btn_stop = QPushButton("⏹  停止")
        self.btn_stop.setStyleSheet(btn_style(COLORS["danger"]))
        self.btn_stop.setEnabled(False)
        scan_row.addWidget(self.btn_scan)
        scan_row.addWidget(self.btn_stop)
        layout.addLayout(scan_row)
        self.scan_progress = QProgressBar()
        self.scan_progress.setRange(0, 0)
        self.scan_progress.setFixedHeight(6)
        self.scan_progress.setStyleSheet(progress_style())
        self.scan_progress.setVisible(False)
        layout.addWidget(self.scan_progress)
        self.device_list = QListWidget()
        self.device_list.setStyleSheet(list_style())
        layout.addWidget(self.device_list, 1)
        conn_row = QHBoxLayout()
        self.btn_connect = QPushButton("🔗  连接")
        self.btn_connect.setStyleSheet(btn_style(COLORS["success"]))
        self.btn_connect.setEnabled(False)
        self.btn_disconnect = QPushButton("🔌  断开")
        self.btn_disconnect.setStyleSheet(btn_style(COLORS["danger"]))
        self.btn_disconnect.setEnabled(False)
        conn_row.addWidget(self.btn_connect)
        conn_row.addWidget(self.btn_disconnect)
        layout.addLayout(conn_row)
        self.conn_status = QLabel("● 未连接")
        self.conn_status.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px; padding: 4px 0;")
        layout.addWidget(self.conn_status)
        return panel

    def _build_func_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(6, 0, 0, 0)
        layout.setSpacing(4)
        self.tab_widget = QTabWidget()
        self.tab_widget.setStyleSheet(f"""
            QTabWidget::pane {{
                background: {COLORS['bg_panel']};
                border: 1px solid {COLORS['border']};
                border-radius: 6px;
            }}
            QTabBar::tab {{
                background: {COLORS['bg_card']};
                color: {COLORS['text_muted']};
                padding: 8px 18px;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                margin-right: 2px;
                font-size: 13px;
            }}
            QTabBar::tab:selected {{
                background: {COLORS['accent']};
                color: white;
                font-weight: bold;
            }}
        """)
        self.tab_widget.addTab(self._build_device_tab(), "📟 设备信息")
        self.tab_widget.addTab(self._build_file_tab(), "📁 文件管理")
        self.tab_widget.addTab(self._build_recording_tab(), "🎤 录音控制")
        self.tab_widget.addTab(self._build_transcription_tab(), "📝 实时转录")
        self.tab_widget.addTab(self._build_ota_tab(), "🔄 DSP OTA")
        self.tab_widget.addTab(self._build_mcu_ota_tab(), "🔧 MCU OTA")
        self.tab_widget.addTab(self._build_cmd_send_tab(), "📤 指令发送")
        layout.addWidget(self.tab_widget, 1)
        return panel

    def _build_device_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        cards = QHBoxLayout()
        self.card_bat = StatusCard("🔋", "电量", "--", COLORS["success"])
        self.card_ver = StatusCard("📦", "固件版本", "--", COLORS["accent"])
        self.card_fmt = StatusCard("🎵", "音频格式", "--", COLORS["accent2"])
        self.card_storage = StatusCard("💾", "存储剩余", "--", COLORS["warning"])
        for c in [self.card_bat, self.card_ver, self.card_fmt, self.card_storage]:
            cards.addWidget(c)
        layout.addLayout(cards)
        info_group = QGroupBox("设备详细信息")
        info_group.setStyleSheet(group_style())
        info_grid = QGridLayout(info_group)
        info_grid.setSpacing(10)
        fields = [
            ("device_name", "设备名称", "--"),
            ("address", "MAC 地址", "--"),
            ("device_id", "设备 ID", "--"),
            ("version", "固件版本", "--"),
            ("battery", "电池电量", "--"),
            ("storage", "存储", "--"),
            ("audio_fmt", "音频格式", "--"),
            ("realtime_asr", "实时转录", "--"),
            ("mtu", "MTU", "--"),
            ("conn_interval", "连接间隙", "--"),
        ]
        self._info_labels = {}
        for i, (key, label, default) in enumerate(fields):
            row, col = divmod(i, 2)
            lbl = QLabel(f"{label}:")
            lbl.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
            val = QLabel(default)
            val.setStyleSheet(f"color: {COLORS['text_main']}; font-size: 12px;")
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._info_labels[key] = val
            info_grid.addWidget(lbl, row, col * 2)
            info_grid.addWidget(val, row, col * 2 + 1)
        layout.addWidget(info_group)
        btn_row = QHBoxLayout()
        self.btn_refresh_info = QPushButton("🔄  刷新信息")
        self.btn_refresh_info.setStyleSheet(btn_style(COLORS["accent"]))
        self.btn_power_off = QPushButton("🔌  关机")
        self.btn_power_off.setStyleSheet(btn_style(COLORS["danger"]))
        self.btn_reset = QPushButton("🔄  重置")
        self.btn_reset.setStyleSheet(btn_style(COLORS["warning"], "#1a1a1a"))
        for b in [self.btn_refresh_info, self.btn_power_off, self.btn_reset]:
            btn_row.addWidget(b)
        btn_row.addStretch()
        layout.addLayout(btn_row)
        layout.addStretch()
        return w

    def _build_file_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        transfer_group = QGroupBox("传输方式")
        transfer_group.setStyleSheet(group_style())
        transfer_layout = QHBoxLayout(transfer_group)
        self.rb_transfer_bluetooth = QRadioButton("🔵 蓝牙传输（稳定）")
        self.rb_transfer_bluetooth.setStyleSheet(f"color: {COLORS['text_main']};")
        self.rb_transfer_bluetooth.setChecked(True)
        self.rb_transfer_wifi = QRadioButton("📡 WiFi快传（高速，需先开启热点）")
        self.rb_transfer_wifi.setStyleSheet(f"color: {COLORS['text_main']};")
        transfer_layout.addWidget(self.rb_transfer_bluetooth)
        transfer_layout.addWidget(self.rb_transfer_wifi)
        transfer_layout.addStretch()
        layout.addWidget(transfer_group)
        self.wifi_status_group = QGroupBox("WiFi连接状态")
        self.wifi_status_group.setStyleSheet(group_style())
        wifi_status_layout = QGridLayout(self.wifi_status_group)
        wifi_status_layout.setSpacing(10)
        self.lbl_wifi_ssid = QLabel("SSID: --")
        self.lbl_wifi_ssid.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        self.lbl_wifi_password = QLabel("密码: --")
        self.lbl_wifi_password.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        self.lbl_ftp_info = QLabel("FTP: --")
        self.lbl_ftp_info.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        wifi_status_layout.addWidget(self.lbl_wifi_ssid, 0, 0)
        wifi_status_layout.addWidget(self.lbl_wifi_password, 0, 1)
        wifi_status_layout.addWidget(self.lbl_ftp_info, 1, 0, 1, 2)
        self.wifi_status_group.setVisible(False)
        layout.addWidget(self.wifi_status_group)
        toolbar = QHBoxLayout()
        self.btn_list_files = QPushButton("🔄  刷新文件列表")
        self.btn_list_files.setStyleSheet(btn_style(COLORS["accent"]))
        self.btn_download = QPushButton("⬇️  下载选中")
        self.btn_download.setStyleSheet(btn_style(COLORS["success"]))
        self.btn_download_all = QPushButton("⬇️  批量下载")
        self.btn_download_all.setStyleSheet(btn_style(COLORS["accent2"]))
        self.btn_delete = QPushButton("🗑️  删除选中")
        self.btn_delete.setStyleSheet(btn_style(COLORS["danger"]))
        self.btn_clear_all = QPushButton("🧹  清空全部")
        self.btn_clear_all.setStyleSheet(btn_style(COLORS["danger"]))
        self.btn_set_dir = QPushButton("📂  保存目录")
        self.btn_set_dir.setStyleSheet(btn_style(COLORS["bg_card"], COLORS["text_main"]))
        self.lbl_save_dir = QLabel(f"→ {self.config.get('save_dir', '~')}")
        self.lbl_save_dir.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        for w_ in [self.btn_list_files, self.btn_download, self.btn_download_all, self.btn_delete, self.btn_clear_all]:
            toolbar.addWidget(w_)
        toolbar.addWidget(self.btn_set_dir)
        toolbar.addWidget(self.lbl_save_dir, 1)
        layout.addLayout(toolbar)
        self.file_table = QTableWidget()
        self.file_table.setColumnCount(6)
        self.file_table.setHorizontalHeaderLabels(["", "文件名", "格式", "大小", "时长", "日期"])
        self.file_table.setColumnWidth(0, 30)
        self.file_table.setColumnWidth(1, 200)
        self.file_table.setColumnWidth(2, 70)
        self.file_table.setColumnWidth(3, 80)
        self.file_table.setColumnWidth(4, 70)
        self.file_table.setStyleSheet(table_style())
        self.file_table.setAlternatingRowColors(True)
        self.file_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.file_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.file_table.horizontalHeader().setStretchLastSection(True)
        self.file_table.verticalHeader().setVisible(False)
        layout.addWidget(self.file_table, 1)
        stats_row = QHBoxLayout()
        self.lbl_file_stats = QLabel("文件数: 0")
        self.lbl_file_stats.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        self.download_progress = QProgressBar()
        self.download_progress.setRange(0, 100)
        self.download_progress.setValue(0)
        self.download_progress.setFixedHeight(10)
        self.download_progress.setStyleSheet(progress_style())
        self.download_progress.setVisible(False)
        stats_row.addWidget(self.lbl_file_stats)
        stats_row.addWidget(self.download_progress, 1)
        layout.addLayout(stats_row)
        return w

    def _build_recording_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        status_group = QGroupBox("录音状态")
        status_group.setStyleSheet(group_style())
        sg = QGridLayout(status_group)
        sg.setSpacing(10)
        self.lbl_rec_status = QLabel("⏹  已停止")
        self.lbl_rec_status.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 18px; font-weight: bold;")
        self.lbl_rec_duration = QLabel("⏱  00:00:00")
        self.lbl_rec_duration.setStyleSheet(f"color: {COLORS['text_main']}; font-size: 18px; font-weight: bold;")
        self.lbl_rec_file_id = QLabel("文件ID: --")
        self.lbl_rec_file_id.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        self.lbl_rec_file_id.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.rec_level_bar = QProgressBar()
        self.rec_level_bar.setRange(0, 100)
        self.rec_level_bar.setValue(0)
        self.rec_level_bar.setFixedHeight(8)
        self.rec_level_bar.setStyleSheet(f"""
            QProgressBar {{ background: {COLORS['bg_input']}; border: none; border-radius: 4px; }}
            QProgressBar::chunk {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
                stop:0 {COLORS['success']}, stop:0.7 {COLORS['warning']}, stop:1 {COLORS['danger']});
                border-radius: 4px; }}
        """)
        lbl_level = QLabel("音量:")
        lbl_level.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 11px;")
        sg.addWidget(self.lbl_rec_status, 0, 0)
        sg.addWidget(self.lbl_rec_duration, 0, 1)
        sg.addWidget(self.lbl_rec_file_id, 1, 0, 1, 2)
        sg.addWidget(lbl_level, 2, 0)
        sg.addWidget(self.rec_level_bar, 2, 1)
        layout.addWidget(status_group)
        ctrl_group = QGroupBox("录音控制")
        ctrl_group.setStyleSheet(group_style())
        ctrl_row = QHBoxLayout(ctrl_group)
        self.btn_start_rec = QPushButton("⏺  开始录音")
        self.btn_start_rec.setStyleSheet(btn_style(COLORS["success"]))
        self.btn_start_rec.setMinimumHeight(44)
        self.btn_pause_rec = QPushButton("⏸  暂停")
        self.btn_pause_rec.setStyleSheet(btn_style(COLORS["warning"], "#1a1a1a"))
        self.btn_pause_rec.setMinimumHeight(44)
        self.btn_pause_rec.setEnabled(False)
        self.btn_resume_rec = QPushButton("▶  继续")
        self.btn_resume_rec.setStyleSheet(btn_style(COLORS["accent"]))
        self.btn_resume_rec.setMinimumHeight(44)
        self.btn_resume_rec.setEnabled(False)
        self.btn_stop_rec = QPushButton("⏹  停止录音")
        self.btn_stop_rec.setStyleSheet(btn_style(COLORS["danger"]))
        self.btn_stop_rec.setMinimumHeight(44)
        self.btn_stop_rec.setEnabled(False)
        for b in [self.btn_start_rec, self.btn_pause_rec, self.btn_resume_rec, self.btn_stop_rec]:
            ctrl_row.addWidget(b)
        layout.addWidget(ctrl_group)
        settings_group = QGroupBox("录音选项")
        settings_group.setStyleSheet(group_style())
        settings_layout = QFormLayout(settings_group)
        settings_layout.setSpacing(10)
        info_label = QLabel("💡 提示：录音停止后请手动点击“刷新文件列表”按钮查看最新录音")
        info_label.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        info_label.setWordWrap(True)
        settings_layout.addRow("", info_label)
        layout.addWidget(settings_group)
        layout.addStretch()
        self._rec_timer = QTimer()
        self._rec_timer.setInterval(1000)
        self._rec_seconds = 0
        self._rec_timer.timeout.connect(self._on_rec_tick)
        return w

    def _build_transcription_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        info_lbl = QLabel(
            "📡  实时转录模式  ——  录音同时将音频数据通过蓝牙实时传输到本机\n"
            "与普通录音的区别：普通录音仅存到设备；实时转录会同时把音频包串流到PC并收集语音识别文本。"
        )
        info_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; font-size: 12px; "
            f"background: {COLORS['bg_card']}; border-radius: 6px; padding: 10px;"
        )
        info_lbl.setWordWrap(True)
        layout.addWidget(info_lbl)

        ctrl_group = QGroupBox("控制")
        ctrl_group.setStyleSheet(group_style())
        ctrl_row = QHBoxLayout(ctrl_group)
        self.btn_start_stream = QPushButton("🔴  开始实时转录")
        self.btn_start_stream.setStyleSheet(btn_style(COLORS["success"]))
        self.btn_start_stream.setMinimumHeight(44)
        self.btn_stop_stream = QPushButton("⏹  停止")
        self.btn_stop_stream.setStyleSheet(btn_style(COLORS["danger"]))
        self.btn_stop_stream.setMinimumHeight(44)
        self.btn_stop_stream.setEnabled(False)
        self.btn_get_asr_status = QPushButton("📋  获取状态")
        self.btn_get_asr_status.setStyleSheet(btn_style(COLORS["accent"]))
        self.btn_set_stream_dir_btn = QPushButton("📂  保存目录")
        self.btn_set_stream_dir_btn.setStyleSheet(btn_style(COLORS["bg_card"], COLORS["text_main"]))
        ctrl_row.addWidget(self.btn_start_stream)
        ctrl_row.addWidget(self.btn_stop_stream)
        ctrl_row.addWidget(self.btn_get_asr_status)
        ctrl_row.addWidget(self.btn_set_stream_dir_btn)
        ctrl_row.addStretch()
        layout.addWidget(ctrl_group)

        stats_group = QGroupBox("传输统计")
        stats_group.setStyleSheet(group_style())
        stream_cards = QHBoxLayout(stats_group)
        self.card_stream_pkts = StatusCard("📦", "已收包数", "0", COLORS["accent"])
        self.card_stream_size = StatusCard("💾", "数据量", "0 B", COLORS["accent2"])
        self.card_asr_enabled = StatusCard("🎯", "ASR状态", "--", COLORS["success"])
        for c in [self.card_stream_pkts, self.card_stream_size, self.card_asr_enabled]:
            stream_cards.addWidget(c)
        layout.addWidget(stats_group)

        self.stream_progress = QProgressBar()
        self.stream_progress.setRange(0, 0)
        self.stream_progress.setFixedHeight(6)
        self.stream_progress.setStyleSheet(progress_style())
        self.stream_progress.setVisible(False)
        layout.addWidget(self.stream_progress)
        self.lbl_stream_info = QLabel("就绪")
        self.lbl_stream_info.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        layout.addWidget(self.lbl_stream_info)
        self.lbl_stream_save_dir = QLabel(f"保存至: {self.config.get('save_dir', '~')}")
        self.lbl_stream_save_dir.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        layout.addWidget(self.lbl_stream_save_dir)
        layout.addStretch()
        return w

    def _build_ota_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        warn_lbl = QLabel("⚠️  DSP OTA 固件升级（BLM7194T · audio.bin）  ——  升级过程中请勿断开连接或关闭设备！")
        warn_lbl.setStyleSheet(f"color: {COLORS['warning']}; font-weight: bold; font-size: 13px; background: {COLORS['bg_card']}; border-radius: 6px; padding: 10px;")
        warn_lbl.setWordWrap(True)
        layout.addWidget(warn_lbl)
        ver_group = QGroupBox("设备固件版本")
        ver_group.setStyleSheet(group_style())
        ver_row = QHBoxLayout(ver_group)
        self.lbl_fw_version = QLabel("当前固件版本: --")
        self.lbl_fw_version.setStyleSheet(f"color: {COLORS['text_main']}; font-size: 13px;")
        self.lbl_fw_version.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.btn_query_fw = QPushButton("🔍  查询版本")
        self.btn_query_fw.setStyleSheet(btn_style(COLORS["accent"]))
        ver_row.addWidget(self.lbl_fw_version, 1)
        ver_row.addWidget(self.btn_query_fw)
        layout.addWidget(ver_group)
        method_group = QGroupBox("升级方式")
        method_group.setStyleSheet(group_style())
        method_row = QHBoxLayout(method_group)
        self.rb_ota_bluetooth = QRadioButton("🔵  蓝牙 OTA（当前固件不支持）")
        self.rb_ota_bluetooth.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.rb_ota_bluetooth.setEnabled(False)
        self.rb_ota_wifi = QRadioButton("📡  WiFi OTA（速度快，需先开启热点）")
        self.rb_ota_wifi.setStyleSheet(f"color: {COLORS['text_main']}; font-weight: bold;")
        self.rb_ota_wifi.setChecked(True)
        method_row.addWidget(self.rb_ota_bluetooth)
        method_row.addWidget(self.rb_ota_wifi)
        method_row.addStretch()
        layout.addWidget(method_group)
        file_group = QGroupBox("固件文件（将自动重命名为 audio.bin 并通过 WiFi 上传）")
        file_group.setStyleSheet(group_style())
        file_layout = QVBoxLayout(file_group)
        file_row = QHBoxLayout()
        self.lbl_firmware_path = QLabel("未选择固件文件")
        self.lbl_firmware_path.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.lbl_firmware_path.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.btn_select_firmware = QPushButton("📂  选择固件")
        self.btn_select_firmware.setStyleSheet(btn_style(COLORS["accent"]))
        file_row.addWidget(self.lbl_firmware_path)
        file_row.addWidget(self.btn_select_firmware)
        file_layout.addLayout(file_row)
        meta_row = QHBoxLayout()
        meta_row.setSpacing(20)
        self.lbl_fw_size = QLabel("大小: --")
        self.lbl_fw_crc = QLabel("CRC16: --")
        for lbl in [self.lbl_fw_size, self.lbl_fw_crc]:
            lbl.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        meta_row.addWidget(self.lbl_fw_size)
        meta_row.addWidget(self.lbl_fw_crc)
        meta_row.addStretch()
        file_layout.addLayout(meta_row)
        layout.addWidget(file_group)
        prog_group = QGroupBox("升级进度")
        prog_group.setStyleSheet(group_style())
        pg = QVBoxLayout(prog_group)
        self.progress_ota = QProgressBar()
        self.progress_ota.setRange(0, 100)
        self.progress_ota.setValue(0)
        self.progress_ota.setStyleSheet(progress_style())
        self.progress_ota.setFixedHeight(18)
        self.progress_ota.setTextVisible(True)
        self.progress_ota.setFormat("%p%")
        self.lbl_ota_status = QLabel("就绪")
        self.lbl_ota_status.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        pg.addWidget(self.progress_ota)
        pg.addWidget(self.lbl_ota_status)
        layout.addWidget(prog_group)
        ctrl_group = QGroupBox("升级控制")
        ctrl_group.setStyleSheet(group_style())
        ctrl_row = QHBoxLayout(ctrl_group)
        self.btn_start_ota = QPushButton("🚀  开始升级")
        self.btn_start_ota.setStyleSheet(btn_style(COLORS["success"]))
        self.btn_start_ota.setMinimumHeight(44)
        ctrl_row.addWidget(self.btn_start_ota)
        ctrl_row.addStretch()
        layout.addWidget(ctrl_group)
        layout.addStretch()
        return w

    def _build_mcu_ota_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        warn_lbl = QLabel("⚠️  MCU OTA 固件升级（PY32F032 主控）  ——  升级过程中请勿发送其他蓝牙指令，设备升级完成后将自动重启！")
        warn_lbl.setStyleSheet(f"color: {COLORS['warning']}; font-weight: bold; font-size: 13px; background: {COLORS['bg_card']}; border-radius: 6px; padding: 10px;")
        warn_lbl.setWordWrap(True)
        layout.addWidget(warn_lbl)
        ver_group = QGroupBox("设备固件版本")
        ver_group.setStyleSheet(group_style())
        ver_row = QHBoxLayout(ver_group)
        self.lbl_mcu_fw_version = QLabel("当前 MCU 固件版本: --")
        self.lbl_mcu_fw_version.setStyleSheet(f"color: {COLORS['text_main']}; font-size: 13px;")
        self.lbl_mcu_fw_version.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.btn_mcu_query_fw = QPushButton("🔍  查询版本")
        self.btn_mcu_query_fw.setStyleSheet(btn_style(COLORS["accent"]))
        ver_row.addWidget(self.lbl_mcu_fw_version, 1)
        ver_row.addWidget(self.btn_mcu_query_fw)
        layout.addWidget(ver_group)
        file_group = QGroupBox("固件文件（PY32F032，mcu.bin，最大 32 KB）")
        file_group.setStyleSheet(group_style())
        file_layout = QVBoxLayout(file_group)
        file_row = QHBoxLayout()
        self.lbl_mcu_firmware_path = QLabel("未选择固件文件")
        self.lbl_mcu_firmware_path.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.lbl_mcu_firmware_path.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.btn_mcu_select_firmware = QPushButton("📂  选择固件")
        self.btn_mcu_select_firmware.setStyleSheet(btn_style(COLORS["accent"]))
        file_row.addWidget(self.lbl_mcu_firmware_path)
        file_row.addWidget(self.btn_mcu_select_firmware)
        file_layout.addLayout(file_row)
        meta_row = QHBoxLayout()
        meta_row.setSpacing(20)
        self.lbl_mcu_fw_size = QLabel("大小: --")
        self.lbl_mcu_fw_crc  = QLabel("CRC16: --")
        self.lbl_mcu_fw_type = QLabel("组件类型: 2（PY32F032）")
        for lbl in [self.lbl_mcu_fw_size, self.lbl_mcu_fw_crc, self.lbl_mcu_fw_type]:
            lbl.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        meta_row.addWidget(self.lbl_mcu_fw_size)
        meta_row.addWidget(self.lbl_mcu_fw_crc)
        meta_row.addWidget(self.lbl_mcu_fw_type)
        meta_row.addStretch()
        file_layout.addLayout(meta_row)
        layout.addWidget(file_group)
        prog_group = QGroupBox("升级进度")
        prog_group.setStyleSheet(group_style())
        pg = QVBoxLayout(prog_group)
        pg.setSpacing(6)
        self.progress_mcu_ota = QProgressBar()
        self.progress_mcu_ota.setRange(0, 100)
        self.progress_mcu_ota.setValue(0)
        self.progress_mcu_ota.setStyleSheet(progress_style())
        self.progress_mcu_ota.setFixedHeight(18)
        self.progress_mcu_ota.setTextVisible(True)
        self.progress_mcu_ota.setFormat("%p%")
        self.lbl_mcu_ota_status = QLabel("就绪")
        self.lbl_mcu_ota_status.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        phase_row = QHBoxLayout()
        phase_row.setSpacing(6)
        self._mcu_phase_labels = []
        for phase_text in ["① 查询版本", "② 文件头包", "③ 数据传输", "④ 文件尾包", "⑤ 启动升级"]:
            lbl = QLabel(phase_text)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 11px; background: {COLORS['bg_input']}; border-radius: 4px; padding: 3px 8px;")
            phase_row.addWidget(lbl)
            self._mcu_phase_labels.append(lbl)
        pg.addWidget(self.progress_mcu_ota)
        pg.addWidget(self.lbl_mcu_ota_status)
        pg.addLayout(phase_row)
        layout.addWidget(prog_group)
        ctrl_group = QGroupBox("升级控制")
        ctrl_group.setStyleSheet(group_style())
        ctrl_row = QHBoxLayout(ctrl_group)
        ctrl_row.setSpacing(10)
        self.btn_mcu_start_ota = QPushButton("🚀  开始 MCU 升级")
        self.btn_mcu_start_ota.setStyleSheet(btn_style(COLORS["success"]))
        self.btn_mcu_start_ota.setMinimumHeight(44)
        self.btn_mcu_start_ota.setEnabled(False)
        self.btn_mcu_abort_ota = QPushButton("⏹  中断升级")
        self.btn_mcu_abort_ota.setStyleSheet(btn_style(COLORS["danger"]))
        self.btn_mcu_abort_ota.setMinimumHeight(44)
        self.btn_mcu_abort_ota.setEnabled(False)
        ctrl_row.addWidget(self.btn_mcu_start_ota)
        ctrl_row.addWidget(self.btn_mcu_abort_ota)
        ctrl_row.addStretch()
        layout.addWidget(ctrl_group)
        notes = QLabel(
            "📌 注意事项：\n"
            "  • 仅支持 BLE 蓝牙传输模式（协议 0x89 command，component_type = 2）\n"
            "  • 固件限于 32 KB（PY32 APP 分区），BLE 传输约 30–60 秒\n"
            "  • 数据由 7194T 缓存至 FATFS mcu.bin 文件，0x90 触发后再经 UART1 烧录 PY32\n"
            "  • 升级完成后设备自动断开蓝牙连接并重启，属正常现象\n"
            "  • 升级过程中请勿发送任何其他 BLE 指令，避免干扰传输"
        )
        notes.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 11px; background: {COLORS['bg_input']}; border-radius: 6px; padding: 10px;")
        notes.setWordWrap(True)
        layout.addWidget(notes)
        layout.addStretch()
        return w

    def _build_cmd_send_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        tip = QLabel(
            "自定义十六进制指令调试。自动组帧：输入 cmd(+params)，工具自动加 5A/长度/CRC；"
            "原始帧：整帧原样发送。交互过程见下方通信日志。"
        )
        tip.setStyleSheet(
            f"color: {COLORS['warning']}; font-weight: bold; font-size: 13px; "
            f"background: {COLORS['bg_card']}; border-radius: 6px; padding: 10px;"
        )
        tip.setWordWrap(True)
        layout.addWidget(tip)

        mode_group = QGroupBox("发送模式")
        mode_group.setStyleSheet(group_style())
        mode_row = QHBoxLayout(mode_group)
        self.rb_cmd_auto_frame = QRadioButton("自动组帧（cmd + params）")
        self.rb_cmd_raw_frame = QRadioButton("原始十六进制帧")
        self.rb_cmd_auto_frame.setChecked(True)
        for rb in (self.rb_cmd_auto_frame, self.rb_cmd_raw_frame):
            rb.setStyleSheet(f"color: {COLORS['text_main']};")
        mode_row.addWidget(self.rb_cmd_auto_frame)
        mode_row.addWidget(self.rb_cmd_raw_frame)
        mode_row.addStretch()
        layout.addWidget(mode_group)

        ch_group = QGroupBox("写入通道")
        ch_group.setStyleSheet(group_style())
        ch_row = QHBoxLayout(ch_group)
        self.rb_cmd_fff1 = QRadioButton("FFF1（主服务，默认）")
        self.rb_cmd_ffe1 = QRadioButton("FFE1（录音服务，如 0x02/0x80）")
        self.rb_cmd_fff1.setChecked(True)
        for rb in (self.rb_cmd_fff1, self.rb_cmd_ffe1):
            rb.setStyleSheet(f"color: {COLORS['text_main']};")
        ch_row.addWidget(self.rb_cmd_fff1)
        ch_row.addWidget(self.rb_cmd_ffe1)
        ch_row.addStretch()
        layout.addWidget(ch_group)

        input_group = QGroupBox("指令内容（十六进制）")
        input_group.setStyleSheet(group_style())
        input_layout = QVBoxLayout(input_group)
        self.edit_custom_cmd = QLineEdit()
        self.edit_custom_cmd.setPlaceholderText(
            "示例：02   或   80 01 00   或原始帧 5A0302...."
        )
        self.edit_custom_cmd.setStyleSheet(
            input_style()
            + f"QLineEdit {{ font-family: Menlo, Monaco, Consolas, monospace; font-size: 14px; }}"
        )
        self.edit_custom_cmd.setMinimumHeight(40)
        input_layout.addWidget(self.edit_custom_cmd)
        ex = QLabel(
            "示例：\n"
            "  • 02              → 查询录音状态（自动组帧，建议选 FFE1）\n"
            "  • 01              → 查询电量\n"
            "  • 80 01 00        → 开始录音（自动组帧，建议选 FFE1）\n"
            "  • 5A 03 02 xx xx  → 完整原始帧（原始帧模式）"
        )
        ex.setStyleSheet(
            f"color: {COLORS['text_muted']}; font-size: 11px; "
            f"background: {COLORS['bg_input']}; border-radius: 6px; padding: 10px;"
        )
        ex.setWordWrap(True)
        input_layout.addWidget(ex)
        layout.addWidget(input_group)

        opt_group = QGroupBox("选项")
        opt_group.setStyleSheet(group_style())
        opt_row = QHBoxLayout(opt_group)
        self.cb_cmd_wait_resp = QCheckBox("等待设备应答（推荐）")
        self.cb_cmd_wait_resp.setChecked(True)
        self.cb_cmd_wait_resp.setStyleSheet(f"color: {COLORS['text_main']};")
        opt_row.addWidget(self.cb_cmd_wait_resp)
        opt_row.addStretch()
        layout.addWidget(opt_group)

        ctrl_group = QGroupBox("发送控制")
        ctrl_group.setStyleSheet(group_style())
        ctrl_col = QVBoxLayout(ctrl_group)
        ctrl_col.setSpacing(10)

        ctrl_row = QHBoxLayout()
        self.btn_send_custom_cmd = QPushButton("📤  发送指令")
        self.btn_send_custom_cmd.setStyleSheet(btn_style(COLORS["success"]))
        self.btn_send_custom_cmd.setMinimumHeight(44)
        ctrl_row.addWidget(self.btn_send_custom_cmd)
        ctrl_row.addStretch()
        ctrl_col.addLayout(ctrl_row)

        burst_row = QHBoxLayout()
        burst_row.setSpacing(8)
        lbl_n = QLabel("连续次数:")
        lbl_n.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        self.spin_cmd_burst_count = QSpinBox()
        self.spin_cmd_burst_count.setRange(1, 9999)
        self.spin_cmd_burst_count.setValue(10)
        self.spin_cmd_burst_count.setFixedWidth(90)
        self.spin_cmd_burst_count.setStyleSheet(self._cmd_spin_style())
        lbl_ms = QLabel("间隔(ms):")
        lbl_ms.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        self.spin_cmd_burst_interval = QSpinBox()
        self.spin_cmd_burst_interval.setRange(0, 60000)
        self.spin_cmd_burst_interval.setValue(100)
        self.spin_cmd_burst_interval.setSingleStep(10)
        self.spin_cmd_burst_interval.setFixedWidth(100)
        self.spin_cmd_burst_interval.setStyleSheet(self._cmd_spin_style())
        self.btn_send_custom_cmd_burst = QPushButton("🔁  连续发送")
        self.btn_send_custom_cmd_burst.setStyleSheet(btn_style(COLORS["accent"]))
        self.btn_send_custom_cmd_burst.setMinimumHeight(40)
        self.btn_stop_custom_cmd_burst = QPushButton("⏹  停止")
        self.btn_stop_custom_cmd_burst.setStyleSheet(btn_style(COLORS["danger"]))
        self.btn_stop_custom_cmd_burst.setMinimumHeight(40)
        self.btn_stop_custom_cmd_burst.setEnabled(False)
        for wdg in (
            lbl_n,
            self.spin_cmd_burst_count,
            lbl_ms,
            self.spin_cmd_burst_interval,
            self.btn_send_custom_cmd_burst,
            self.btn_stop_custom_cmd_burst,
        ):
            burst_row.addWidget(wdg)
        burst_row.addStretch()
        ctrl_col.addLayout(burst_row)
        layout.addWidget(ctrl_group)

        notes = QLabel(
            "📌 注意事项：\n"
            "  • 发送与应答会写入窗口底部「通信日志」（TX / RX）\n"
            "  • 录音相关命令（0x02 / 0x80 / 0xA4）请优先使用 FFE1 通道\n"
            "  • 连续发送：按设定次数与间隔重复同一指令，可随时点「停止」\n"
            "  • MCU/DSP OTA 进行中请勿随意发指令，避免干扰升级"
        )
        notes.setStyleSheet(
            f"color: {COLORS['text_muted']}; font-size: 11px; "
            f"background: {COLORS['bg_input']}; border-radius: 6px; padding: 10px;"
        )
        notes.setWordWrap(True)
        layout.addWidget(notes)
        layout.addStretch()
        return w

    def _build_log_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(4)
        title_row = QHBoxLayout()
        title = QLabel("📋  通信日志")
        title.setStyleSheet(f"color: {COLORS['accent']}; font-size: 13px; font-weight: bold;")
        self.btn_clear_log = QPushButton("清空")
        self.btn_clear_log.setStyleSheet(btn_style(COLORS["bg_card"], COLORS["text_muted"], "small"))
        self.btn_save_log = QPushButton("保存")
        self.btn_save_log.setStyleSheet(btn_style(COLORS["bg_card"], COLORS["text_muted"], "small"))
        title_row.addWidget(title)
        title_row.addStretch()
        title_row.addWidget(self.btn_clear_log)
        title_row.addWidget(self.btn_save_log)
        layout.addLayout(title_row)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setStyleSheet(f"""
            QTextEdit {{
                background-color: {COLORS['bg_input']};
                color: {COLORS['text_main']};
                border: 1px solid {COLORS['border']};
                border-radius: 6px;
                font-family: "Cascadia Code", "Consolas", "Fira Code", monospace;
                font-size: 12px;
                padding: 6px;
            }}
        """)
        layout.addWidget(self.log_view)
        return panel

    def _apply_styles(self):
        self.setStyleSheet(STYLE_MAIN)

    # ── 信号连接 ──────────────────────────────────────────────
    def _connect_signals(self):
        self.worker.device_found.connect(self._on_device_found)
        self.worker.scan_finished.connect(self._on_scan_finished)
        self.worker.connected.connect(self._on_connected)
        self.worker.disconnected.connect(self._on_disconnected)
        self.worker.device_info.connect(self._on_device_info)
        self.worker.file_list_ready.connect(self._on_file_list)
        self.worker.download_progress.connect(self._on_download_progress)
        self.worker.download_done.connect(self._on_download_done)
        self.worker.download_error.connect(self._on_download_error)
        self.worker.delete_done.connect(self._on_delete_done)
        self.worker.ftp_file_list_ready.connect(self._on_ftp_file_list)
        self.worker.ftp_download_done.connect(self._on_ftp_download_done)
        self.worker.ftp_download_error.connect(self._on_ftp_download_error)
        self.worker.ftp_delete_done.connect(self._on_ftp_delete_done)
        self.worker.ftp_clear_done.connect(self._on_ftp_clear_done)
        self.worker.reset_done.connect(self._on_reset_done)
        self.worker.wifi_info.connect(self._on_wifi_info)
        self.worker.wifi_config.connect(self._on_wifi_config)
        self.worker.wifi_connected.connect(self._on_wifi_connected)
        self.worker.wifi_ftp_ready.connect(self._on_wifi_ftp_ready)
        self.worker.wifi_done.connect(self._on_wifi_done)
        self.worker.transcription_status.connect(self._on_transcription_status)
        self.worker.ota_progress.connect(self._on_ota_progress)
        self.worker.ota_completed.connect(self._on_ota_completed)
        self.worker.custom_cmd_burst_done.connect(self._on_custom_cmd_burst_done)
        self.worker.log_msg.connect(self._append_log)
        self.worker.status_msg.connect(self.status_bar.showMessage)
        self.worker.wifi_dialog_requested.connect(self._on_wifi_dialog_requested)
        self.btn_scan.clicked.connect(self._do_scan)
        self.btn_stop.clicked.connect(self._do_stop_scan)
        self.btn_connect.clicked.connect(self._do_connect)
        self.btn_disconnect.clicked.connect(self._do_disconnect)
        self.device_list.itemSelectionChanged.connect(self._on_device_selected)
        self.device_list.itemDoubleClicked.connect(self._do_connect)
        self.btn_list_files.clicked.connect(self._do_list_files)
        self.btn_download.clicked.connect(self._do_download_selected)
        self.btn_download_all.clicked.connect(self._do_download_all)
        self.btn_delete.clicked.connect(self._do_delete_selected)
        self.btn_clear_all.clicked.connect(self._do_clear_all)
        self.btn_set_dir.clicked.connect(self._do_set_dir)
        self.rb_transfer_bluetooth.toggled.connect(self._on_transfer_mode_changed)
        self.btn_refresh_info.clicked.connect(self._do_refresh_info)
        self.btn_power_off.clicked.connect(self._do_power_off)
        self.btn_reset.clicked.connect(self._do_reset)
        self.btn_start_rec.clicked.connect(self._do_start_recording)
        self.btn_pause_rec.clicked.connect(self._do_pause_recording)
        self.btn_resume_rec.clicked.connect(self._do_resume_recording)
        self.btn_stop_rec.clicked.connect(self._do_stop_recording)
        self.btn_start_stream.clicked.connect(self._do_start_stream)
        self.btn_stop_stream.clicked.connect(self._do_stop_stream)
        self.btn_get_asr_status.clicked.connect(self._do_refresh_transcription)
        self.btn_query_fw.clicked.connect(self._do_query_fw_version)
        self.btn_select_firmware.clicked.connect(self._do_select_firmware)
        self.btn_start_ota.clicked.connect(self._do_start_ota)
        self.btn_mcu_query_fw.clicked.connect(self._do_mcu_query_fw_version)
        self.btn_mcu_select_firmware.clicked.connect(self._do_mcu_select_firmware)
        self.btn_mcu_start_ota.clicked.connect(self._do_mcu_start_ota)
        self.btn_mcu_abort_ota.clicked.connect(self._do_mcu_abort_ota)
        self.btn_send_custom_cmd.clicked.connect(self._do_send_custom_cmd)
        self.edit_custom_cmd.returnPressed.connect(self._do_send_custom_cmd)
        self.btn_send_custom_cmd_burst.clicked.connect(self._do_send_custom_cmd_burst)
        self.btn_stop_custom_cmd_burst.clicked.connect(self._do_stop_custom_cmd_burst)
        self.btn_clear_log.clicked.connect(self.log_view.clear)
        self.btn_save_log.clicked.connect(self._do_save_log)
        self._act_auto_cfg.triggered.connect(self._do_auto_cfg)

    # ── 扫描 ──────────────────────────────────────────────────
    def _do_scan(self):
        self._devices.clear()
        self.device_list.clear()
        self._scanning = True
        duration = float(self.config.get("scan_duration", 8))
        name_filter = self.filter_edit.text().strip()
        show_all = self.show_all_cb.isChecked()
        self.config.set("show_all_devices", show_all)
        self.btn_scan.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.scan_progress.setVisible(True)
        self._append_log("=" * 50, "info")
        self.worker.start_scan(duration, name_filter, show_all)

    def _do_stop_scan(self):
        self.worker.stop_scan()

    def _on_scan_finished(self):
        self._scanning = False
        self.btn_scan.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.scan_progress.setVisible(False)
        self._rebuild_device_list()
        auto_mac = self.config.get("auto_connect_mac", "").upper().strip()
        if auto_mac and auto_mac in self._devices:
            self._append_log(f"🔗 自动连接: {auto_mac}", "info")
            self.worker.connect_device(self._devices[auto_mac]["device"])

    def _make_device_list_item(self, info: dict) -> QListWidgetItem:
        item = QListWidgetItem()
        name = info["name"] or "Unknown"
        addr = info["address"]
        rssi = info.get("rssi", -100)
        item.setText(f"{name}\n{addr}\nRSSI: {rssi} dBm")
        item.setData(Qt.ItemDataRole.UserRole, addr)
        item.setForeground(QColor(COLORS["text_main"]))
        return item

    def _rebuild_device_list(self):
        selected_addr = None
        if self.device_list.selectedItems():
            selected_addr = self.device_list.selectedItems()[0].data(Qt.ItemDataRole.UserRole)
        self.device_list.clear()
        for info in sorted(self._devices.values(), key=lambda d: d.get("rssi", -100), reverse=True):
            self.device_list.addItem(self._make_device_list_item(info))
        if selected_addr:
            for i in range(self.device_list.count()):
                item = self.device_list.item(i)
                if item.data(Qt.ItemDataRole.UserRole) == selected_addr:
                    self.device_list.setCurrentItem(item)
                    break

    def _on_device_found(self, info: dict):
        self._devices[info["address"]] = info
        self._rebuild_device_list()

    def _on_device_selected(self):
        self.btn_connect.setEnabled(len(self.device_list.selectedItems()) > 0 and not self._connected)

    # ── 连接 ──────────────────────────────────────────────────
    def _do_connect(self, *_):
        items = self.device_list.selectedItems()
        if not items:
            return
        addr = items[0].data(Qt.ItemDataRole.UserRole)
        info = self._devices.get(addr)
        if not info:
            return
        self._append_log(f"{'='*50}\n🔗 连接到 {info['name']} [{addr}]", "info")
        self.worker.connect_device(info["device"])
        self.btn_connect.setEnabled(False)

    def _do_disconnect(self):
        self.worker.disconnect_device()

    def _on_connected(self, info: dict):
        self._connected = True
        name = info.get("device_name", self._current_device and self._current_device.get("name", "Unknown") or "Unknown")
        self.conn_status.setText(f"● 已连接: {name}")
        self.conn_status.setStyleSheet(f"color: {COLORS['success']}; font-size: 12px; padding: 4px 0;")
        self.btn_connect.setEnabled(False)
        self.btn_disconnect.setEnabled(True)
        self._append_log("✅ 连接成功", "ok")

    def _on_disconnected(self):
        self._connected = False
        self.conn_status.setText("● 未连接")
        self.conn_status.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px; padding: 4px 0;")
        self.btn_connect.setEnabled(len(self.device_list.selectedItems()) > 0)
        self.btn_disconnect.setEnabled(False)
        self._reset_info_cards()

    def _on_device_info(self, info: dict):
        bat = info.get("battery")
        self.card_bat.set_value(f"{(bat or 0)*10}%" if bat is not None else "--")
        self.card_ver.set_value(info.get("version") or "--")
        self.card_fmt.set_value(info.get("audio_fmt") or "--")
        sto = info.get("storage")
        self.card_storage.set_value(f"{sto}%" if sto is not None else "--")
        if "device_name" in info:
            self._info_labels["device_name"].setText(info["device_name"])
        if "address" in info:
            self._info_labels["address"].setText(info["address"])
        if "device_id" in info:
            device_id_hex = str(info["device_id"])
            try:
                device_id_bytes = bytes.fromhex(device_id_hex)
                ascii_chars = []
                for b in device_id_bytes:
                    if 32 <= b <= 126:
                        ascii_chars.append(chr(b))
                    else:
                        ascii_chars.append(f"\\x{b:02X}")
                device_id_ascii = "".join(ascii_chars)
                self._info_labels["device_id"].setText(device_id_ascii)
            except Exception:
                self._info_labels["device_id"].setText(device_id_hex)
        for key in ["version", "audio_fmt"]:
            if key in info:
                self._info_labels.get(key, QLabel()).setText(str(info[key]))
        if "realtime_asr" in info:
            self._info_labels["realtime_asr"].setText("已启用" if info["realtime_asr"] else "未启用")
        if bat is not None:
            self._info_labels["battery"].setText(f"{'█'*bat}{'░'*(10-bat)} {bat*10}%")
        if sto is not None:
            self._info_labels["storage"].setText(f"{sto}%")
        if "mtu" in info:
            self._info_labels["mtu"].setText(f"{info['mtu']} Bytes")
        if "conn_interval" in info:
            self._info_labels["conn_interval"].setText(f"{info['conn_interval']} ms")
        else:
            self._info_labels["conn_interval"].setText("系统自动管理")

    def _reset_info_cards(self):
        for c in [self.card_bat, self.card_ver, self.card_fmt, self.card_storage]:
            c.set_value("--")

    # ── 文件管理 ──────────────────────────────────────────────
    def _do_refresh_info(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        self.worker.refresh_info()

    def _do_set_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择保存目录", self.config.get("save_dir", os.path.expanduser("~")))
        if d:
            self.config.set("save_dir", d)
            self.lbl_save_dir.setText(f"→ {d}")

    def _on_transfer_mode_changed(self, checked: bool):
        if self.rb_transfer_bluetooth.isChecked():
            self._transfer_mode = "bluetooth"
            self.wifi_status_group.setVisible(False)
            self._append_log("📡 切换到蓝牙传输模式", "info")
        else:
            self._transfer_mode = "wifi"
            self.wifi_status_group.setVisible(True)
            if not self._connected:
                self._warn("请先连接设备")
                return
            if self._wifi_ftp_info:
                self._append_log("✅ WiFi FTP信息已存在，可直接使用", "ok")
                return
            if self._wifi_info_fetching:
                self._append_log("⏳ WiFi信息正在获取中，请稍候...", "info")
                return
            self._start_wifi_transfer_init()

    def _start_wifi_transfer_init(self):
        self._append_log("🚀 开始WiFi快传初始化流程...", "info")
        self._wifi_info_fetching = True
        self._append_log("📋 步骤1/6: 获取WiFi配置信息...", "info")
        self.worker.get_wifi_config()

    def _do_list_files(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        if self._transfer_mode == "bluetooth":
            self.worker.list_files()
        else:
            if self._wifi_ftp_info:
                self.worker.ftp_list_files(self._wifi_ftp_info)
            elif self._wifi_info_fetching:
                self._append_log("⏳ WiFi信息正在获取中，请稍候...", "info")
                QMessageBox.information(self, "请稍候", "系统正在自动开启WiFi热点并获取连接信息...\n\n请稍等片刻后再刷新文件列表。")
            else:
                self._append_log("📡 未检测到WiFi FTP信息，正在自动获取...", "info")
                self._wifi_info_fetching = True
                self.worker.set_wifi(True)

    def _on_file_list(self, files: List[Dict]):
        self._files = files
        self.file_table.setRowCount(0)
        for i, f in enumerate(files):
            self.file_table.insertRow(i)
            cb = QCheckBox()
            cb.setStyleSheet("QCheckBox { margin-left: 14px; }")
            self.file_table.setCellWidget(i, 0, cb)
            for j, val in enumerate([f["name"], f["format"], fmt_size(f["size"]), fmt_dur(f["duration"]), f["date"]]):
                item = QTableWidgetItem(str(val))
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter if j > 0 else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                self.file_table.setItem(i, j + 1, item)
        total_size = sum(f["size"] for f in files)
        total_dur = sum(f["duration"] for f in files)
        self.lbl_file_stats.setText(f"文件数: {len(files)}  |  总大小: {fmt_size(total_size)}  |  总时长: {fmt_dur(total_dur)}")

    def _on_ftp_file_list(self, files: List[Dict]):
        self._files = files
        self.file_table.setRowCount(0)
        for i, f in enumerate(files):
            self.file_table.insertRow(i)
            cb = QCheckBox()
            cb.setStyleSheet("QCheckBox { margin-left: 14px; }")
            self.file_table.setCellWidget(i, 0, cb)
            for j, val in enumerate([f["name"], f["format"], fmt_size(f["size"]), "--", f["date"]]):
                item = QTableWidgetItem(str(val))
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter if j > 0 else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                self.file_table.setItem(i, j + 1, item)
        total_size = sum(f["size"] for f in files)
        self.lbl_file_stats.setText(f"文件数: {len(files)}  |  总大小: {fmt_size(total_size)}")

    def _get_checked_files(self) -> List[Dict]:
        result = []
        for row in range(self.file_table.rowCount()):
            cb = self.file_table.cellWidget(row, 0)
            if cb and cb.isChecked():
                result.append(self._files[row])
        return result

    def _get_selected_files(self) -> List[Dict]:
        checked = self._get_checked_files()
        if checked:
            return checked
        rows = set(idx.row() for idx in self.file_table.selectedIndexes())
        return [self._files[r] for r in sorted(rows) if r < len(self._files)]

    def _check_wifi_ftp_ready(self) -> bool:
        if self._wifi_ftp_info:
            return True
        if self._wifi_info_fetching:
            self._append_log("⏳ WiFi信息正在获取中，请稍候...", "info")
            QMessageBox.information(self, "请稍候", "系统正在自动开启WiFi热点并获取连接信息...\n\n请稍等片刻后再试。")
            return False
        self._append_log("📡 未检测到WiFi FTP信息，正在自动获取...", "info")
        self._wifi_info_fetching = True
        self.worker.set_wifi(True)
        return False

    def _do_download_selected(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        files = self._get_selected_files()
        if not files:
            self._warn("请先勾选或选中要下载的文件")
            return
        save_dir = self.config.get("save_dir", os.path.expanduser("~"))
        if self._transfer_mode == "bluetooth":
            self.download_progress.setVisible(True)
            self._pending_downloads = list(self._files)
            self._do_next_download(save_dir)
        else:
            if not self._check_wifi_ftp_ready():
                return
            self.download_progress.setVisible(True)
            self._pending_downloads = list(self._files)
            self._do_next_ftp_download(save_dir)

    def _do_download_all(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        if not self._files:
            self._warn("请先刷新文件列表")
            return
        ans = QMessageBox.question(self, "批量下载", f"将下载 {len(self._files)} 个文件到:\n{self.config.get('save_dir', '~')}\n\n确认?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ans != QMessageBox.StandardButton.Yes:
            return
        save_dir = self.config.get("save_dir", os.path.expanduser("~"))
        if self._transfer_mode == "bluetooth":
            self.download_progress.setVisible(True)
            self._pending_downloads = list(self._files)
            self._do_next_download(save_dir)
        else:
            if not self._wifi_ftp_info:
                self._warn("请先获取WiFi FTP信息")
                return
            self.download_progress.setVisible(True)
            self._pending_downloads = list(self._files)
            self._do_next_ftp_download(save_dir)

    def _do_next_download(self, save_dir: str):
        if not self._pending_downloads:
            return
        fi = self._pending_downloads[0]
        self.worker.download_file(fi["name"], fi["fmt_code"], save_dir)

    def _on_download_progress(self, cur: int, total: int):
        if total > 0:
            pct = min(int(cur / total * 100), 100)
            self.download_progress.setValue(pct)
        else:
            self.download_progress.setRange(0, 0)

    def _on_download_done(self, path: str, speed: float):
        self.download_progress.setRange(0, 100)
        self.download_progress.setValue(100)
        self._append_log(f"✅ 下载完成: {os.path.basename(path)} ({speed:.1f} KB/s)", "ok")
        if hasattr(self, "_pending_downloads") and self._pending_downloads:
            self._pending_downloads.pop(0)
            if self._pending_downloads:
                save_dir = self.config.get("save_dir", os.path.expanduser("~"))
                self._do_next_download(save_dir)
            else:
                self.download_progress.setVisible(False)
                QMessageBox.information(self, "下载完成", "所有文件下载完成！")

    def _on_download_error(self, filename: str):
        self.download_progress.setVisible(False)
        self.download_progress.setRange(0, 100)
        self._pending_downloads = []

    def _do_next_ftp_download(self, save_dir: str):
        if not self._pending_downloads:
            return
        fi = self._pending_downloads[0]
        self.worker.ftp_download_file(fi["name"], self._wifi_ftp_info, save_dir)

    def _on_ftp_download_done(self, local_path: str, filename: str):
        self._append_log(f"✅ FTP下载完成: {filename}", "ok")
        if hasattr(self, "_pending_downloads") and self._pending_downloads:
            self._pending_downloads.pop(0)
            if self._pending_downloads:
                save_dir = self.config.get("save_dir", os.path.expanduser("~"))
                self._do_next_ftp_download(save_dir)
            else:
                self.download_progress.setVisible(False)
                self.download_progress.setRange(0, 100)
                self.download_progress.setValue(100)
                QMessageBox.information(self, "下载完成", "所有文件FTP下载完成！")

    def _on_ftp_download_error(self, error_msg: str, filename: str):
        self._append_log(f"❌ FTP下载失败 {filename}: {error_msg}", "err")
        self.download_progress.setVisible(False)
        self.download_progress.setRange(0, 100)
        self._pending_downloads = []

    def _do_delete_selected(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        files = self._get_selected_files()
        if not files:
            self._warn("请先勾选或选中要删除的文件")
            return
        names = "\n".join(f["name"] for f in files)
        ans = QMessageBox.question(self, "删除文件", f"确认删除以下 {len(files)} 个文件?\n\n{names}", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ans != QMessageBox.StandardButton.Yes:
            return
        if self._transfer_mode == "bluetooth":
            for fi in files:
                self.worker.delete_file(fi["name"])
        else:
            if not self._check_wifi_ftp_ready():
                return
            for fi in files:
                self.worker.ftp_delete_file(fi["name"], self._wifi_ftp_info)

    def _on_delete_done(self, filename: str, ok: bool):
        if ok:
            self.worker.list_files()

    def _on_ftp_delete_done(self, filename: str, ok: bool):
        if ok and self._wifi_ftp_info:
            self.worker.ftp_list_files(self._wifi_ftp_info)

    def _on_wifi_config(self, config: dict):
        ssid = config.get("ssid", "--")
        self._append_log(f"📋 WiFi配置获取成功 - SSID: {ssid}", "ok")
        self._append_log("📡 步骤2/6: 开启WiFi热点...", "info")
        self.worker.set_wifi(True)
        self._wifi_config_cache = config

    def _on_wifi_connected(self, success: bool, message: str):
        if success:
            self._append_log(f"✅ WiFi热点连接成功！{message}", "ok")
            self._append_log("🎉 WiFi快传初始化完成，可以开始文件传输", "ok")
            self._wifi_info_fetching = False
        else:
            self._append_log(f"❌ WiFi连接失败: {message}", "err")
            self._append_log("💡 请尝试手动连接WiFi热点后重试", "warn")
            self._wifi_info_fetching = False
            QMessageBox.warning(self, "WiFi连接失败", f"自动连接WiFi失败：{message}\n\n请手动连接到设备的WiFi热点后重试。")

    def _on_wifi_dialog_requested(self, title: str, text: str):
        """Show WiFi connection dialog on main thread (thread-safe)."""
        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Icon.Information)
        msg_box.setWindowTitle(title)
        msg_box.setText(text)
        msg_box.setStandardButtons(
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel
        )
        reply = msg_box.exec()
        self.worker.submit(self.worker._set_dialog_result(reply))

    def _on_wifi_ftp_ready(self, ftp_info: dict):
        ftp_ip = ftp_info.get("ftp_ip", "--")
        ftp_port = ftp_info.get("ftp_port", "21")
        self._append_log(f"📡 步骤5/6: FTP信息获取成功 - {ftp_ip}:{ftp_port}", "ok")
        self._wifi_ftp_info = ftp_info
        if hasattr(self, "lbl_wifi_ssid"):
            self.lbl_wifi_ssid.setText(f"SSID: {ftp_info.get('ssid', '--')}")
            self.lbl_wifi_password.setText(f"密码: {ftp_info.get('wifi_password', '--')}")
            self.lbl_ftp_info.setText(f"FTP: {ftp_ip}:{ftp_port}")
        self._append_log("✅ WiFi快传已就绪！", "ok")

    def _on_ftp_clear_done(self, ok: bool):
        if ok and self._wifi_ftp_info:
            self.worker.ftp_list_files(self._wifi_ftp_info)

    # ── WiFi ──────────────────────────────────────────────────
    def _do_wifi_info(self):
        if not self._connected:
            self._warn("请先连接设备")
            return

    def _on_wifi_done(self, action: str, ok: bool):
        if ok:
            self._append_log(f"✅ WiFi {action}成功", "ok")
            if action == "开启" and self._transfer_mode == "wifi":
                self._append_log("🔗 步骤3/6: 正在自动连接WiFi热点...", "info")
                config = getattr(self, "_wifi_config_cache", {})
                ssid = config.get("ssid", "")
                password = config.get("wifi_password", "")
                if ssid and ssid != "--":
                    self.worker.auto_connect_wifi(ssid, password)
                else:
                    self._append_log("⚠️  WiFi配置信息不完整，无法自动连接", "warn")
                    self._wifi_info_fetching = False
        else:
            self._append_log(f"❌ WiFi {action}失败", "err")
            if action == "开启":
                self._wifi_info_fetching = False
            QMessageBox.warning(self, "WiFi", f"WiFi {action}失败，请重试")

    def _do_clear_all(self):
        self.worker.get_wifi_info()

    def _on_wifi_info(self, info: dict):
        if hasattr(self, "lbl_wifi_ssid"):
            self.lbl_wifi_ssid.setText(f"SSID: {info.get('ssid', '--')}")
            self.lbl_wifi_password.setText(f"密码: {info.get('wifi_password', '--')}")
            self.lbl_ftp_info.setText(f"FTP: {info.get('ftp_ip', '--')}:{info.get('ftp_port', '21')}")
        if info.get("ftp_ip") and info.get("ftp_ip") != "--":
            self._wifi_ftp_info = info
            self._append_log("✅ WiFi FTP信息已保存，可以使用WiFi快传模式", "ok")
        if getattr(self, "_pending_wifi_ota", False):
            self._pending_wifi_ota = False
            ftp_ip = info.get("ftp_ip", "--")
            if ftp_ip == "--" or not ftp_ip:
                QMessageBox.warning(self, "WiFi OTA", "FTP 信息获取失败。\n请先在开启 WiFi 热点后重试。")
                self.btn_start_ota.setEnabled(True)
                return
            self._append_log(f"📡 FTP 信息获取成功: {ftp_ip}，开始 WiFi OTA...", "info")
            self.worker.start_ota_wifi(self._firmware_path, info)

    # ── 录音控制处理 ─────────────────────────────────────────
    def _do_start_recording(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        self.worker.start_recording()
        self.btn_start_rec.setEnabled(False)

    def _do_pause_recording(self):
        if not self._connected:
            return
        self.worker.pause_recording()
        self.btn_pause_rec.setEnabled(False)
        self.btn_resume_rec.setEnabled(True)
        self.lbl_rec_status.setText("⏸  已暂停")
        self.lbl_rec_status.setStyleSheet(f"color: {COLORS['warning']}; font-size: 18px; font-weight: bold;")
        self._rec_timer.stop()

    def _do_resume_recording(self):
        if not self._connected:
            return
        self.worker.resume_recording()
        self.btn_pause_rec.setEnabled(True)
        self.btn_resume_rec.setEnabled(False)
        self.lbl_rec_status.setText("⏺  录音中")
        self.lbl_rec_status.setStyleSheet(f"color: {COLORS['danger']}; font-size: 18px; font-weight: bold;")
        self._rec_timer.start()

    def _do_stop_recording(self):
        if not self._connected:
            return
        self.worker.stop_recording()
        self.btn_stop_rec.setEnabled(False)

    def _on_rec_tick(self):
        self._rec_seconds += 1
        h, r = divmod(self._rec_seconds, 3600)
        m, s = divmod(r, 60)
        self.lbl_rec_duration.setText(f"⏱  {h:02d}:{m:02d}:{s:02d}")

    def _on_recording_started(self, ok: bool):
        if ok:
            self.lbl_rec_status.setText("⏺  录音中")
            self.lbl_rec_status.setStyleSheet(f"color: {COLORS['danger']}; font-size: 18px; font-weight: bold;")
            self.btn_start_rec.setEnabled(False)
            self.btn_pause_rec.setEnabled(True)
            self.btn_stop_rec.setEnabled(True)
            self._rec_seconds = 0
            self._rec_timer.start()
            self._append_log("✅ 录音已开始", "ok")
        else:
            self.btn_start_rec.setEnabled(True)

    def _on_recording_stopped(self, ok: bool):
        self._rec_timer.stop()
        if ok:
            self.lbl_rec_status.setText("⏹  已停止")
            self.lbl_rec_status.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 18px; font-weight: bold;")
        self.btn_start_rec.setEnabled(True)
        self.btn_pause_rec.setEnabled(False)
        self.btn_resume_rec.setEnabled(False)
        self.btn_stop_rec.setEnabled(False)
        self.btn_start_stream.setEnabled(True)
        self.btn_stop_stream.setEnabled(False)
        self._append_log(f"{'✅' if ok else '❌'} 录音{'已停止' if ok else '停止失败'}", "ok" if ok else "err")

    # ── 实时转录处理 ─────────────────────────────────────────
    def _do_refresh_transcription(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        self.worker.get_transcription_status()

    def _do_start_stream(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        save_dir = self.config.get("save_dir", os.path.expanduser("~"))
        self.worker.start_realtime_stream(save_dir)
        self.btn_start_stream.setEnabled(False)
        self.btn_stop_stream.setEnabled(True)
        self.stream_progress.setVisible(True)
        self.lbl_stream_info.setText("🎙  实时录音中，正在接收音频流...")
        self.card_stream_pkts.set_value("0")
        self.card_stream_size.set_value("0 B")
        self._stream_total_bytes = 0

    def _do_stop_stream(self):
        self.worker.stop_realtime_stream()
        self.btn_stop_stream.setEnabled(False)
        self.btn_start_stream.setEnabled(True)
        self.stream_progress.setRange(0, 100)
        self.stream_progress.setValue(0)
        self.stream_progress.setVisible(False)
        self.lbl_stream_info.setText("⏹  实时转录已停止")

    def _do_set_stream_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择实时音频保存目录", self.config.get("save_dir", os.path.expanduser("~")))
        if d:
            self.config.set("save_dir", d)
            self.lbl_stream_save_dir.setText(f"保存至: {d}")

    def _on_transcription_status(self, status: dict):
        if "_file_id" in status:
            self.lbl_rec_file_id.setText(f"文件ID: {status['_file_id']}")
        if "_record_state" in status:
            st = status["_record_state"]
            self.lbl_rec_status.setText(f"● {st.get('state_text', '--')}")
        if "_fw_version" in status:
            ver = status["_fw_version"]
            display = ver if ver else "--"
            self.lbl_mcu_fw_version.setText(f"当前 MCU 固件版本: {display}")
        if "_dsp_version" in status:
            ver = status["_dsp_version"]
            display = ver if ver else "--"
            self.lbl_fw_version.setText(f"当前固件版本: {display}")
        if "_asr_set" in status:
            ok = status.get("_asr_ok", False)
            en = status.get("_asr_set", False)
            self.card_asr_enabled.set_value("已开启" if (ok and en) else "已关闭" if (ok and not en) else "失败")
        if "_stream_mode" in status:
            self.lbl_stream_save_dir.setText(f"保存至: {self.config.get('save_dir', '~')}")
        if "enabled" in status:
            self.card_asr_enabled.set_value("已开启" if status["enabled"] else "未开启")

    # ── OTA 升级处理 ─────────────────────────────────────────
    def _do_query_fw_version(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        self.worker.query_dsp_version()

    def _do_select_firmware(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择固件文件", "", "固件文件 (*.lwf *.hex);;所有文件 (*)")
        if not path:
            return
        self._firmware_path = path
        file_size = os.path.getsize(path)
        fw_crc = crc16(open(path, "rb").read())
        self._firmware_crc = fw_crc
        self.lbl_firmware_path.setText(f"{os.path.basename(path)}  ({fmt_size(file_size)})")
        self.lbl_firmware_path.setStyleSheet(f"color: {COLORS['accent2']};")
        self.lbl_fw_size.setText(f"大小: {fmt_size(file_size)}")
        self.lbl_fw_crc.setText(f"CRC16: 0x{fw_crc:04X}")
        self._append_log(
            f"📦 已选择固件: {os.path.basename(path)}  ({fmt_size(file_size)})  CRC16=0x{fw_crc:04X}",
            "info",
        )

    def _do_start_ota(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        if not getattr(self, "_firmware_path", "") or not os.path.exists(self._firmware_path):
            self._warn("请先选择有效的固件文件")
            return
        mode = "WiFi OTA"
        file_size = os.path.getsize(self._firmware_path)
        crc_text = f"CRC16: 0x{self._firmware_crc:04X}\n" if self._firmware_crc is not None else ""
        ans = QMessageBox.warning(self, "确认 OTA 升级",
            f"⚠️  即将开始 {mode} 升级\n\n固件: {os.path.basename(self._firmware_path)}\n大小: {fmt_size(file_size)}\n{crc_text}\n升级中请勿断开连接或关闭设备！\n确认继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.btn_start_ota.setEnabled(False)
        self.progress_ota.setValue(0)
        self.progress_ota.setRange(0, 100)
        self.lbl_ota_status.setText("准备中...")
        if self.rb_ota_bluetooth.isChecked():
            self.worker.start_ota_bluetooth(self._firmware_path)
        else:
            self._pending_wifi_ota = True
            self._append_log("📡 获取 WiFi/FTP 信息...", "info")
            self.worker.get_wifi_info()

    def _on_ota_progress(self, current: int, total: int, status_msg: str):
        if total == 0:
            data_size = 320
            total_bytes = current * data_size
            if not hasattr(self, "_stream_total_bytes"):
                self._stream_total_bytes = 0
            self._stream_total_bytes = total_bytes
            self.card_stream_pkts.set_value(str(current))
            self.card_stream_size.set_value(fmt_size(total_bytes))
            self.lbl_stream_info.setText(f"📡 已收 {current} 包 / {fmt_size(total_bytes)}")
            return
        if total > 0:
            pct = min(int(current / total * 100), 100)
            self.progress_ota.setRange(0, 100)
            self.progress_ota.setValue(pct)
        else:
            self.progress_ota.setRange(0, 0)
        self.lbl_ota_status.setText(status_msg)

    def _on_ota_completed(self, success: bool, message: str):
        self.progress_ota.setRange(0, 100)
        self.progress_ota.setValue(100 if success else 0)
        self.lbl_ota_status.setText(message)
        self.btn_start_ota.setEnabled(True)
        if success:
            QMessageBox.information(self, "OTA 升级", f"✅ {message}")
        else:
            QMessageBox.critical(self, "OTA 升级失败", f"❌ {message}")

    # ── MCU OTA（PY32F032 BLE 升级）────────────────────────────
    def _do_mcu_query_fw_version(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        self.worker.query_fw_version()
        self._append_log("🔍 [MCU OTA] 查询设备固件版本（0x88）...", "info")

    def _do_mcu_select_firmware(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 MCU 固件文件（mcu.img）", "", "固件文件 (*.img);;所有文件 (*)")
        if not path:
            return
        self._mcu_firmware_path = path
        file_size = os.path.getsize(path)
        fw_crc = crc16(open(path, "rb").read())
        self.lbl_mcu_firmware_path.setText(f"{os.path.basename(path)}  ({fmt_size(file_size)})")
        self.lbl_mcu_firmware_path.setStyleSheet(f"color: {COLORS['accent2']};")
        self.lbl_mcu_fw_size.setText(f"大小: {fmt_size(file_size)}")
        self.lbl_mcu_fw_crc.setText(f"CRC16: 0x{fw_crc:04X}")
        self.btn_mcu_start_ota.setEnabled(True)
        self._append_log(f"📦 [MCU OTA] 已选择固件: {os.path.basename(path)}  ({fmt_size(file_size)})  CRC16=0x{fw_crc:04X}", "info")

    def _do_mcu_start_ota(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        if not self._mcu_firmware_path or not os.path.exists(self._mcu_firmware_path):
            self._warn("请先选择有效的 MCU 固件文件（*.img）")
            return
        file_size = os.path.getsize(self._mcu_firmware_path)
        ans = QMessageBox.warning(self, "确认 MCU OTA 升级",
            f"⚠️  即将通过蓝牙升级 PY32F032 主控固件\n\n固件: {os.path.basename(self._mcu_firmware_path)}\n大小: {fmt_size(file_size)}\n\n升级约需 30–60 秒，期间请勿断开蓝牙或操作设备！\n确认继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.btn_mcu_start_ota.setEnabled(False)
        self.btn_mcu_abort_ota.setEnabled(True)
        self.progress_mcu_ota.setValue(0)
        self.progress_mcu_ota.setRange(0, 100)
        self.lbl_mcu_ota_status.setText("准备中...")
        self._mcu_set_phase(-1)
        self._mcu_ota_thread = McuOtaThread(self.worker, self._mcu_firmware_path)
        self._mcu_ota_thread.progress.connect(self._on_mcu_ota_progress)
        self._mcu_ota_thread.phase_changed.connect(self._on_mcu_phase_changed)
        self._mcu_ota_thread.log_msg.connect(self._append_log)
        self._mcu_ota_thread.finished.connect(self._on_mcu_ota_finished)
        self._mcu_ota_thread.start()

    def _do_mcu_abort_ota(self):
        if hasattr(self, "_mcu_ota_thread") and self._mcu_ota_thread.isRunning():
            self._mcu_ota_thread.abort()
            self._append_log("⏹ [MCU OTA] 用户请求中断升级", "warn")

    def _on_mcu_ota_progress(self, pct: int, msg: str):
        self.progress_mcu_ota.setValue(pct)
        self.lbl_mcu_ota_status.setText(msg)

    def _on_mcu_phase_changed(self, phase_idx: int):
        self._mcu_set_phase(phase_idx)

    def _mcu_set_phase(self, active: int):
        for i, lbl in enumerate(self._mcu_phase_labels):
            if i < active:
                lbl.setStyleSheet(f"color: {COLORS['success']}; font-size: 11px; background: {COLORS['bg_input']}; border-radius: 4px; padding: 3px 8px;")
            elif i == active:
                lbl.setStyleSheet(f"color: {COLORS['accent']}; font-weight: bold; font-size: 11px; background: {COLORS['selected']}; border-radius: 4px; padding: 3px 8px;")
            else:
                lbl.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 11px; background: {COLORS['bg_input']}; border-radius: 4px; padding: 3px 8px;")

    def _on_mcu_ota_finished(self, success: bool, message: str):
        self.progress_mcu_ota.setValue(100 if success else self.progress_mcu_ota.value())
        self.lbl_mcu_ota_status.setText(message)
        self.btn_mcu_start_ota.setEnabled(True)
        self.btn_mcu_abort_ota.setEnabled(False)
        if success:
            self._mcu_set_phase(5)
            QMessageBox.information(self, "MCU OTA 升级", f"✅ {message}")
            self._append_log(f"✅ [MCU OTA] 升级成功：{message}", "ok")
        else:
            QMessageBox.critical(self, "MCU OTA 升级失败", f"❌ {message}")
            self._append_log(f"❌ [MCU OTA] 升级失败：{message}", "err")

    # ── 自定义指令发送 ────────────────────────────────────────
    def _cmd_spin_style(self) -> str:
        return f"""
        QSpinBox {{
            background-color: {COLORS['bg_input']};
            color: {COLORS['text_main']};
            border: 1px solid {COLORS['border']};
            border-radius: 6px;
            padding: 6px 8px;
            font-size: 13px;
        }}
        QSpinBox:focus {{
            border: 1px solid {COLORS['accent']};
        }}
        """

    def _custom_cmd_params(self):
        text = self.edit_custom_cmd.text().strip()
        if not text:
            self._warn("请输入指令内容（十六进制）")
            return None
        return {
            "text": text,
            "raw_frame": self.rb_cmd_raw_frame.isChecked(),
            "use_ffe1": self.rb_cmd_ffe1.isChecked(),
            "wait_resp": self.cb_cmd_wait_resp.isChecked(),
        }

    def _set_cmd_burst_ui(self, running: bool):
        self._cmd_burst_running = running
        self.btn_send_custom_cmd.setEnabled(not running)
        self.btn_send_custom_cmd_burst.setEnabled(not running)
        self.btn_stop_custom_cmd_burst.setEnabled(running)
        self.spin_cmd_burst_count.setEnabled(not running)
        self.spin_cmd_burst_interval.setEnabled(not running)

    def _do_send_custom_cmd(self):
        if getattr(self, "_cmd_burst_running", False):
            return
        if not self._connected:
            self._warn("请先连接设备")
            return
        params = self._custom_cmd_params()
        if not params:
            return
        self._append_log(
            f"📤 准备发送自定义指令（{'原始帧' if params['raw_frame'] else '自动组帧'} / "
            f"{'FFE1' if params['use_ffe1'] else 'FFF1'}）: {params['text']}",
            "info",
        )
        self.worker.send_custom_hex(
            params["text"],
            raw_frame=params["raw_frame"],
            use_ffe1=params["use_ffe1"],
            wait_resp=params["wait_resp"],
        )

    def _do_send_custom_cmd_burst(self):
        if getattr(self, "_cmd_burst_running", False):
            return
        if not self._connected:
            self._warn("请先连接设备")
            return
        params = self._custom_cmd_params()
        if not params:
            return
        count = self.spin_cmd_burst_count.value()
        interval_ms = self.spin_cmd_burst_interval.value()
        self._append_log(
            f"🔁 开始连续发送 ×{count}，间隔 {interval_ms}ms "
            f"（{'原始帧' if params['raw_frame'] else '自动组帧'} / "
            f"{'FFE1' if params['use_ffe1'] else 'FFF1'}）: {params['text']}",
            "info",
        )
        self._set_cmd_burst_ui(True)
        self.worker.send_custom_hex_burst(
            params["text"],
            count=count,
            interval_ms=interval_ms,
            raw_frame=params["raw_frame"],
            use_ffe1=params["use_ffe1"],
            wait_resp=params["wait_resp"],
        )

    def _do_stop_custom_cmd_burst(self):
        self.worker.stop_custom_hex_burst()
        # 立即恢复按钮，不等待后台应答超时
        self._set_cmd_burst_ui(False)
        self._append_log("⏹ 已请求停止连续发送", "warn")

    def _on_custom_cmd_burst_done(self, ok: bool, message: str):
        if getattr(self, "_cmd_burst_running", False):
            self._set_cmd_burst_ui(False)
        self._append_log(message, "ok" if ok else "warn")

    # ── 设备控制 ──────────────────────────────────────────────
    def _do_reset(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        ans = QMessageBox.question(self, "重置设备", "确认重置设备?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ans == QMessageBox.StandardButton.Yes:
            self.worker.reset_device()

    def _on_reset_done(self, ok: bool):
        QMessageBox.information(self, "重置", f"重置 {'成功' if ok else '失败'}")

    def _do_power_off(self):
        if not self._connected:
            self._warn("请先连接设备")
            return
        ans = QMessageBox.question(self, "关机", "确认关机?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ans == QMessageBox.StandardButton.Yes:
            self.worker.power_off()

    # ── 自动连接配置 ─────────────────────────────────────────
    def _do_auto_cfg(self):
        dlg = ConnectConfigDialog(self.config, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            vals = dlg.get_values()
            for k, v in vals.items():
                self.config.set(k, v)
            self._append_log(f"✅ 配置已保存: 自动连接 MAC = {vals['auto_connect_mac'] or '(未设置)'}", "ok")

    # ── 日志 ──────────────────────────────────────────────────
    def _append_log(self, msg: str, level: str = "info"):
        color_map = {
            "tx": COLORS["log_tx"], "rx": COLORS["log_rx"],
            "ok": COLORS["log_ok"], "warn": COLORS["log_warn"],
            "err": COLORS["log_err"], "info": COLORS["log_info"],
        }
        color = color_map.get(level, COLORS["log_info"])
        ts = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
        line = f'<span style="color:{COLORS["text_muted"]}">[{ts}]</span> <span style="color:{color}">{msg}</span>'
        self.log_view.append(line)
        self.log_view.moveCursor(QTextCursor.MoveOperation.End)

    def _warn(self, msg: str):
        self._append_log(f"⚠️  {msg}", "warn")
        QMessageBox.warning(self, "警告", msg)

    def _do_save_log(self):
        path, _ = QFileDialog.getSaveFileName(self, "保存日志", "ble_log.txt", "Text (*.txt)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.log_view.toPlainText())
            self._append_log(f"日志已保存: {path}", "ok")

    def _show_about(self):
        dlg = AboutDialog(self)
        dlg.exec()
