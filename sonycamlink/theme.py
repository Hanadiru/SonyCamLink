"""アプリ全体の見た目（ライト/ダーク。Windows の設定に合わせて自動で切り替え）

使い方:
    apply_theme(app)               起動時に 1 回
    btn.setProperty("kind", "primary")   主ボタン（青）
    btn.setProperty("kind", "ghost")     文字だけのボタン
    lbl.setProperty("role", "muted")     補足の文字
    lbl.setProperty("role", "title")     画面の見出し
    frame.setProperty("card", True)      白いカード
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication, QWidget

LIGHT = {
    "bg": "#f4f5f7", "surface": "#ffffff", "surface2": "#f7f8fa", "border": "#e2e5e9", "border2": "#cfd4da",
    "text": "#1f2328", "muted": "#5b6470", "faint": "#8a929c",
    "accent": "#1f6feb", "accent_hover": "#1a5fd0", "accent_press": "#164fae", "accent_soft": "#e8f0fe",
    "ok": "#1a7f37", "ok_soft": "#e6f4ea", "warn": "#9a5b00", "warn_soft": "#fff4e0",
    "bad": "#c62828", "bad_soft": "#fdecea", "info": "#1565c0", "sel": "#dbe7fd",
}
DARK = {
    "bg": "#16181c", "surface": "#1f2227", "surface2": "#252930", "border": "#2f343b", "border2": "#3d434b",
    "text": "#e6e8eb", "muted": "#a3abb5", "faint": "#7d858f",
    "accent": "#3b82f6", "accent_hover": "#5592f7", "accent_press": "#2f6fd8", "accent_soft": "#1d2a40",
    "ok": "#4cc26a", "ok_soft": "#1a2e21", "warn": "#e0a040", "warn_soft": "#33280f",
    "bad": "#f06b6b", "bad_soft": "#3a1d1d", "info": "#6aa8ff", "sel": "#26385a",
}


def is_dark() -> bool:
    try:
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:
        return False


def colors() -> dict:
    return DARK if is_dark() else LIGHT


def _asset(name: str) -> str:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return (base / "assets" / name).as_posix()


def stylesheet(c: dict, dark: bool) -> str:
    chev = _asset("chevron-dark.svg" if dark else "chevron-light.svg")
    chev_up = _asset("chevron-up-dark.svg" if dark else "chevron-up-light.svg")
    check = _asset("check.svg")
    radio_on = _asset("radio-on.svg")
    return f"""
* {{ outline: 0; }}
QWidget {{ color: {c['text']}; }}
QMainWindow, QDialog, QStackedWidget > QWidget, QScrollArea > QWidget > QWidget {{ background: {c['bg']}; }}
QToolTip {{ background: {c['surface']}; color: {c['text']}; border: 1px solid {c['border2']}; padding: 5px 8px; border-radius: 6px; }}

/* ---- 見出し・文字（老眼でも読みやすい大きさ） */
QLabel[role="title"] {{ font-size: 21pt; font-weight: 700; }}
QLabel[role="hero"] {{ font-size: 18pt; font-weight: 700; }}
QLabel[role="h2"] {{ font-size: 14pt; font-weight: 700; }}
QLabel[role="h3"] {{ font-size: 12.5pt; font-weight: 700; }}
QLabel[role="lead"] {{ font-size: 12pt; }}
QLabel[role="value"] {{ font-size: 20pt; font-weight: 700; font-family: "Consolas", "Cascadia Mono", "BIZ UDGothic", monospace; }}
QLabel[role="path"] {{ font-size: 12pt; font-weight: 600; background: {c['surface2']}; border: 1px solid {c['border']};
    border-radius: 8px; padding: 8px 12px; }}
QLabel[role="note"] {{ font-size: 11.5pt; background: {c['warn_soft']}; color: {c['text']}; border-radius: 10px; padding: 12px 14px; }}
QLabel[role="brand"] {{ font-size: 16pt; font-weight: 700; color: {c['accent']}; }}
QLabel[role="side"] {{ font-size: 11.5pt; padding: 10px 12px; background: {c['surface2']}; border-radius: 10px; }}
QLabel[role="muted"] {{ color: {c['muted']}; }}
QLabel[role="faint"] {{ color: {c['faint']}; font-size: 9.5pt; }}
QLabel[role="badge"] {{ background: {c['accent']}; color: #ffffff; border-radius: 16px; font-size: 13pt;
    min-width: 32px; max-width: 32px; min-height: 32px; max-height: 32px; font-weight: 700; qproperty-alignment: AlignCenter; }}
