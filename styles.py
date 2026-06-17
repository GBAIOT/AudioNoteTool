"""
AINote 录音笔蓝牙管理工具 - Qt 样式辅助函数
"""

from .constants import COLORS


def btn_style(color=None, text_color=None, size="normal"):
    c = color or COLORS["accent"]
    t = text_color or "#ffffff"
    pad = "6px 14px" if size == "small" else "9px 20px"
    font = "12px" if size == "small" else "13px"
    return (
        f"""
    QPushButton {{
        background-color: {c};
        color: {t};
        border: none;
        border-radius: 6px;
        padding: {pad};
        font-size: {font};
        font-weight: bold;
    }}
    QPushButton:hover {{
        background-color: {c}dd;
    }}
    QPushButton:pressed {{
        background-color: {c}bb;
    }}
    QPushButton:disabled {{
        background-color: #3d3d5c;
        color: #6b7280;
    }}
    """
    )


def label_style(color=None, bold=False, size=13):
    c = color or COLORS["text_muted"]
    w = "bold" if bold else "normal"
    return f"color: {c}; font-size: {size}px; font-weight: {w};"


def input_style():
    return f"""
    QLineEdit {{
        background-color: {COLORS['bg_input']};
        color: {COLORS['text_main']};
        border: 1px solid {COLORS['border']};
        border-radius: 6px;
        padding: 8px 10px;
        font-size: 13px;
    }}
    QLineEdit:focus {{
        border: 1px solid {COLORS['accent']};
    }}
    QLineEdit:disabled {{
        background-color: {COLORS['bg_card']};
        color: {COLORS['text_muted']};
    }}
    """


def list_style():
    return f"""
    QListWidget {{
        background-color: {COLORS['bg_card']};
        color: {COLORS['text_main']};
        border: 1px solid {COLORS['border']};
        border-radius: 8px;
        padding: 4px;
        font-size: 12px;
        outline: none;
    }}
    QListWidget::item {{
        padding: 8px 10px;
        border-radius: 6px;
        margin: 1px 0;
    }}
    QListWidget::item:selected {{
        background-color: {COLORS['selected']};
    }}
    QListWidget::item:hover {{
        background-color: {COLORS['hover']};
    }}
    """


def table_style():
    return f"""
    QTableWidget {{
        background-color: {COLORS['bg_card']};
        color: {COLORS['text_main']};
        border: 1px solid {COLORS['border']};
        border-radius: 8px;
        gridline-color: {COLORS['border']};
        font-size: 12px;
        alternate-background-color: #32324a;
    }}
    QHeaderView::section {{
        background-color: {COLORS['bg_panel']};
        color: {COLORS['text_muted']};
        border: none;
        border-bottom: 1px solid {COLORS['border']};
        padding: 6px 8px;
        font-weight: bold;
        font-size: 12px;
    }}
    QTableWidget::item {{
        padding: 4px 8px;
    }}
    QTableWidget::item:selected {{
        background-color: {COLORS['selected']};
    }}
    """


def group_style():
    return f"""
    QGroupBox {{
        background-color: {COLORS['bg_panel']};
        border: 1px solid {COLORS['border']};
        border-radius: 8px;
        margin-top: 14px;
        padding: 16px 12px 12px 12px;
        font-weight: bold;
        color: {COLORS['text_muted']};
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        padding: 2px 10px;
        color: {COLORS['accent']};
    }}
    """


def progress_style():
    return f"""
    QProgressBar {{
        background-color: {COLORS['bg_card']};
        border: 1px solid {COLORS['border']};
        border-radius: 4px;
        text-align: center;
        color: {COLORS['text_main']};
        font-size: 11px;
    }}
    QProgressBar::chunk {{
        background-color: {COLORS['accent']};
        border-radius: 3px;
    }}
    """
