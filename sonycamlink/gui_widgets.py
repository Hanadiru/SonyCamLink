"""メインウィンドウから使う部品: カメラ別アカウント・接続診断・サムネイル一覧・統計"""
from __future__ import annotations

import html
import ipaddress
import queue
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QObject, QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListView, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QStackedWidget, QTableWidget, QTableWidgetItem, QTextBrowser, QToolTip,
    QVBoxLayout, QWidget,
)

from . import APP_NAME, winsetup
from .config import generate_password
from .ftp_server import PW_MIN, USER_MAX, safe_folder_name, validate_credentials

MASK = "●●●●●●●●"


def fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _row(*widgets, stretch: bool = False) -> QWidget:
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    for x in widgets:
        h.addWidget(x)
    if stretch:
        h.addStretch(1)
    return w


# ============================================================================ ⑩ カメラ別アカウント
class CredentialsDialog(QDialog):
    """カメラが FTP サーバーにログインするユーザー名とパスワードを自分で決める"""

    def __init__(self, parent: QWidget, user: str, password: str, other_users=(), camera: str = ""):
        super().__init__(parent)
        self.setWindowTitle("ユーザー名とパスワード" + (f" — {camera}" if camera else ""))
        self.setMinimumWidth(460)
        self._others = [u for u in other_users if u]
        self._orig = (user, password)
        v = QVBoxLayout(self)
        v.setSpacing(10)
        intro = QLabel("カメラが PC にログインするときのユーザー名とパスワードです。"
                       "ここで変えたら、<b>カメラ側にも同じ値を入力し直してください</b>。")
        intro.setWordWrap(True)
        v.addWidget(intro)
        g = QGridLayout()
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(8)
        self.ed_user = QLineEdit(user)
        self.ed_user.setMaxLength(USER_MAX)
        self.ed_pw = QLineEdit(password)
        self.ed_pw2 = QLineEdit(password)
        for e in (self.ed_pw, self.ed_pw2):
            e.setEchoMode(QLineEdit.Password)
            e.setMaxLength(64)
        self.cb_show = QCheckBox("表示")
        self.cb_show.toggled.connect(self._toggle_show)
        b_gen = QPushButton("自動生成")
        b_gen.setToolTip("推測されにくい 12 文字のパスワードを作ります（紛らわしい 0/O・1/l/I は使いません）")
        b_gen.clicked.connect(self._generate)
        g.addWidget(QLabel("ユーザー名"), 0, 0)
        g.addWidget(self.ed_user, 0, 1, 1, 3)
        g.addWidget(QLabel("パスワード"), 1, 0)
        g.addWidget(self.ed_pw, 1, 1)
        g.addWidget(self.cb_show, 1, 2)
        g.addWidget(b_gen, 1, 3)
        self.lb_pw2 = QLabel("パスワード（確認）")
        g.addWidget(self.lb_pw2, 2, 0)
        g.addWidget(self.ed_pw2, 2, 1, 1, 3)
        g.setColumnStretch(1, 1)
        v.addLayout(g)
        rule = QLabel(f"使える文字: 半角英数字と記号（カメラのキーボードで入力できるもの）。"
                      f"パスワードは {PW_MIN} 文字以上。大文字と小文字は区別されます。")
        rule.setWordWrap(True)
        rule.setProperty("role", "faint")
        v.addWidget(rule)
        self.lb_err = QLabel()
        self.lb_err.setWordWrap(True)
        self.lb_err.setProperty("role", "muted")
        v.addWidget(self.lb_err)
        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.button(QDialogButtonBox.Ok).setText("保存")
        self.bb.button(QDialogButtonBox.Cancel).setText("キャンセル")
        self.bb.button(QDialogButtonBox.Ok).setProperty("kind", "primary")
        self.bb.accepted.connect(self._accept)
        self.bb.rejected.connect(self.reject)
        v.addWidget(self.bb)
        for e in (self.ed_user, self.ed_pw, self.ed_pw2):
            e.textChanged.connect(self._check)
        self._check()

    def values(self) -> tuple[str, str]:
        return self.ed_user.text().strip(), self.ed_pw.text()

    def changed(self) -> bool:
        return self.values() != self._orig

    def errors(self) -> list[str]:
        user, pw = self.values()
        errs = validate_credentials(user, pw, self._others)
        if not self.cb_show.isChecked() and pw != self.ed_pw2.text():
            errs.append("確認用のパスワードが一致しません。")
        return errs

    def _toggle_show(self, on: bool) -> None:
        self.ed_pw.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password)
        # 表示中は打ち間違いを目で確認できるので、確認欄は不要
        self.ed_pw2.setVisible(not on)
        self.lb_pw2.setVisible(not on)
        self._check()

    def _generate(self) -> None:
        pw = generate_password(12)
        self.ed_pw.setText(pw)
        self.ed_pw2.setText(pw)
        self.cb_show.setChecked(True)

    def _check(self, *_a) -> None:
        errs = self.errors()
        self.lb_err.setText("<br>".join(html.escape(e) for e in errs))
        self.lb_err.setVisible(bool(errs))
        self.bb.button(QDialogButtonBox.Ok).setEnabled(not errs)

    def _accept(self) -> None:
        if not self.errors():
            self.accept()


