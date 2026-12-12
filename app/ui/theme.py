"""界面主题：深色 / 浅色两套配色 + 6 种强调色，Win11 观感。

设计要点（改代码前先读这一段）：

1. **``C`` 必须始终是同一个 dict 对象**。全项目 13 个模块都写
   ``from .theme import C``，拿到的是引用；切主题时只能
   ``C.clear(); C.update(new)`` 原地换内容，不能 ``C = new``，
   否则各模块手里还是旧颜色。

2. **QSS 由 :func:`qss` 现算**，不再是模块常量。切主题后重新
   ``app.setStyleSheet(qss())`` 即可；已经写死在控件上的 inline 样式
   需要重建页面才能刷新（MainWindow.rebuild_ui 负责）。

3. 浅色下视频 / 缩略图仍然用深色底（``video_bg`` 两套主题相同）——
   监控画面在黑底上判读更准，这也是 Win11「照片」查看器的做法。
"""
from __future__ import annotations

import sys

# ------------------------------------------------------------------ 配色表
#: 深色（原监控专业风格，做了 Win11 化的圆角与层次）
DARK = {
    "name": "深色",
    "bg": "#080b11",
    "panel": "#0f141d",
    "panel2": "#151c28",
    "panel3": "#1b2432",
    "border": "#232d3d",
    "border2": "#2f3d52",
    "text": "#dbe3ee",
    "title": "#ffffff",
    "sub": "#7c8899",
    "dim": "#4a5666",
    "hover": "#223047",
    "pressed": "#1a2434",
    "video_bg": "#0a0e15",
    "grid": "#1b2330",
    "table_alt": "#0c111a",
    "sel_text": "#ffffff",
    "ok": "#32d74b",
    "warn": "#ff9f0a",
    "crit": "#ff2d55",
    "info": "#5e9eff",
    "dark": True,
}

#: 浅色（Win11 云母白，面板分层靠 1px 描边 + 极浅灰）
LIGHT = {
    "name": "浅色",
    "bg": "#f3f4f6",
    "panel": "#ffffff",
    "panel2": "#f7f8fa",
    "panel3": "#ffffff",
    "border": "#e3e6eb",
    "border2": "#d2d7de",
    "text": "#1a1d21",
    "title": "#0b0e12",
    "sub": "#5c6572",
    "dim": "#8b93a1",
    "hover": "#eaf2fe",
    "pressed": "#dbe7fb",
    "video_bg": "#0a0e15",
    "grid": "#dde2e9",
    "table_alt": "#f8fafc",
    "sel_text": "#0b0e12",
    "ok": "#0f9d58",
    "warn": "#c77700",
    "crit": "#d92b4b",
    "info": "#2b6cd4",
    "dark": False,
}

#: 强调色（名称 → (主色, 深一档)）；深一档用于主按钮渐变/按下态
ACCENTS = {
    "blue": ("#2f9bff", "#1573d4"),
    "teal": ("#00b7c3", "#008a94"),
    "purple": ("#8b5cf6", "#6d3fd4"),
    "green": ("#10b981", "#0a8a61"),
    "orange": ("#f59e0b", "#c47c05"),
    "rose": ("#e11d48", "#b01238"),
}
ACCENT_LABEL = {"blue": "蓝", "teal": "青", "purple": "紫",
                "green": "绿", "orange": "橙", "rose": "玫红"}
SCHEMES = {"light": "浅色", "dark": "深色", "system": "跟随系统"}

#: 当前配色（只允许原地修改，见模块文档第 1 条）
C: dict = dict(DARK)

_cur_scheme = "dark"          # light / dark（已解析，不含 system）
_cur_pref = "dark"            # 用户选的原始值：light / dark / system
_cur_accent = "blue"


# ------------------------------------------------------------------ 颜色工具
def _rgb(h: str) -> tuple:
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _hex(t: tuple) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(v)))) for v in t)


def blend(a: str, b: str, t: float) -> str:
    """a 与 b 按 t 混合（t=0 全 a，t=1 全 b）。"""
    ra, rb = _rgb(a), _rgb(b)
    return _hex(tuple(ra[i] + (rb[i] - ra[i]) * t for i in range(3)))


def rgba(h: str, alpha: float) -> str:
    r, g, b = _rgb(h)
    return f"rgba({r},{g},{b},{alpha})"


# ------------------------------------------------------------------ 系统主题
def system_is_light() -> bool:
    """读操作系统的「应用模式」。读不到就当作深色（现场机器多为暗环境）。"""
    if sys.platform == "win32":
        try:
            import winreg
            k = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
            v, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
            winreg.CloseKey(k)
            return bool(v)
        except Exception:
            return False
    try:
        import subprocess
        out = subprocess.run(
            ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
            capture_output=True, text=True, timeout=2).stdout.lower()
        if "prefer-light" in out or "default" in out:
            return True
        if "prefer-dark" in out:
            return False
    except Exception:
        pass
    return False