QLabel[role="badge"][done="true"] {{ background: {c['ok']}; color: #ffffff; }}
QLabel[chip] {{ border-radius: 12px; padding: 4px 12px; font-weight: 600; }}
QLabel[chip="ok"] {{ background: {c['ok_soft']}; color: {c['ok']}; }}
QLabel[chip="warn"] {{ background: {c['warn_soft']}; color: {c['warn']}; }}
QLabel[chip="bad"] {{ background: {c['bad_soft']}; color: {c['bad']}; }}
QLabel[chip="idle"] {{ background: {c['surface2']}; color: {c['muted']}; }}
QLabel[chip="info"] {{ background: {c['accent']}; color: #ffffff; }}

/* ---- カード（グループ枠） */
QFrame[card="true"] {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 14px; }}
QFrame[card="true"][tone="accent"] {{ border: 2px solid {c['accent']}; }}
QFrame[card="true"][tone="warn"] {{ border: 2px solid {c['warn']}; background: {c['warn_soft']}; }}
QFrame[card="true"] QLabel[role="path"] {{ background: {c['surface2']}; }}
QFrame[card="true"] QLabel[role="note"] {{ background: {c['warn_soft']}; }}
QFrame[card="true"][tone="warn"] QLabel[role="note"] {{ background: {c['surface']}; }}
QFrame[sidebar="true"] {{ background: {c['surface']}; border: none; border-right: 1px solid {c['border']}; }}
QFrame[footer="true"] {{ background: {c['surface']}; border: none; border-top: 1px solid {c['border']}; }}
QGroupBox {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 12px;
    margin-top: 26px; padding: 12px 12px 10px 12px; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; left: 2px; top: 2px; padding: 0 2px;
    color: {c['text']}; }}
QGroupBox QLabel, QGroupBox QCheckBox, QGroupBox QRadioButton {{ font-weight: normal; }}
QGroupBox > QWidget {{ background: transparent; }}

/* ---- ボタン */
QPushButton {{ background: {c['surface']}; border: 1px solid {c['border2']}; border-radius: 8px;
    padding: 8px 16px; min-height: 20px; }}
QPushButton:hover {{ background: {c['surface2']}; border-color: {c['faint']}; }}
QPushButton:pressed {{ background: {c['border']}; }}
QPushButton:checked {{ background: {c['accent_soft']}; border-color: {c['accent']}; color: {c['accent']}; }}
QPushButton:disabled {{ color: {c['faint']}; background: {c['surface2']}; border-color: {c['border']}; }}
QPushButton[kind="primary"] {{ background: {c['accent']}; border: 1px solid {c['accent']}; color: #ffffff; font-weight: 600; }}
QPushButton[kind="primary"]:hover {{ background: {c['accent_hover']}; border-color: {c['accent_hover']}; }}
QPushButton[kind="primary"]:pressed {{ background: {c['accent_press']}; }}
QPushButton[kind="primary"]:disabled {{ background: {c['border2']}; border-color: {c['border2']}; color: {c['surface']}; }}
QPushButton[kind="ghost"] {{ background: transparent; border: 1px solid transparent; color: {c['accent']}; padding: 4px 8px; }}
QPushButton[kind="ghost"]:hover {{ background: {c['accent_soft']}; }}
QPushButton[btn="big"] {{ font-size: 13pt; font-weight: 600; padding: 12px 28px; border-radius: 10px; min-height: 26px; }}
/* 左のメニュー */
QPushButton[nav="true"] {{ text-align: left; font-size: 13pt; padding: 13px 16px; border: none; border-radius: 10px;
    background: transparent; color: {c['text']}; }}
QPushButton[nav="true"]:hover {{ background: {c['surface2']}; }}
QPushButton[nav="true"]:checked {{ background: {c['accent_soft']}; color: {c['accent']}; font-weight: 700; }}
/* ホームの大きなボタン（2 行） */
QPushButton[tile="true"] {{ text-align: left; padding: 0; border-radius: 14px;
    background: {c['surface']}; border: 1px solid {c['border']}; }}
QPushButton[tile="true"]:hover {{ border-color: {c['accent']}; background: {c['accent_soft']}; }}
/* 切り替えボタン（一覧 / まとめ） */
QPushButton[seg="true"] {{ font-size: 11.5pt; padding: 8px 18px; }}

/* ---- 入力 */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextBrowser, QListWidget, QTreeWidget, QTableWidget {{
    background: {c['surface']}; border: 1px solid {c['border2']}; border-radius: 8px;
    selection-background-color: {c['sel']}; selection-color: {c['text']}; }}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ padding: 5px 8px; min-height: 18px; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {{ border-color: {c['accent']}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{ color: {c['faint']}; background: {c['surface2']}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox::down-arrow {{ image: url({chev}); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {c['surface']}; border: 1px solid {c['border2']}; border-radius: 8px;
    padding: 4px; selection-background-color: {c['sel']}; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-position: top right; width: 20px; border: none; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-position: bottom right; width: 20px; border: none; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({chev_up}); width: 10px; height: 10px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({chev}); width: 10px; height: 10px; }}

QCheckBox, QRadioButton {{ spacing: 10px; }}
QFrame[card="true"] QCheckBox, QFrame[card="true"] QRadioButton {{ font-size: 12pt; padding: 3px 0; background: transparent; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border: 1px solid {c['border2']}; border-radius: 5px; background: {c['surface']}; }}
QCheckBox::indicator:hover {{ border-color: {c['accent']}; }}
QCheckBox::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; image: url({check}); }}
QCheckBox::indicator:disabled {{ background: {c['surface2']}; border-color: {c['border']}; }}
QCheckBox::indicator:checked:disabled {{ background: {c['border2']}; }}
QCheckBox:disabled, QRadioButton:disabled {{ color: {c['faint']}; }}
QRadioButton::indicator {{ width: 18px; height: 18px; border: 1px solid {c['border2']}; border-radius: 9px; background: {c['surface']}; }}
QRadioButton::indicator:hover {{ border-color: {c['accent']}; }}
QRadioButton::indicator:checked {{ border: none; background: transparent; image: url({radio_on}); }}

/* ---- タブ */
QTabWidget::pane {{ border: none; border-top: 1px solid {c['border']}; top: -1px; background: {c['bg']}; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{ background: transparent; border: none; border-bottom: 2px solid transparent;
    padding: 9px 14px; margin-right: 2px; color: {c['muted']}; }}
QTabBar::tab:hover {{ color: {c['text']}; }}
QTabBar::tab:selected {{ color: {c['text']}; border-bottom-color: {c['accent']}; font-weight: 600; }}
QGroupBox QTabWidget::pane {{ background: transparent; }}
QGroupBox QTabWidget > QStackedWidget, QGroupBox QTabWidget > QStackedWidget > QWidget {{ background: transparent; }}
QGroupBox QTabBar::tab {{ padding: 6px 10px; }}

/* ---- 表・一覧 */
QTableWidget, QTreeWidget, QListWidget {{ alternate-background-color: {c['surface2']}; gridline-color: {c['border']}; }}
QHeaderView::section {{ background: {c['surface']}; color: {c['muted']}; border: none;
    border-bottom: 1px solid {c['border']}; padding: 6px 8px; font-weight: 600; }}
QTableWidget::item {{ padding: 2px 6px; }}
QTableCornerButton::section {{ background: {c['surface']}; border: none; }}

/* ---- 進捗・スクロール */
QProgressBar {{ background: {c['border']}; border: none; border-radius: 5px; max-height: 10px; text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {c['accent']}; border-radius: 5px; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {c['border2']}; border-radius: 3px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {c['faint']}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {c['border2']}; border-radius: 3px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QAbstractScrollArea::corner {{ background: transparent; border: none; }}
QSplitter::handle {{ background: transparent; width: 8px; }}
QStatusBar {{ background: {c['surface']}; border-top: 1px solid {c['border']}; color: {c['muted']}; }}
QStatusBar::item {{ border: none; }}
QMenu {{ background: {c['surface']}; border: 1px solid {c['border2']}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 6px; }}
QMenu::item:selected {{ background: {c['sel']}; }}
QMessageBox {{ background: {c['surface']}; }}
"""


def _palette(c: dict) -> QPalette:
    p = QPalette()
    for role, key in ((QPalette.Window, "bg"), (QPalette.Base, "surface"), (QPalette.AlternateBase, "surface2"),
                      (QPalette.Button, "surface"), (QPalette.Text, "text"), (QPalette.WindowText, "text"),
                      (QPalette.ButtonText, "text"), (QPalette.ToolTipBase, "surface"), (QPalette.ToolTipText, "text"),
                      (QPalette.Highlight, "sel"), (QPalette.HighlightedText, "text"), (QPalette.Link, "accent"),
                      (QPalette.PlaceholderText, "faint")):
        p.setColor(role, QColor(c[key]))
    p.setColor(QPalette.Disabled, QPalette.Text, QColor(c["faint"]))
    p.setColor(QPalette.Disabled, QPalette.WindowText, QColor(c["faint"]))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(c["faint"]))
    return p


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    f = QFont()
    f.setFamilies(["Segoe UI Variable Text", "Segoe UI", "Yu Gothic UI", "Meiryo UI", "Noto Sans CJK JP", "sans-serif"])
    f.setPointSizeF(10.5)
    app.setFont(f)

    def refresh(*_a):
        c = colors()
        app.setPalette(_palette(c))
        app.setStyleSheet(stylesheet(c, is_dark()))
        for w in app.topLevelWidgets():
            for child in [w, *w.findChildren(QWidget)]:
                if hasattr(child, "on_theme_changed"):
                    child.on_theme_changed()
    refresh()
    try:
        QGuiApplication.styleHints().colorSchemeChanged.connect(refresh)
    except AttributeError:
        pass


def repolish(w: QWidget) -> None:
    """動的プロパティ（chip など）を変えた後に見た目を更新"""
    st = w.style()
    st.unpolish(w)
    st.polish(w)