class CameraAccountsDialog(QDialog):
    """カメラごとにユーザー名/パスワード・受信サブフォルダ・接続元 IP を分ける。
    1 台を紛失しても、そのアカウントだけ無効化すれば他のカメラは使い続けられる。"""
    COLS = ["有効", "カメラ名", "ユーザー名", "パスワード", "受信サブフォルダ", "接続元IP（任意）"]

    def __init__(self, parent: QWidget, accounts: list[dict]):
        super().__init__(parent)
        self.setWindowTitle("カメラ別アカウント")
        self.resize(820, 360)
        self._pw = [a.get("password", "") for a in accounts]
        v = QVBoxLayout(self)
        lb = QLabel("カメラごとに別のアカウントを使うと、受信フォルダが分かれ（{camera} でフォルダ分けに使えます）、"
                    "紛失・売却したカメラだけを無効にできます。接続元IPを入れると、そのIP以外からはログインできません。")
        lb.setWordWrap(True)
        v.addWidget(lb)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Stretch)
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        v.addWidget(self.table, 1)
        for a in accounts:
            self._append(a)
        self.cb_show = QCheckBox("パスワードを表示")
        self.cb_show.toggled.connect(self._refresh_pw)
        b_add = QPushButton("追加")
        b_add.clicked.connect(self._add)
        b_del = QPushButton("削除")
        b_del.clicked.connect(self._delete)
        b_set = QPushButton("ユーザー名・パスワードを設定…")
        b_set.clicked.connect(self._set_credentials)
        b_gen = QPushButton("選択行のパスワードを再生成")
        b_gen.clicked.connect(self._regen)
        v.addWidget(_row(b_add, b_del, b_set, b_gen, self.cb_show, stretch=True))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Cancel).setText("キャンセル")
        bb.accepted.connect(self._validate)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.table.itemChanged.connect(self._on_changed)

    def _append(self, a: dict) -> None:
        r = self.table.rowCount()
        self.table.blockSignals(True)
        self.table.insertRow(r)
        chk = QTableWidgetItem()
        chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        chk.setCheckState(Qt.Checked if a.get("enabled", True) else Qt.Unchecked)
        self.table.setItem(r, 0, chk)
        for c, key in ((1, "name"), (2, "user"), (4, "folder"), (5, "allowed_ip")):
            self.table.setItem(r, c, QTableWidgetItem(str(a.get(key, ""))))
        self.table.setItem(r, 3, QTableWidgetItem())
        self.table.blockSignals(False)
        self._refresh_pw()

    def _refresh_pw(self, *_a) -> None:
        show = self.cb_show.isChecked() if hasattr(self, "cb_show") else False
        self.table.blockSignals(True)
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 3)
            it.setText(self._pw[r] if show else MASK)
            flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
            it.setFlags(flags | Qt.ItemIsEditable if show else flags)
        self.table.blockSignals(False)

    def _on_changed(self, it: QTableWidgetItem) -> None:
        if it.column() == 3 and self.cb_show.isChecked():
            self._pw[it.row()] = it.text()

    def _add(self) -> None:
        n = self.table.rowCount() + 1
        users = {self.table.item(r, 2).text() for r in range(self.table.rowCount())}
        user = next(f"camera{i}" for i in range(n, n + 1000) if f"camera{i}" not in users)
        self._pw.append(generate_password(12))
        self._append({"name": f"カメラ{n}", "user": user, "folder": user, "enabled": True})

    def _delete(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedItems()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)
            del self._pw[r]

    def _set_credentials(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedItems()}) or ([0] if self.table.rowCount() == 1 else [])
        if not rows:
            QMessageBox.information(self, APP_NAME, "設定するカメラの行を選んでください。")
            return
        r = rows[0]
        others = [self.table.item(i, 2).text().strip() for i in range(self.table.rowCount()) if i != r]
        dlg = CredentialsDialog(self, self.table.item(r, 2).text().strip(), self._pw[r], others,
                                self.table.item(r, 1).text().strip())
        if dlg.exec():
            user, pw = dlg.values()
            self.table.item(r, 2).setText(user)
            self._pw[r] = pw
            self._refresh_pw()

    def _regen(self) -> None:
        for r in {i.row() for i in self.table.selectedItems()}:
            self._pw[r] = generate_password(12)
        self._refresh_pw()

    def accounts(self) -> list[dict]:
        out = []
        for r in range(self.table.rowCount()):
            t = lambda c: self.table.item(r, c).text().strip()  # noqa: E731
            out.append({"name": t(1) or t(2), "user": t(2), "password": self._pw[r],
                        "folder": safe_folder_name(t(4)), "allowed_ip": t(5),
                        "enabled": self.table.item(r, 0).checkState() == Qt.Checked})
        return out

    def _validate(self) -> None:
        accts = self.accounts()
        errs = []
        if not any(a["enabled"] for a in accts):
            errs.append("有効なカメラが 1 台もありません。")
        users = [a["user"] for a in accts]
        if len(set(users)) != len(users):
            errs.append("ユーザー名が重複しています。")
        for a in accts:
            errs += [f"{a['name'] or '（名前なし）'}: {e}" for e in validate_credentials(a["user"], a["password"])]
            if a["allowed_ip"]:
                try:
                    ipaddress.ip_network(a["allowed_ip"], strict=False)
                except ValueError:
                    errs.append(f"{a['name']}: 接続元IPの形式が不正です（例: 192.168.1.50）。")
        if errs:
            QMessageBox.warning(self, APP_NAME, "\n".join(errs))
            return
        self.accept()