def resolve_scheme(scheme: str) -> str:
    """system → 按操作系统解析成 light / dark。"""
    if scheme == "system":
        return "light" if system_is_light() else "dark"
    return "light" if scheme == "light" else "dark"


def apply(scheme: str = "dark", accent: str = "blue") -> str:
    """切换主题，原地更新 ``C``。返回实际生效的 light / dark。"""
    global _cur_scheme, _cur_accent, _cur_pref
    real = resolve_scheme(scheme)
    base = dict(LIGHT if real == "light" else DARK)
    a1, a2 = ACCENTS.get(accent, ACCENTS["blue"])
    r, g, b = _rgb(a1)
    base.update({
        "accent": a1,
        "accent2": a2 if real == "dark" else a1,
        "accent_rgb": f"{r},{g},{b}",
        "accent_hi": blend(a1, "#ffffff", 0.22),
        "accent_lo": blend(a1, "#000000", 0.18),
        "accent_soft": rgba(a1, 0.22 if real == "dark" else 0.13),
        "accent_line": rgba(a1, 0.55 if real == "dark" else 0.40),
        "scheme": real,
    })
    C.clear()
    C.update(base)
    _cur_scheme, _cur_accent = real, accent if accent in ACCENTS else "blue"
    _cur_pref = scheme if scheme in SCHEMES else "dark"
    return real


def scheme() -> str:
    """实际生效的 light / dark。"""
    return _cur_scheme


def pref() -> str:
    """用户选的原始偏好：light / dark / system。"""
    return _cur_pref


def accent() -> str:
    return _cur_accent


#: 级别色的兜底值（config.SEVERITY 缺失时用）
SEV_FALLBACK = {"critical": "#ff2d55", "warning": "#ff9f0a", "info": "#5e9eff"}


def sev_color(hexcolor: str) -> str:
    """浅色主题下把过亮的级别色压深，保证白底可读；深色主题原样返回。"""
    if C.get("dark", True) or not hexcolor:
        return hexcolor
    return blend(hexcolor, "#000000", 0.28)


def is_dark() -> bool:
    return bool(C.get("dark", True))


apply("dark", "blue")           # 模块导入即有一份可用配色


# ------------------------------------------------------------------ 字体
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


