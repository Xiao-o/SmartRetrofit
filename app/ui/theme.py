"""界面主题：深色专业监控风格 QSS。"""
from __future__ import annotations

C = {
    "bg": "#080b11",
    "panel": "#0f141d",
    "panel2": "#151c28",
    "panel3": "#1b2432",
    "border": "#232d3d",
    "border2": "#2f3d52",
    "text": "#dbe3ee",
    "sub": "#7c8899",
    "dim": "#4a5666",
    "accent": "#2f9bff",
    "accent2": "#00d4ff",
    "ok": "#32d74b",
    "warn": "#ff9f0a",
    "crit": "#ff2d55",
    "info": "#5e9eff",
}

def _font_stack() -> str:
    """QSS 里的字体族栈：Windows 微软雅黑优先，Linux 用 Noto/文泉驿兜底。

    这里刻意不探测"本机装了哪些字体"——QSS 在模块导入时就要拼好，那时
    QApplication 还没建，碰 QFontDatabase 会直接把进程 abort。写成一串族名
    最保险：Qt 会逐个试，找不到的自动跳过，末尾 sans-serif 保证中文不落方框。
    """
    fams = ["Microsoft YaHei UI", "Microsoft YaHei",
            "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei",
            "Segoe UI", "DejaVu Sans", "sans-serif"]
    return ", ".join(f'"{f}"' if " " in f else f for f in fams)


QSS = f"""
* {{ outline: 0; }}
QWidget {{
    background: transparent;
    color: {C['text']};
    font-family: {_font_stack()};
    font-size: 13px;
}}
QMainWindow, #Root {{ background: {C['bg']}; }}

#Sidebar {{ background: {C['panel']}; border-right: 1px solid {C['border']}; }}
#NavBtn {{
    background: transparent; border: none; border-radius: 8px;
    color: {C['sub']}; text-align: left; padding: 9px 14px; font-size: 13px;
}}
#NavBtn:hover {{ background: {C['panel2']}; color: {C['text']}; }}
#NavBtn:checked {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 rgba(47,155,255,0.22), stop:1 rgba(47,155,255,0.04));
    color: #ffffff; border-left: 3px solid {C['accent']};
}}
#Brand {{ color: #fff; font-size: 15px; font-weight: 700; }}
#BrandSub {{ color: {C['dim']}; font-size: 11px; }}

#Card {{ background: {C['panel']}; border: 1px solid {C['border']}; border-radius: 10px; }}
#CardT {{ background: {C['panel2']}; border: 1px solid {C['border']}; border-radius: 10px; }}
#PageTitle {{ font-size: 19px; font-weight: 700; color: #fff; }}
#PageDesc {{ color: {C['sub']}; font-size: 12px; }}

QPushButton {{
    background: {C['panel3']}; border: 1px solid {C['border2']}; border-radius: 7px;
    padding: 7px 15px; color: {C['text']};
}}
QPushButton:hover {{ background: #223047; border-color: {C['accent']}; }}
QPushButton:pressed {{ background: #1a2434; }}
QPushButton:disabled {{ color: {C['dim']}; border-color: {C['border']}; }}
QPushButton#Primary {{
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #3aa5ff, stop:1 #1f7fe0);
    border: none; color: #fff; font-weight: 600;
}}
QPushButton#Primary:hover {{ background: #4fb0ff; }}
QPushButton#Primary:disabled {{
    background: #22303f; color: {C['dim']}; font-weight: 500;
}}
QPushButton#Ghost:disabled {{ color: {C['dim']}; border-color: {C['border']}; }}
QPushButton#Danger {{ background: rgba(255,45,85,0.16); border-color: rgba(255,45,85,0.55); color: #ff6b85; }}
QPushButton#Danger:hover {{ background: rgba(255,45,85,0.3); }}
QPushButton#Ghost {{ background: transparent; border: 1px solid {C['border2']}; }}
QPushButton#Alarm {{ background: rgba(255,45,85,0.9); color: #fff; border: none; font-weight: 700; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {{
    background: {C['panel2']}; border: 1px solid {C['border2']}; border-radius: 6px;
    padding: 6px 9px; selection-background-color: {C['accent']};
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {C['accent']}; }}
QComboBox::drop-down {{ border: none; width: 18px; }}
QComboBox QAbstractItemView {{
    background: {C['panel3']}; border: 1px solid {C['border2']};
    selection-background-color: {C['accent']}; outline: none;
}}
QCheckBox {{ spacing: 7px; }}
QCheckBox::indicator {{
    width: 15px; height: 15px; border-radius: 4px;
    border: 1px solid {C['border2']}; background: {C['panel2']};
}}
QCheckBox::indicator:checked {{ background: {C['accent']}; border-color: {C['accent']}; }}

QTableWidget, QTableView {{
    background: {C['panel']}; alternate-background-color: #0c111a; font-size: 12px;
    border: 1px solid {C['border']}; border-radius: 8px;
    gridline-color: {C['border']}; selection-background-color: rgba(47,155,255,0.25);
    selection-color: #fff;
}}
QHeaderView::section {{
    background: {C['panel2']}; color: {C['sub']}; border: none;
    border-bottom: 1px solid {C['border']}; padding: 8px 6px; font-weight: 600;
}}
QTableCornerButton::section {{ background: {C['panel2']}; border: none; }}
QTableWidget::item {{ padding: 5px; }}

QScrollBar:vertical {{ background: transparent; width: 9px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #2b3a4f; border-radius: 4px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: #3d5372; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 9px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #2b3a4f; border-radius: 4px; min-width: 24px; }}

QTabWidget::pane {{ border: 1px solid {C['border']}; border-radius: 8px; top: -1px; }}
QTabBar::tab {{
    background: transparent; color: {C['sub']}; padding: 8px 18px;
    border-bottom: 2px solid transparent;
}}
QTabBar::tab:selected {{ color: {C['accent2']}; border-bottom: 2px solid {C['accent2']}; }}
QTabBar::tab:hover {{ color: {C['text']}; }}

QSplitter::handle {{ background: {C['border']}; }}
QToolTip {{
    background: {C['panel3']}; color: {C['text']}; border: 1px solid {C['border2']};
    border-radius: 5px; padding: 5px;
}}
QProgressBar {{
    background: {C['panel2']}; border: none; border-radius: 4px; height: 6px; text-align: center;
}}
QProgressBar::chunk {{ background: {C['accent']}; border-radius: 4px; }}
QGroupBox {{
    border: 1px solid {C['border']}; border-radius: 8px; margin-top: 14px; padding-top: 8px;
    font-weight: 600; color: {C['sub']};
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 5px; }}
QListWidget {{ background: {C['panel']}; border: 1px solid {C['border']}; border-radius: 8px; }}
QListWidget::item {{ padding: 8px; border-bottom: 1px solid {C['border']}; }}
QListWidget::item:selected {{ background: rgba(47,155,255,0.2); }}
"""