# ============================================================================ ① 接続診断
class _DiagBridge(QObject):
    progress = Signal(str)
    done = Signal(object)


class DiagnosticsDialog(QDialog):
    ICON = {"ok": "✔", "info": "ℹ", "warn": "⚠", "error": "✖"}
    COLOR = {"ok": "#1a7f37", "info": "#555555", "warn": "#b35900", "error": "#c62828"}
    ACTIONS = {"start_ftp": "FTPサーバーを開始", "firewall": "ファイアウォールを設定（管理者）",
               "private": "プライベートネットワークにする（管理者）", "unban": "ブロックを解除",
               "create_ca": "証明書を作成", "open_trace": "記録のフォルダを開く"}

    def __init__(self, parent: QWidget, make_context: Callable, actions: dict[str, Callable]):
        super().__init__(parent)
        self.setWindowTitle("接続診断")
        self.resize(720, 540)
        self.make_context = make_context
        self.actions = actions
        self.bridge = _DiagBridge()
        self.bridge.progress.connect(lambda s: self.lb.setText(s))
        self.bridge.done.connect(self._show)
        v = QVBoxLayout(self)
        self.lb = QLabel()
        self.lb.setWordWrap(True)
        v.addWidget(self.lb)
        self.view = QTextBrowser()
        self.view.setOpenLinks(False)
        v.addWidget(self.view, 1)
        self.btn_bar = QHBoxLayout()
        v.addLayout(self.btn_bar)
        self.b_run = QPushButton("再診断")
        self.b_run.clicked.connect(self.run)
        b_close = QPushButton("閉じる")
        b_close.clicked.connect(self.accept)
        v.addWidget(_row(self.b_run, b_close, stretch=True))
        self.run()

    def run(self) -> None:
        from .diagnostics import run_diagnostics
        self.b_run.setEnabled(False)
        self.view.clear()
        self.lb.setText("診断中…")
        ctx = self.make_context()

        def work():
            try:
                items = run_diagnostics(ctx, progress=self.bridge.progress.emit)
            except Exception as e:  # noqa: BLE001
                items = e
            self.bridge.done.emit(items)
        threading.Thread(target=work, daemon=True, name="diagnostics").start()

    def _show(self, items) -> None:
        from .diagnostics import summarize
        self.b_run.setEnabled(True)
        while self.btn_bar.count():
            w = self.btn_bar.takeAt(0).widget()
            if w:
                w.deleteLater()
        if isinstance(items, Exception):
            self.lb.setText(f"診断に失敗しました: {items}")
            return
        order = {"error": 0, "warn": 1, "info": 2, "ok": 3}
        e = html.escape
        parts = []
        for it in sorted(items, key=lambda i: order.get(i.level, 9)):
            weight = "bold" if it.level in ("error", "warn") else "normal"
            parts.append(f"<p style='margin:6px 0 0 0'><span style='color:{self.COLOR.get(it.level, '#555')};"
                         f"font-weight:{weight}'>{self.ICON.get(it.level, '')}&nbsp; {e(it.title)}</span>")
            if it.detail:
                parts.append("<br><span style='margin-left:16px'>" + "<br>".join(e(x) for x in it.detail.splitlines())
                             + "</span>")
            if it.hint:
                parts.append(f"<br><span style='color:#666'>→ {e(it.hint)}</span>")
            parts.append("</p>")
        self.view.setHtml("".join(parts))
        self.items = items
        self.lb.setText(f"<b>{summarize(items)}</b>　<small>（ログインは行わないため、診断でブロックされることはありません）</small>")
        seen = []
        for it in items:
            if it.action and it.action in self.actions and it.action not in seen:
                seen.append(it.action)
                b = QPushButton(self.ACTIONS.get(it.action, it.action))
                b.clicked.connect(lambda _c=False, a=it.action: self._do(a))
                self.btn_bar.addWidget(b)
        self.btn_bar.addStretch(1)

    def _do(self, action: str) -> None:
        self.actions[action]()
        QTimer.singleShot(4000 if action in ("firewall", "private") else 800, self.run)