# ------------------------------------------------------------------ QSS
def qss() -> str:
    """按当前 ``C`` 现算整份样式表。切主题后重新 setStyleSheet(qss())。"""
    c = C
    return f"""
* {{ outline: 0; }}
QWidget {{
    background: transparent;
    color: {c['text']};
    font-family: {_font_stack()};
    font-size: 13px;
}}
QMainWindow, #Root {{ background: {c['bg']}; }}
QDialog {{ background: {c['bg']}; }}

#Sidebar {{ background: {c['panel']}; border-right: 1px solid {c['border']}; }}
#NavGroup {{ color: {c['dim']}; font-size: 10px; font-weight: 700;
            padding: 10px 14px 4px 14px; letter-spacing: 1px; }}
#NavBtn {{
    background: transparent; border: none; border-radius: 6px;
    color: {c['sub']}; text-align: left; padding: 9px 14px; font-size: 13px;
}}
#NavBtn:hover {{ background: {c['hover']}; color: {c['text']}; }}
#NavBtn:checked {{
    background: {c['accent_soft']};
    color: {c['title']}; border-left: 3px solid {c['accent']};
    font-weight: 600;
}}
#Brand {{ color: {c['title']}; font-size: 15px; font-weight: 700; }}
#BrandSub {{ color: {c['dim']}; font-size: 11px; }}

#Card {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: 8px; }}
#CardT {{ background: {c['panel2']}; border: 1px solid {c['border']}; border-radius: 8px; }}
#PageTitle {{ font-size: 19px; font-weight: 700; color: {c['title']}; }}
#PageDesc {{ color: {c['sub']}; font-size: 12px; }}

QPushButton {{
    background: {c['panel3']}; border: 1px solid {c['border2']}; border-radius: 6px;
    padding: 7px 15px; color: {c['text']};
}}
QPushButton:hover {{ background: {c['hover']}; border-color: {c['accent_line']}; }}
QPushButton:pressed {{ background: {c['pressed']}; }}
QPushButton:disabled {{ color: {c['dim']}; border-color: {c['border']}; }}
QPushButton#Primary {{
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1,
        stop:0 {c['accent_hi']}, stop:1 {c['accent']});
    border: 1px solid {c['accent']}; color: #ffffff; font-weight: 600;
}}
QPushButton#Primary:hover {{
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1,
        stop:0 {c['accent_hi']}, stop:1 {c['accent_hi']});
}}
QPushButton#Primary:disabled {{
    background: {c['panel3']}; color: {c['dim']}; font-weight: 500;
    border: 1px solid {c['border']};
}}
QPushButton#Ghost:disabled {{ color: {c['dim']}; border-color: {c['border']}; }}
QPushButton#Danger {{
    background: {rgba(c['crit'], 0.14)}; border-color: {rgba(c['crit'], 0.5)};
    color: {c['crit']};
}}
QPushButton#Danger:hover {{ background: {rgba(c['crit'], 0.26)}; }}
QPushButton#Ghost {{ background: transparent; border: 1px solid {c['border2']}; }}
QPushButton#Alarm {{ background: {c['crit']}; color: #ffffff; border: none; font-weight: 700; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {{
    background: {c['panel2']}; border: 1px solid {c['border2']}; border-radius: 6px;
    padding: 6px 9px; selection-background-color: {c['accent']};
    selection-color: #ffffff;
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus,
QPlainTextEdit:focus, QTextEdit:focus {{ border-color: {c['accent']}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{
    color: {c['dim']}; background: {c['panel']};
}}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox::down-arrow {{ width: 0; height: 0; }}
QComboBox QAbstractItemView {{
    background: {c['panel3']}; border: 1px solid {c['border2']};
    selection-background-color: {c['accent']}; selection-color: #ffffff; outline: none;
}}
QCheckBox {{ spacing: 7px; }}
QCheckBox::indicator {{
    width: 15px; height: 15px; border-radius: 3px;
    border: 1px solid {c['border2']}; background: {c['panel2']};
}}
QCheckBox::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; }}
QCheckBox:disabled {{ color: {c['dim']}; }}

QTableWidget, QTableView {{
    background: {c['panel']}; alternate-background-color: {c['table_alt']}; font-size: 12px;
    border: 1px solid {c['border']}; border-radius: 8px;
    gridline-color: {c['border']}; selection-background-color: {c['accent_soft']};
    selection-color: {c['sel_text']};
}}
QHeaderView::section {{
    background: {c['panel2']}; color: {c['sub']}; border: none;
    border-bottom: 1px solid {c['border']}; padding: 8px 6px; font-weight: 600;
}}
QTableCornerButton::section {{ background: {c['panel2']}; border: none; }}
QTableWidget::item {{ padding: 5px; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{
    background: {blend(c['border2'], c['text'], 0.25)}; border-radius: 4px; min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{ background: {blend(c['border2'], c['text'], 0.45)}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{
    background: {blend(c['border2'], c['text'], 0.25)}; border-radius: 4px; min-width: 24px;
}}
QScrollArea {{ border: none; background: transparent; }}

QTabWidget::pane {{ border: 1px solid {c['border']}; border-radius: 8px; top: -1px; }}
QTabBar::tab {{
    background: transparent; color: {c['sub']}; padding: 8px 18px;
    border-bottom: 2px solid transparent;
}}
QTabBar::tab:selected {{ color: {c['accent']}; border-bottom: 2px solid {c['accent']}; }}
QTabBar::tab:hover {{ color: {c['text']}; }}

QSplitter::handle {{ background: {c['border']}; }}
QToolTip {{
    background: {c['panel3']}; color: {c['text']}; border: 1px solid {c['border2']};
    border-radius: 5px; padding: 5px;
}}
QProgressBar {{
    background: {c['panel2']}; border: none; border-radius: 4px; height: 6px;
    text-align: center;
}}
QProgressBar::chunk {{ background: {c['accent']}; border-radius: 4px; }}
QGroupBox {{
    border: 1px solid {c['border']}; border-radius: 8px; margin-top: 14px;
    padding-top: 8px; font-weight: 600; color: {c['sub']};
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 5px; }}
QListWidget {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: 8px; }}
QListWidget::item {{ padding: 8px; border-bottom: 1px solid {c['border']}; }}
QListWidget::item:selected {{ background: {c['accent_soft']}; color: {c['sel_text']}; }}
QMenu {{
    background: {c['panel']}; border: 1px solid {c['border2']};
    border-radius: 8px; padding: 4px;
}}
QMenu::item {{ padding: 6px 18px; border-radius: 5px; }}
QMenu::item:selected {{ background: {c['accent_soft']}; color: {c['title']}; }}
QMenu::separator {{ height: 1px; background: {c['border']}; margin: 4px 8px; }}
QSlider::groove:horizontal {{
    height: 4px; background: {c['border']}; border-radius: 2px;
}}
QSlider::handle:horizontal {{
    width: 14px; margin: -6px 0; border-radius: 7px;
    background: {c['accent']}; border: 2px solid {c['panel']};
}}
"""


#: 兼容旧的 ``from .theme import QSS``（启动时用当前配色算一次）
QSS = qss()