# ============================================================================ ⑦ サムネイル一覧
class _ThumbBridge(QObject):
    scanned = Signal(int, object)              # (世代, [(path, info)])
    thumb = Signal(int, str, object)           # (世代, path, QImage)


class GalleryWidget(QWidget):
    """整理先のフォルダをサムネイルで確認する（見えている分だけ読み込み、メモリを抑える）"""
    MAX_FILES = 5000
    CACHE = 400
    EXTS = {".jpg", ".jpeg", ".arw", ".hif", ".heif", ".heic", ".tif", ".tiff", ".dng"}

    def __init__(self, get_root: Callable[[], str], thumb_size: int = 160):
        super().__init__()
        self.get_root = get_root
        self.size_px = thumb_size
        self._gen = 0
        self._items: dict[str, QListWidgetItem] = {}
        self._loaded: "OrderedDict[str, None]" = OrderedDict()
        self._requested: set[str] = set()
        self._queue: "queue.LifoQueue[tuple[int, str]]" = queue.LifoQueue()
        self._worker: Optional[threading.Thread] = None
        self.bridge = _ThumbBridge()
        self.bridge.scanned.connect(self._on_scanned)
        self.bridge.thumb.connect(self._on_thumb)
        self.placeholder = self._make_placeholder()

        v = QVBoxLayout(self)
        self.ed_dir = QLineEdit()
        self.ed_dir.setPlaceholderText("表示するフォルダ（整理先の中の日付フォルダなど）")
        self.ed_dir.returnPressed.connect(self.load)
        b_br = QPushButton("参照…")
        b_br.clicked.connect(self._browse)
        b_last = QPushButton("最後に取り込んだフォルダ")
        b_last.clicked.connect(lambda: self.show_folder(self._last or self.get_root()))
        self._last = ""
        v.addWidget(_row(QLabel("フォルダ"), self.ed_dir, b_br, b_last))
        self.cmb_rating = QComboBox()
        self.cmb_rating.addItems(["すべて", "★1以上", "★2以上", "★3以上", "★4以上", "★5"])
        self.cmb_type = QComboBox()
        self.cmb_type.addItems(["すべての種類", "JPEG", "RAW", "HEIF"])
        self.cb_sub = QCheckBox("サブフォルダも含める")
        self.cb_sub.setChecked(True)
        self.cb_prot = QCheckBox("プロテクトのみ")
        for w in (self.cmb_rating, self.cmb_type):
            w.currentIndexChanged.connect(self._apply_filter)
        self.cb_prot.toggled.connect(self._apply_filter)
        self.cb_sub.toggled.connect(self.load)
        self.lb = QLabel()
        b_reload = QPushButton("再読み込み")
        b_reload.clicked.connect(self.load)
        # 狭いウィンドウでも文字が切れないよう、絞り込みと件数表示は別の行にする
        v.addWidget(_row(self.cmb_rating, self.cmb_type, self.cb_prot, self.cb_sub, b_reload, stretch=True))
        self.lb.setWordWrap(True)
        v.addWidget(self.lb)

        self.view = QListWidget()
        self.view.setViewMode(QListView.IconMode)
        self.view.setResizeMode(QListView.Adjust)
        self.view.setMovement(QListView.Static)
        self.view.setUniformItemSizes(True)
        self.view.setIconSize(QSize(self.size_px, self.size_px * 3 // 4))
        self.view.setGridSize(QSize(self.size_px + 24, self.size_px + 44))
        self.view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.view.setWordWrap(True)
        self.view.itemDoubleClicked.connect(lambda it: winsetup.open_folder(it.data(Qt.UserRole)))
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._menu)
        v.addWidget(self.view, 1)
        self.vis_timer = QTimer(self, singleShot=True, interval=120)
        self.vis_timer.timeout.connect(self._request_visible)
        self.view.verticalScrollBar().valueChanged.connect(lambda _v: self.vis_timer.start())

    # ------------------------------------------------------------------
    def _canvas(self) -> QPixmap:
        pm = QPixmap(self.size_px, self.size_px * 3 // 4)
        pm.fill(Qt.transparent)
        return pm

    def _make_placeholder(self) -> QIcon:
        pm = self._canvas()
        p = QPainter(pm)
        p.fillRect(pm.rect().adjusted(8, 8, -8, -8), QColor(136, 136, 136, 40))
        p.end()
        return QIcon(pm)

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "フォルダを選択", self.ed_dir.text() or self.get_root())
        if d:
            self.show_folder(d)

    def set_last_folder(self, path: str) -> None:
        self._last = path

    def last_folder(self) -> str:
        return self._last

    def show_folder(self, path: str) -> None:
        self.ed_dir.setText(str(Path(path)))
        self.load()

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self.vis_timer.start()

    def showEvent(self, ev) -> None:  # noqa: N802
        super().showEvent(ev)
        if not self.ed_dir.text():
            self.ed_dir.setText(self._last or self.get_root())
            self.load()
        self.vis_timer.start()

    def hideEvent(self, ev) -> None:  # noqa: N802
        super().hideEvent(ev)
        self.release()

    def release(self) -> None:
        """タブを離れたら画像を解放（常駐時のメモリを増やさない）"""
        self._gen += 1
        self.view.clear()
        self._items.clear()
        self._loaded.clear()
        self._requested.clear()
        self.ed_dir.clear()

    # ------------------------------------------------------------------
    def load(self) -> None:
        root = Path(self.ed_dir.text().strip())
        self._gen += 1
        gen = self._gen
        self.view.clear()
        self._items.clear()
        self._loaded.clear()
        self._requested.clear()
        if not root.is_dir():
            self.lb.setText("フォルダがありません")
            return
        self.lb.setText("読み込み中…")
        recursive = self.cb_sub.isChecked()

        def scan():
            from .metadata import read_media_info
            winsetup.set_background_mode(True)
            out = []
            try:
                it = root.rglob("*") if recursive else root.iterdir()
                for p in it:
                    if gen != self._gen:
                        return
                    if p.suffix.lower() in self.EXTS and p.is_file():
                        out.append(p)
                        if len(out) >= self.MAX_FILES:
                            break
                out.sort(key=lambda p: (str(p.parent).lower(), p.name.lower()))
                rows = []
                for p in out:
                    if gen != self._gen:
                        return
                    try:
                        rows.append((p, read_media_info(p)))
                    except Exception:  # noqa: BLE001
                        rows.append((p, None))
                self.bridge.scanned.emit(gen, rows)
            except OSError:
                self.bridge.scanned.emit(gen, [])
            finally:
                winsetup.set_background_mode(False)
        threading.Thread(target=scan, daemon=True, name="gallery-scan").start()

    def _on_scanned(self, gen: int, rows) -> None:
        if gen != self._gen:
            return
        for p, info in rows:
            rating = info.rating if info else 0
            prot = bool(info.protected) if info else False
            label = p.name + (f"\n{'★' * rating}" if rating > 0 else "") + (" 🔒" if prot else "")
            it = QListWidgetItem(self.placeholder, label)
            it.setData(Qt.UserRole, str(p))
            it.setData(Qt.UserRole + 1, rating)
            it.setData(Qt.UserRole + 2, prot)
            it.setData(Qt.UserRole + 3, p.suffix.lower())
            tip = str(p)
            if info and info.taken:
                tip += f"\n{info.taken:%Y-%m-%d %H:%M:%S}  {info.model}"
            it.setToolTip(tip)
            self.view.addItem(it)
            self._items[str(p)] = it
        more = "（上限に達したため一部のみ）" if len(rows) >= self.MAX_FILES else ""
        self.lb.setText(f"{len(rows)} 件{more}")
        self._apply_filter()

    def _apply_filter(self, *_a) -> None:
        min_r = self.cmb_rating.currentIndex()
        kind = self.cmb_type.currentText()
        exts = {"JPEG": {".jpg", ".jpeg"}, "RAW": {".arw", ".dng"}, "HEIF": {".hif", ".heif", ".heic"}}.get(kind)
        prot = self.cb_prot.isChecked()
        shown = 0
        for i in range(self.view.count()):
            it = self.view.item(i)
            ok = (it.data(Qt.UserRole + 1) or 0) >= min_r and (exts is None or it.data(Qt.UserRole + 3) in exts) \
                and (not prot or it.data(Qt.UserRole + 2))
            it.setHidden(not ok)
            shown += ok
        if self.view.count():
            self.lb.setText(f"{shown} / {self.view.count()} 件")
        self.vis_timer.start()

    def _request_visible(self) -> None:
        if not self.view.count() or not self.isVisible():
            return
        vp = self.view.viewport().rect()
        want = []
        grid = self.view.gridSize()
        # 見えている範囲＋前後 1 画面分
        for y in range(-vp.height(), vp.height() * 2, max(grid.height() // 2, 8)):
            for x in range(0, vp.width(), max(grid.width() // 2, 8)):
                it = self.view.itemAt(QPoint(x, y)) if 0 <= y < vp.height() else None
                if it is None and not (0 <= y < vp.height()):
                    idx = self.view.indexAt(QPoint(x, y))
                    it = self.view.item(idx.row()) if idx.isValid() else None
                if it is not None and not it.isHidden():
                    p = it.data(Qt.UserRole)
                    if p not in self._loaded and p not in self._requested and p not in want:
                        want.append(p)
        gen = self._gen
        for p in reversed(want):      # LIFO: 画面上部から処理
            self._requested.add(p)
            self._queue.put((gen, p))
        if want and (self._worker is None or not self._worker.is_alive()):
            self._worker = threading.Thread(target=self._thumb_loop, daemon=True, name="gallery-thumbs")
            self._worker.start()

    def _thumb_loop(self) -> None:
        from .imaging import make_thumbnail
        winsetup.set_background_mode(True)
        try:
            while True:
                try:
                    gen, p = self._queue.get(timeout=2)
                except queue.Empty:
                    return
                if gen != self._gen:
                    continue
                try:
                    img = make_thumbnail(Path(p), self.size_px)
                except Exception:  # noqa: BLE001
                    img = None
                self.bridge.thumb.emit(gen, p, img)
        finally:
            winsetup.set_background_mode(False)

    def _on_thumb(self, gen: int, path: str, img) -> None:
        if gen != self._gen:
            return
        self._requested.discard(path)
        it = self._items.get(path)
        if it is None:
            return
        if img is not None and not img.isNull():
            pm = self._canvas()       # 大きさをそろえる（埋め込みサムネイルは小さいことがある）
            src = QPixmap.fromImage(img).scaled(pm.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            p = QPainter(pm)
            p.drawPixmap((pm.width() - src.width()) // 2, (pm.height() - src.height()) // 2, src)
            p.end()
            it.setIcon(QIcon(pm))
        self._loaded[path] = None
        while len(self._loaded) > self.CACHE:      # 古いものから解放
            old, _ = self._loaded.popitem(last=False)
            o = self._items.get(old)
            if o is not None:
                o.setIcon(self.placeholder)

    def _menu(self, pos) -> None:
        it = self.view.itemAt(pos)
        if not it:
            return
        m = QMenu(self)
        a_open = m.addAction("開く")
        a_dir = m.addAction("フォルダを開く")
        act = m.exec(self.view.viewport().mapToGlobal(pos))
        if act == a_open:
            winsetup.open_folder(it.data(Qt.UserRole))
        elif act == a_dir:
            winsetup.open_folder(str(Path(it.data(Qt.UserRole)).parent))


# ============================================================================ ⑬ 統計
def _dark() -> bool:
    try:
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:
        return False


def chart_colors() -> dict:
    """単一系列（大きさ）なので 1 色のみ。ライト/ダークで別の段階を使う（検証済み）"""
    if _dark():
        return {"surface": "#191919", "ink": "#efefef", "ink2": "#9c9c9c", "grid": "#303030", "axis": "#474747",
                "bar": "#338ced", "hover": "#6aabf1"}
    return {"surface": "#ffffff", "ink": "#191919", "ink2": "#666666", "grid": "#e7e7e7", "axis": "#c2c2c2",
            "bar": "#257de0", "hover": "#1b64be"}


def _nice_max(v: float) -> tuple[float, float]:
    """目盛り: きりのよい間隔（約4分割）と、それに合わせた最大値"""
    import math
    if v <= 0:
        return 1, 1
    raw = v / 4
    mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    step = max(step, 1)
    return step * math.ceil(v / step), step


def _fmt_num(v: float) -> str:
    return f"{v / 1000:,.0f}K" if v >= 10000 else f"{v:,.0f}"


class BarChart(QWidget):
    """QPainter の棒グラフ（横棒: 項目別、縦棒: 月別）。ホバーで値を表示"""

    def __init__(self, title: str, horizontal: bool = True):
        super().__init__()
        self.title = title
        self.horizontal = horizontal
        self.data: list[tuple[str, float, str]] = []      # (ラベル, 値, ツールチップ)
        self._hits: list[tuple[QRectF, int]] = []
        self._hover = -1
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def set_data(self, data: list[tuple[str, float, str]]) -> None:
        self.data = data
        self._hover = -1
        if self.horizontal:
            self.setMinimumHeight(48 + max(len(data), 1) * 28)
        else:
            self.setMinimumHeight(240)
        self.update()

    def sizeHint(self) -> QSize:  # noqa: D401
        return QSize(420, self.minimumHeight())

    def _bar_path(self, r: QRectF) -> QPainterPath:
        """データ側の端だけ 4px 丸め、基線側は角のまま"""
        rad = min(4.0, r.width() / 2, r.height() / 2)
        p = QPainterPath()
        if self.horizontal:
            p.moveTo(r.left(), r.top())
            p.lineTo(r.right() - rad, r.top())
            p.quadTo(r.right(), r.top(), r.right(), r.top() + rad)
            p.lineTo(r.right(), r.bottom() - rad)
            p.quadTo(r.right(), r.bottom(), r.right() - rad, r.bottom())
            p.lineTo(r.left(), r.bottom())
        else:
            p.moveTo(r.left(), r.bottom())
            p.lineTo(r.left(), r.top() + rad)
            p.quadTo(r.left(), r.top(), r.left() + rad, r.top())
            p.lineTo(r.right() - rad, r.top())
            p.quadTo(r.right(), r.top(), r.right(), r.top() + rad)
            p.lineTo(r.right(), r.bottom())
        p.closeSubpath()
        return p

    def paintEvent(self, _ev) -> None:  # noqa: N802
        c = chart_colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(c["surface"]))
        f = QFont(self.font())
        fb = QFont(f)
        fb.setBold(True)
        fm = QFontMetrics(f)
        p.setFont(fb)
        p.setPen(QColor(c["ink"]))
        p.drawText(QRectF(12, 8, self.width() - 24, 20), Qt.AlignLeft | Qt.AlignVCenter, self.title)
        p.setFont(f)
        self._hits = []
        if not self.data:
            p.setPen(QColor(c["ink2"]))
            p.drawText(self.rect(), Qt.AlignCenter, "データがありません")
            return
        vmax = max(v for _l, v, _t in self.data) or 1
        top = 36
        if self.horizontal:
            label_w = min(160, max(fm.horizontalAdvance(lbl) for lbl, _v, _t in self.data) + 8)
            val_w = max(fm.horizontalAdvance(_fmt_num(v)) for _l, v, _t in self.data) + 8
            x0 = 12 + label_w
            avail = max(self.width() - x0 - val_w - 12, 10)
            slot = 28
            thick = 16
            for i, (lbl, v, _t) in enumerate(self.data):
                y = top + i * slot
                p.setPen(QColor(c["ink2"]))
                p.drawText(QRectF(12, y, label_w - 8, slot), Qt.AlignRight | Qt.AlignVCenter,
                           fm.elidedText(lbl, Qt.ElideMiddle, label_w - 8))
                w = max(avail * v / vmax, 2 if v > 0 else 0)
                r = QRectF(x0, y + (slot - thick) / 2, w, thick)
                if w > 0:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(c["hover"] if i == self._hover else c["bar"]))
                    p.drawPath(self._bar_path(r))
                p.setPen(QColor(c["ink"]))
                p.drawText(QRectF(x0 + w + 6, y, val_w + 20, slot), Qt.AlignLeft | Qt.AlignVCenter, _fmt_num(v))
                self._hits.append((QRectF(0, y, self.width(), slot), i))
            p.setPen(QColor(c["axis"]))
            p.drawLine(int(x0), top, int(x0), top + slot * len(self.data))
            return
        # ---- 縦棒（月別）
        ymax, step = _nice_max(vmax)
        tick_w = fm.horizontalAdvance(_fmt_num(ymax)) + 10
        x0, x1 = 12 + tick_w, self.width() - 12
        y0, y1 = self.height() - 28, top + 8
        h = max(y0 - y1, 10)
        v = 0.0
        while v <= ymax + 1e-9:
            y = y0 - h * v / ymax
            p.setPen(QColor(c["grid"]))
            if v > 0:
                p.drawLine(int(x0), int(y), int(x1), int(y))
            p.setPen(QColor(c["ink2"]))
            p.drawText(QRectF(0, y - 9, tick_w + 4, 18), Qt.AlignRight | Qt.AlignVCenter, _fmt_num(v))
            v += step
        n = len(self.data)
        slot = (x1 - x0) / n
        thick = min(24.0, max(slot - 2, 1))        # 隣の棒とは 2px 以上空ける
        lbl_w = fm.horizontalAdvance("2025-12") + 8
        every = max(1, int(lbl_w // max(slot, 1)) + 1)
        for i, (lbl, val, _t) in enumerate(self.data):
            cx = x0 + slot * (i + 0.5)
            bh = h * val / ymax
            if bh > 0:
                r = QRectF(cx - thick / 2, y0 - bh, thick, bh)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(c["hover"] if i == self._hover else c["bar"]))
                p.drawPath(self._bar_path(r))
            if i % every == 0:
                p.setPen(QColor(c["ink2"]))
                p.drawText(QRectF(cx - lbl_w / 2, y0 + 4, lbl_w, 20), Qt.AlignHCenter | Qt.AlignTop, lbl)
            self._hits.append((QRectF(x0 + slot * i, y1, slot, y0 - y1), i))
        p.setPen(QColor(c["axis"]))
        p.drawLine(int(x0), int(y0), int(x1), int(y0))

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        pos = ev.position()
        idx = next((i for r, i in self._hits if r.contains(pos)), -1)
        if idx != self._hover:
            self._hover = idx
            self.update()
        if idx >= 0:
            lbl, v, tip = self.data[idx]
            QToolTip.showText(ev.globalPosition().toPoint(), tip or f"{lbl}: {_fmt_num(v)}", self)
        else:
            QToolTip.hideText()

    def leaveEvent(self, _ev) -> None:  # noqa: N802
        self._hover = -1
        self.update()


class StatsWidget(QWidget):
    """⑬ 統計: 撮影枚数・容量を月別/種類別/機種別/★別に表示（グラフ ⇔ 表）"""
    refresh_requested = Signal()
    rescan_requested = Signal()

    def __init__(self):
        super().__init__()
        v = QVBoxLayout(self)
        self.lb_hero = QLabel("—")
        fh = QFont(self.font())
        fh.setPointSize(max(fh.pointSize(), 9) * 3)
        self.lb_hero.setFont(fh)
        self.lb_sub = QLabel()
        self.lb_sub.setWordWrap(True)
        self.b_table = QPushButton("表で表示")
        self.b_table.setCheckable(True)
        self.b_table.toggled.connect(lambda on: (self.stack.setCurrentIndex(1 if on else 0),
                                                 self.b_table.setText("グラフで表示" if on else "表で表示")))
        b_refresh = QPushButton("更新")
        b_refresh.clicked.connect(self.refresh_requested.emit)
        b_rescan = QPushButton("整理先をスキャンして再集計")
        b_rescan.setToolTip("整理先フォルダ内のファイルを読み直して統計を作り直します（移動・削除の反映）")
        b_rescan.clicked.connect(self.rescan_requested.emit)
        head = QVBoxLayout()
        head.addWidget(QLabel("整理先のファイル数"))
        head.addWidget(self.lb_hero)
        head.addWidget(self.lb_sub)
        hw = QWidget()
        hw.setLayout(head)
        v.addWidget(_row(hw, stretch=True))
        v.addWidget(_row(self.b_table, b_refresh, b_rescan, stretch=True))

        self.c_month = BarChart("月別の撮影枚数（直近24か月）", horizontal=False)
        self.c_cat = BarChart("種類別の枚数")
        self.c_model = BarChart("機種別の枚数")
        self.c_rating = BarChart("レーティング別の枚数")
        charts = QWidget()
        g = QGridLayout(charts)
        g.addWidget(self.c_month, 0, 0, 1, 2)
        g.addWidget(self.c_cat, 1, 0)
        g.addWidget(self.c_model, 1, 1)
        g.addWidget(self.c_rating, 2, 0)
        g.setRowStretch(3, 1)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(charts)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["分類", "項目", "枚数", "容量"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.stack = QStackedWidget()
        self.stack.addWidget(sc)
        self.stack.addWidget(self.table)
        v.addWidget(self.stack, 1)

    def set_stats(self, st: dict, backup_counts: Optional[dict] = None) -> None:
        self.lb_hero.setText(f"{st['count']:,}")
        months = st["by_month"]
        span = f"{months[0][0]} 〜 {months[-1][0]}" if months else "—"
        sub = f"合計 {fmt_bytes(st['bytes'])}　撮影期間 {span}"
        if backup_counts:
            pend = "、".join(f"{Path(t).name or t}: {n} 件" for t, n in backup_counts.items())
            sub += f"<br>バックアップ待ち: {pend}"
        self.lb_sub.setText(sub)
        recent = [m for m in months if m[0] != "不明"][-24:]
        self.c_month.set_data([(m[2:].replace("-", "/") if len(m) == 7 else m, n, f"{m}: {n:,} 枚 / {fmt_bytes(b)}")
                               for m, n, b in recent])
        self.c_cat.set_data([(k, n, f"{k}: {n:,} 枚 / {fmt_bytes(b)}") for k, n, b in st["by_category"]])
        models = st["by_model"]
        if len(models) > 8:     # 9 件目以降は「その他」にまとめる
            rest = models[7:]
            models = models[:7] + [("その他", sum(n for _k, n, _b in rest), sum(b for _k, _n, b in rest))]
        self.c_model.set_data([(k, n, f"{k}: {n:,} 枚 / {fmt_bytes(b)}") for k, n, b in models])
        self.c_rating.set_data([("★" * r if r > 0 else "なし", n, f"{'★' * r if r > 0 else 'レーティングなし'}: {n:,} 枚")
                                for r, n in st["by_rating"]])
        rows = [("月別", m, n, b) for m, n, b in months] + [("種類", k, n, b) for k, n, b in st["by_category"]] + \
               [("機種", k, n, b) for k, n, b in st["by_model"]] + \
               [("★", "★" * r if r > 0 else "なし", n, None) for r, n in st["by_rating"]]
        self.table.setRowCount(len(rows))
        for i, (a, b, n, size) in enumerate(rows):
            self.table.setItem(i, 0, QTableWidgetItem(a))
            self.table.setItem(i, 1, QTableWidgetItem(str(b)))
            it = QTableWidgetItem(f"{n:,}")
            it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(i, 2, it)
            it = QTableWidgetItem(fmt_bytes(size) if size is not None else "")
            it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(i, 3, it)
