"""やさしい画面（PC にあまり詳しくない人向けの導線）

左のメニューから 5 つの画面を選ぶだけで使えるようにする。
    ホーム            いまの状態と［受け取りを始める/止める］。最初の設定（1. パソコンの準備
                      2. カメラの設定 = カメラに入力する方法と値・ユーザー名/パスワードの変更）も
                      ここに並べ、済んだら 1 行に畳む
    写真を見る        一覧（サムネイル）とまとめ（統計）
    カードから取り込む  カードを選んで［取り込む］を押すだけ
    設定              よく使う設定だけを、例つきの言葉で
    困ったとき        自動診断・よくある質問・動作の記録
これまでの細かな設定（タブ）は「詳しい設定（上級者向け）」としてそのまま残す。
設定値・処理はすべて MainWindow の部品と共通で、この画面は表示と入口だけを受け持つ。
"""
from __future__ import annotations

import html
from datetime import datetime
from typing import TYPE_CHECKING, Callable, Optional

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QProgressBar,
    QPushButton, QRadioButton, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from . import __version__, winsetup
from .theme import colors, repolish
from .usb_import import find_camera_volumes

if TYPE_CHECKING:
    from .gui import MainWindow

CARD_SCAN_MS = 3000     # 「カードから取り込む」を開いている間だけ、カードの抜き差しを確かめる間隔


# ====================================================================== 部品
def _label(text: str = "", role: str = "", wrap: bool = True) -> QLabel:
    lb = QLabel(text)
    if role:
        lb.setProperty("role", role)
    lb.setWordWrap(wrap)
    return lb


def _button(text: str, kind: str = "", slot: Optional[Callable] = None) -> QPushButton:
    b = QPushButton(text)
    if kind:
        b.setProperty("kind", kind)
    b.setCursor(Qt.PointingHandCursor)
    if slot is not None:
        b.clicked.connect(lambda _checked=False: slot())
    return b


def _hbox(*widgets, spacing: int = 10) -> QHBoxLayout:
    """None は伸縮スペース"""
    h = QHBoxLayout()
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(spacing)
    for w in widgets:
        if w is None:
            h.addStretch(1)
        elif isinstance(w, QHBoxLayout):
            h.addLayout(w)
        else:
            h.addWidget(w)
    return h


def _card(kind: str = "") -> tuple[QFrame, QVBoxLayout]:
    """kind: "" / "accent"（目立たせる）/ "warn"（注意）"""
    f = QFrame()
    f.setProperty("card", True)
    if kind:
        f.setProperty("tone", kind)
    v = QVBoxLayout(f)
    v.setContentsMargins(24, 20, 24, 20)
    v.setSpacing(12)
    return f, v


def _note(text: str) -> QLabel:
    """色つきの囲みで目立たせる補足（UAC の［はい］など、見落とすと困るもの）"""
    lb = _label(text, "note")
    lb.setTextFormat(Qt.RichText)
    return lb


def _tile(title: str, desc: str, slot: Callable) -> QPushButton:
    """2 行の大きなボタン（説明が長くても折り返す）"""
    b = QPushButton()
    b.setProperty("tile", True)
    b.setCursor(Qt.PointingHandCursor)
    b.setAccessibleName(title)
    b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    b.setMinimumHeight(100)
    lay = QVBoxLayout(b)
    lay.setContentsMargins(20, 14, 20, 14)
    lay.setSpacing(4)
    for text, role in ((f"{title}  ›", "h3"), (desc, "muted")):
        lb = _label(text, role)
        lb.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay.addWidget(lb)
    b.clicked.connect(lambda _c=False: slot())
    return b


def _set_chip(lb: QLabel, kind: str, text: str) -> None:
    lb.setText(text)
    if lb.property("chip") != kind:
        lb.setProperty("chip", kind)
        repolish(lb)
    lb.setVisible(bool(text))


def _set_kind(b: QPushButton, kind: str) -> None:
    if (b.property("kind") or "") != kind:
        b.setProperty("kind", kind)
        repolish(b)


def _check(cb, on: bool) -> None:
    """利用者の操作として扱わずにチェック状態だけを合わせる"""
    if cb.isChecked() != on:
        cb.blockSignals(True)
        cb.setChecked(on)
        cb.blockSignals(False)


def _mark(ok: Optional[bool], text: str) -> str:
    c = colors()
    if ok is None:
        return f"<span style='color:{c['faint']}'>○</span>&nbsp;&nbsp;<span style='color:{c['muted']}'>{html.escape(text)}</span>"
    color, icon = (c["ok"], "✓") if ok else (c["bad"], "！")
    return f"<b style='color:{color}'>{icon}</b>&nbsp;&nbsp;{html.escape(text)}"


def _clear_layout(lay) -> None:
    while lay.count():
        it = lay.takeAt(0)
        if it.widget():
            it.widget().deleteLater()


# ====================================================================== 状態の言葉
def receive_state(w: "MainWindow") -> tuple[str, str, str]:
    """(種類, 大きな見出し, 説明) — 専門用語を使わずに今の状態を伝える

    種類: fix（受け取り中だがパソコンの準備が必要）/ wait（カメラとまだ一度もつながっていない）/ info / ok / warn / idle
    写真が届かない状態では、決して「受け取れます」と表示しない。
    """
    ftp = w.ftp
    last = w._last_login
    if ftp.running and ftp.active_sessions:
        who = last[1] if last else "カメラ"
        return "info", "カメラから写真を受け取っています", f"{who} とつながっています。届いたファイル: {ftp.received_count} 件"
    if ftp.running and pc_state(w)[0] is False:
        return ("fix", "パソコンの準備が必要です",
                "このままでは、カメラからの写真が届きません。下の「1. パソコンの準備」の［パソコンを準備する］を押してください。")
    if ftp.running and not w.cfg.ftp_connected_once:
        return ("wait", "カメラからの接続を待っています",
                "下の「2. カメラの設定」の値をカメラに入力して、カメラから写真を送ってください。")
    if ftp.running:
        if last:
            t, name, _ip = last
            sub = f"最後につながった時刻: {t:%m月%d日 %H:%M}（{name}）。届いたファイル: {ftp.received_count} 件"
        else:
            sub = "カメラから送ると、自動でこのパソコンに届きます。"
        return "ok", "カメラからの写真を受け取れます", sub
    if w._ftp_suspended:
        return ("warn", "受け取りを一時停止しています",
                "外出先などのネットワーク（パブリック）につながっているためです。"
                "自宅や職場のネットワークに戻ると、自動で再開します。")
    if not w.cfg.ftp_connected_once:
        return ("idle", "受け取りは止まっています",
                "はじめての方は、下の「1. パソコンの準備」と「2. カメラの設定」を済ませてから、［受け取りを始める］を押します。")
    return "idle", "受け取りは止まっています", "［受け取りを始める］を押すと、カメラからの写真を受け取れるようになります。"


def state_color(kind: str) -> str:
    c = colors()
    return {"info": c["info"], "ok": c["ok"], "warn": c["warn"], "fix": c["warn"], "wait": c["accent"],
            "idle": c["faint"]}[kind]


def pc_state(w: "MainWindow") -> tuple[Optional[bool], str, str]:
    """パソコンの準備: (準備できたか / None=確認中, ファイアウォールの行, ネットワークの行)（HTML）"""
    if not winsetup.IS_WINDOWS:
        return True, _mark(True, "このパソコンでは準備は必要ありません"), ""
    fw = w._fw_state
    fw_txt = {"ok": "写真を受け取れるように設定されています",
              "missing": "パソコンの守り（ファイアウォール）が、カメラからの写真を止めています",
              "mismatch": "受け取りの設定を新しくする必要があります",
              "blocked": "このアプリを止める設定が見つかりました",
              None: "パソコンの設定を確認しています…"}.get(fw, "パソコンの設定を確認できませんでした")
    fw_ok: Optional[bool] = None if fw is None else fw == "ok"
    if not w._net_checked:
        net_ok, net_txt = None, "ネットワークを確認しています…"
    elif not w._profiles:
        net_ok, net_txt = False, "ネットワークにつながっていません（Wi-Fi や LAN ケーブルを確かめてください）"
    else:
        pub = [p for p in w._profiles if p.get("Category") == "Public"]
        names = "、".join(str(p.get("Name") or p.get("InterfaceAlias")) for p in (pub or w._profiles))
        net_ok = not pub
        net_txt = (f"ネットワーク「{names}」が「公共の場所（パブリック）」として扱われています" if pub
                   else f"ネットワーク「{names}」は「自宅・職場（プライベート）」です")
    ready = None if fw_ok is None or net_ok is None else (fw_ok and net_ok)
    return ready, _mark(fw_ok, fw_txt), _mark(net_ok, net_txt)


def save_folder(w: "MainWindow") -> str:
    return w.ed_dest.text() if w.cb_auto_org.isChecked() else w.ed_receive.text()


def choose_save_folder(w: "MainWindow", parent: QWidget) -> None:
    edit = w.ed_dest if w.cb_auto_org.isChecked() else w.ed_receive
    if edit is w.ed_receive and w.ftp.running:
        QMessageBox.information(parent, "SonyCamLink", "ホームで［受け取りを止める］を押してから変えてください。")
        return
    w._browse_dir(edit)
    w.save_config()


# ====================================================================== 画面の土台
class Page(QWidget):
    """見出し＋本文（中央寄せ・読みやすい幅）。footer は常に画面下に見える"""

    def __init__(self, title: str, subtitle: str = "", scroll: bool = True, max_width: int = 860,
                 footer: bool = False, margin: int = 36):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        body = QWidget()
        if max_width:
            body.setMaximumWidth(max_width)
        holder = QWidget()
        hl = QHBoxLayout(holder)
        hl.setContentsMargins(margin, 28 if margin >= 24 else 16, margin, 24 if margin >= 24 else 12)
        hl.addStretch(1)
        hl.addWidget(body, 100)
        hl.addStretch(1)
        self.scroll: Optional[QScrollArea] = None
        if scroll:
            sc = QScrollArea()
            self.scroll = sc
            sc.setWidgetResizable(True)
            sc.setFrameShape(QFrame.NoFrame)
            sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            sc.setWidget(holder)
            outer.addWidget(sc, 1)
        else:
            outer.addWidget(holder, 1)
        self.v = QVBoxLayout(body)
        self.v.setContentsMargins(0, 0, 0, 0)
        self.v.setSpacing(18)
        self.head = QHBoxLayout()
        tv = QVBoxLayout()
        tv.setSpacing(4)
        self.lb_title = _label(title, "title", wrap=False)
        tv.addWidget(self.lb_title)
        self.lb_sub = _label(subtitle, "lead")
        self.lb_sub.setVisible(bool(subtitle))
        tv.addWidget(self.lb_sub)
        self.head.addLayout(tv, 1)
        self.v.addLayout(self.head)
        self.footer: Optional[QHBoxLayout] = None
        if footer:
            bar = QFrame()
            bar.setProperty("footer", True)
            fl = QHBoxLayout(bar)
            fl.setContentsMargins(36, 14, 36, 14)
            inner = QWidget()
            if max_width:
                inner.setMaximumWidth(max_width)
            self.footer = QHBoxLayout(inner)
            self.footer.setContentsMargins(0, 0, 0, 0)
            fl.addStretch(1)
            fl.addWidget(inner, 100)
            fl.addStretch(1)
            outer.addWidget(bar)

    def refresh(self) -> None:
        pass


# ====================================================================== ホーム
class StepCard(QFrame):
    """番号付きの手順カード。済んだら 1 行（要約）に畳み、［開く］でいつでも見られる"""

    def __init__(self, number: int, title: str, open_text: str = "詳しく見る"):
        super().__init__()
        self.setProperty("card", True)
        self.number = number
        self.open_text = open_text
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 18, 24, 18)
        v.setSpacing(12)
        self.badge = _label(str(number), "badge", wrap=False)
        self.title = _label(title, "h2", wrap=False)
        self.chip = QLabel()
        self.toggle = _button(open_text, "ghost", self._on_toggle)
        self.head_extra = QHBoxLayout()        # 畳んでいるときも見せたいボタン
        self.head_extra.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(self.badge)
        head.addWidget(self.title)
        head.addWidget(self.chip)
        head.addStretch(1)
        head.addLayout(self.head_extra)
        head.addWidget(self.toggle)
        v.addLayout(head)
        self.summary = _label("", "lead")
        v.addWidget(self.summary)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(44, 0, 0, 0)
        self.body_layout.setSpacing(12)
        v.addWidget(self.body)
        self._done = False
        self._open: Optional[bool] = None      # None = 自動（済んでいなければ開く）

    def _on_toggle(self) -> None:
        self._open = not self.body.isVisible()
        self._apply()

    def expand(self) -> None:
        self._open = True
        self._apply()

    def is_open(self) -> bool:
        return self._is_open

    def set_state(self, done: bool, summary: str, chip_kind: str, chip_text: str, attention: bool = False) -> None:
        if done != self._done:
            self._open = None          # 状態が変わったら自動の開閉に戻す
        self._done = done
        _set_chip(self.chip, chip_kind, chip_text)
        self.summary.setText(summary)
        if self.badge.property("done") != done:
            self.badge.setProperty("done", done)
            self.badge.setText("✓" if done else str(self.number))
            repolish(self.badge)
        tone = "warn" if attention else None
        if self.property("tone") != tone:
            self.setProperty("tone", tone)
            repolish(self)
        self._apply()

    def _apply(self) -> None:
        opened = (not self._done) if self._open is None else self._open
        self._is_open = opened
        self.body.setVisible(opened)
        self.summary.setVisible(not opened and bool(self.summary.text()))
        self.toggle.setText("閉じる" if opened else self.open_text)
        self.toggle.setVisible(self._done or self._open is not None)
        for i in range(self.head_extra.count()):
            wd = self.head_extra.itemAt(i).widget()
            if wd is not None:
                wd.setVisible(not opened)


class HomePage(Page):
    """毎日見る状態と、最初の設定（1. パソコンの準備 2. カメラの設定）を 1 画面に並べる。
    済んだ手順は 1 行に畳むので、設定後は状態と写真だけが目に入る。"""

    def __init__(self, w: "MainWindow", shell: "Shell"):
        super().__init__("ホーム")
        self.w, self.shell = w, shell
        v = self.v
        self._show_pw = False

        # ---- いまの状態
        card, sv = _card()
        self.lb_state = _label("", "hero")
        self.lb_state.setTextFormat(Qt.RichText)
        self.lb_detail = _label("", "lead")
        tv = QVBoxLayout()
        tv.setSpacing(6)
        tv.addWidget(self.lb_state)
        tv.addWidget(self.lb_detail)
        self.btn_ftp = _button("", "primary", w.toggle_ftp)
        self.btn_ftp.setProperty("btn", "big")
        self.btn_ftp.setMinimumWidth(230)
        row = QHBoxLayout()
        row.setSpacing(20)
        row.addLayout(tv, 1)
        row.addWidget(self.btn_ftp, 0, Qt.AlignVCenter)
        sv.addLayout(row)
        self.lb_enc = QLabel()
        sv.addLayout(_hbox(self.lb_enc, None))
        v.addWidget(card)

        # ---- 設定が終わったとき（1 回だけ）: 自動で受け取るようにするか
        self.done_card, dv = _card("accent")
        dv.addWidget(_label("設定が終わりました", "h2"))
        dv.addWidget(_label("これからは、カメラから送るだけで、写真がこのパソコンに届きます。"
                            "パソコンを起動したときに、自動で受け取りを始めるようにしますか？", "lead"))
        b_yes = _button("自動で受け取るようにする（おすすめ）", "primary", lambda: self._offer(True))
        b_yes.setProperty("btn", "big")
        dv.addLayout(_hbox(b_yes, _button("このままにする", "ghost", lambda: self._offer(False)), None))
        v.addWidget(self.done_card)

        # ---- 1. パソコンの準備
        self.step_pc = StepCard(1, "パソコンの準備")
        b = self.step_pc.body_layout
        self.lb_fw = _label("", "lead")
        self.lb_net = _label("", "lead")
        b.addWidget(self.lb_fw)
        b.addWidget(self.lb_net)
        self.b_prepare = _button("パソコンを準備する", "primary", w.prepare_pc)
        self.b_prepare.setProperty("btn", "big")
        self.b_recheck = _button("もう一度確かめる", "", w.refresh_windows_status)
        b.addLayout(_hbox(self.b_prepare, self.b_recheck, None))
        self.lb_prep_note = _note("ボタンを押すと「このアプリがデバイスに変更を加えることを許可しますか？」という画面が出ます。"
                                  "<b>［はい］</b>を押してください。")
        b.addWidget(self.lb_prep_note)
        self.lb_prep_public = _label("カフェや駅などの公共の Wi-Fi では使わないでください。自宅や職場のネットワークで使います。",
                                     "muted")
        b.addWidget(self.lb_prep_public)
        v.addWidget(self.step_pc)

        # ---- 2. カメラの設定（カメラに入力する方法と値。ユーザー名・パスワードの変更もここから）
        self.step_cam = StepCard(2, "カメラの設定", "入力する値を見る")
        self.b_cred_head = _button("ユーザー名・パスワードを変更…", "", self._change_cred)
        self.step_cam.head_extra.addWidget(self.b_cred_head)
        b = self.step_cam.body_layout
        self.cmb_cam = QComboBox()
        self.cmb_cam.currentIndexChanged.connect(self._on_cam_changed)
        self.lb_cam = _label("設定するカメラ:", "lead", wrap=False)
        b.addLayout(_hbox(self.lb_cam, self.cmb_cam, None))
        menu = [
            "カメラの <b>MENU</b> ボタンを押します",
            "<b>ネットワーク</b> → <b>転送/リモート</b> → <b>FTP転送機能</b> を選びます",
            "<b>サーバー設定</b> → <b>サーバー1</b> を選び、下の値を入力します（書いていない項目は、そのままで大丈夫です）",
            "1 つ前の画面に戻り、<b>FTP転送機能</b> を <b>入</b> にします",
            "撮影するたびに自動で送るなら、<b>自動FTP転送</b> も <b>入</b> にします",
        ]
        b.addWidget(_label("".join(f"<p style='margin:5px 0'><b>{i + 1}.</b>&nbsp; {t}</p>" for i, t in enumerate(menu)),
                           "lead"))
        vals, vv = _card("accent")
        vv.setContentsMargins(22, 16, 22, 16)
        grid = QGridLayout()
        grid.setHorizontalSpacing(28)
        grid.setVerticalSpacing(10)
        self.val_labels: dict[str, QLabel] = {}
        for r, key in enumerate(["ホスト名", "ポート", "ユーザー名", "パスワード", "パッシブモード", "セキュアプロトコル"]):
            grid.addWidget(_label(key, "lead", wrap=False), r, 0, Qt.AlignTop)
            lb = _label("", "value")
            lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(lb, r, 1)
            self.val_labels[key] = lb
        grid.setColumnStretch(1, 1)
        vv.addLayout(grid)
        self.b_show = _button("パスワードを表示", "", self._toggle_pw)
        self.b_cred = _button("ユーザー名・パスワードを変更…", "", self._change_cred)
        self.b_cred.setToolTip("ユーザー名とパスワードを、カメラで入力しやすい自分で決めた値に変えられます")
        vv.addLayout(_hbox(self.b_show, self.b_cred, None))
        vv.addWidget(_label("ユーザー名とパスワードは、自分で決めた値に変えられます。変えたら、カメラにも同じ値を入力します。"
                            "大文字と小文字は区別されます。", "muted"))
        b.addWidget(vals)
        b.addWidget(_label("入力が終わったら、上の［受け取りを始める］を押してから、カメラで写真を 1 枚送ってみてください"
                           "（MENU → ネットワーク → 転送/リモート → FTP転送機能 → <b>FTP転送</b>）。"
                           "写真が届くと、この手順に ✓ がつきます。", "lead"))
        b.addWidget(_label("カメラが Wi-Fi につながっていないときは、先に MENU → ネットワーク → Wi-Fi → アクセスポイント登録 で、"
                           "パソコンと同じ Wi-Fi を選んでください。メニューの名前は、カメラのソフトウェアのバージョンによって"
                           "少し違うことがあります。", "muted"))
        b.addLayout(_hbox(_button("つながらないときは 原因を自動で調べる  ›", "ghost", w.open_diagnostics), None))
        v.addWidget(self.step_cam)

        # ---- 写真の保存場所と自動化
        card, pv = _card()
        pv.addWidget(_label("写真の保存場所", "h2"))
        self.lb_dest = _label("", "path")
        self.lb_dest.setTextInteractionFlags(Qt.TextSelectableByMouse)
        pv.addWidget(self.lb_dest)
        self.lb_recent = _label("", "muted")
        pv.addWidget(self.lb_recent)
        self.b_recent = _button("最近の写真を開く", "", self._open_recent)
        pv.addLayout(_hbox(_button("保存場所を開く", "", lambda: w._open_dir(save_folder(w))), self.b_recent,
                           _button("保存場所を変える…", "", lambda: (choose_save_folder(w, self), self.refresh())), None))
        self.cb_split = QCheckBox("撮影した日ごとのフォルダに分けて保存する")
        self.cb_split.toggled.connect(self._on_split)
        pv.addWidget(self.cb_split)
        self.cb_resident = QCheckBox("パソコンを起動したら、自動で受け取りを始める")
        self.cb_resident.toggled.connect(lambda on: (w.set_simple_resident(on), self.refresh()))
        pv.addWidget(self.cb_resident)
        v.addWidget(card)

        # ---- ほかにできること
        tiles = QHBoxLayout()
        tiles.setSpacing(16)
        for title, desc, page in (("カードから取り込む", "SD カードや、USB でつないだカメラから写真をコピーします", "card"),
                                  ("困ったとき", "つながらない・写真が見つからないときは、こちら", "help")):
            tiles.addWidget(_tile(title, desc, lambda p=page: shell.go(p)))
        v.addLayout(tiles)
        v.addStretch(1)

    # ------------------------------------------------------------------
    def _offer(self, yes: bool) -> None:
        w = self.w
        w.cfg.resident_offered = True
        if yes:
            w.set_simple_resident(True)        # 保存も行う
        else:
            w.save_config()
        self.refresh()

    def _open_recent(self) -> None:
        last = self.w.gallery.last_folder()
        if last:
            self.w._open_dir(last)

    def _on_split(self, on: bool) -> None:
        if self.w.cb_auto_org.isChecked() != on:
            self.w.cb_auto_org.setChecked(on)
            self.w.save_config()
        self.refresh()

    def _toggle_pw(self) -> None:
        self._show_pw = not self._show_pw
        self.refresh()

    def _change_cred(self) -> None:
        self.w.change_credentials()
        self.step_cam.expand()      # 変えたら、カメラに入力し直す値をすぐ見せる
        self._show_pw = True
        self.refresh()

    def _on_cam_changed(self, i: int) -> None:
        if 0 <= i < self.w.cmb_guide_cam.count():
            self.w.cmb_guide_cam.setCurrentIndex(i)
        self.refresh()

    def show_camera_values(self) -> None:
        self.step_cam.expand()
        self.refresh()
        QTimer.singleShot(0, lambda: self.scroll.ensureWidgetVisible(self.step_cam, 0, 0) if self.scroll else None)

    # ------------------------------------------------------------------
    def refresh(self) -> None:
        w = self.w
        c = colors()

        # ---- いまの状態
        kind, head, sub = receive_state(w)
        self.lb_state.setText(f"<span style='color:{state_color(kind)}'>●</span>&nbsp; {html.escape(head)}")
        self.lb_detail.setText(html.escape(sub))
        running = w.ftp.running
        self.btn_ftp.setText("受け取りを止める" if running else "受け取りを始める")
        _set_kind(self.btn_ftp, "" if running else "primary")
        if running:
            _set_chip(self.lb_enc, "ok" if w.ftp.tls else "idle",
                      "通信は暗号化されています" if w.ftp.tls else "通信の暗号化: なし（設定で変えられます）")
        else:
            _set_chip(self.lb_enc, "idle", "")
        resident = w.cb_autorun.isChecked() and w.cb_ftp_autostart.isChecked() if winsetup.IS_WINDOWS \
            else w.cb_ftp_autostart.isChecked()
        self.done_card.setVisible(w.cfg.ftp_connected_once and not w.cfg.resident_offered and not resident)

        # ---- 1. パソコンの準備
        ready, fw_line, net_line = pc_state(w)
        self.lb_fw.setText(fw_line)
        self.lb_net.setText(net_line)
        self.lb_net.setVisible(bool(net_line))
        busy = w._prepare_running
        self.b_prepare.setText("設定しています…" if busy else "パソコンを準備する")
        self.b_prepare.setEnabled(ready is False and not busy)
        for x in (self.b_prepare, self.b_recheck, self.lb_prep_note, self.lb_prep_public):
            x.setVisible(ready is not True and winsetup.IS_WINDOWS)
        if ready:
            self.step_pc.set_state(True, "写真を受け取れるように設定されています", "ok", "済み")
        elif ready is None:
            self.step_pc.set_state(False, "", "idle", "確認しています")
        else:
            self.step_pc.set_state(False, "", "warn", "必要です", attention=w.cfg.setup_done)

        # ---- 2. カメラの設定
        self.cmb_cam.blockSignals(True)
        self.cmb_cam.clear()
        for k in range(w.cmb_guide_cam.count()):
            self.cmb_cam.addItem(w.cmb_guide_cam.itemText(k))
        self.cmb_cam.setCurrentIndex(w.cmb_guide_cam.currentIndex())
        self.cmb_cam.blockSignals(False)
        multi = len(w.accounts) > 1
        self.cmb_cam.setVisible(multi)
        self.lb_cam.setVisible(multi)
        acct = w._guide_account()
        ips = [a for a in w._ips if a.ip]
        if len(ips) > 1:
            host = "<br>".join(f"{html.escape(a.ip)} <span style='font-size:11pt;font-weight:normal;color:{c['muted']}'>"
                               f"（{html.escape(a.interface)}）</span>" for a in ips)
            host += (f"<br><span style='font-size:10.5pt;font-weight:normal;color:{c['muted']}'>"
                     "カメラと同じネットワークのほうを入力します</span>")
        elif ips:
            host = html.escape(ips[0].ip)
        else:
            host = (f"<span style='font-size:12pt;color:{c['bad']}'>わかりません。"
                    "パソコンがネットワークにつながっているか確かめてください</span>")
        self.val_labels["ホスト名"].setText(host)
        self.val_labels["ポート"].setText(str(w.sp_port.value()))
        self.val_labels["ユーザー名"].setText(html.escape(acct.get("user", "")))
        self.val_labels["パスワード"].setText(html.escape(acct.get("password", "")) if self._show_pw else "•" * 10)
        self.b_show.setText("パスワードを隠す" if self._show_pw else "パスワードを表示")
        self.val_labels["パッシブモード"].setText("入")
        self.val_labels["セキュアプロトコル"].setText("入" if w.cb_ftps.isChecked() else "切")
        connected = bool(w.cfg.ftp_connected_once)
        host_short = ips[0].ip if len(ips) == 1 else (f"{ips[0].ip} ほか" if ips else "—")
        self.step_cam.set_state(
            connected, html.escape(f"ホスト名 {host_short} · ポート {w.sp_port.value()} · ユーザー名 {acct.get('user', '')}"),
            "ok" if connected else "idle", "つながりました" if connected else "まだつながっていません",
            attention=w.cfg.setup_done and not connected)

        # ---- 保存場所と自動化
        path = save_folder(w)
        self.lb_dest.setText(html.escape(path))
        last = w.gallery.last_folder()
        self.lb_recent.setText(f"最近の写真: {html.escape(last)}" if last else "")
        self.lb_recent.setVisible(bool(last))
        self.b_recent.setVisible(bool(last))
        _check(self.cb_split, w.cb_auto_org.isChecked())
        _check(self.cb_resident, resident)


# ====================================================================== 写真を見る
class PhotosPage(Page):
    def __init__(self, w: "MainWindow"):
        super().__init__("写真を見る", scroll=False, max_width=0, margin=20)
        self.w = w
        self.b_list = _button("一覧", "", lambda: self.show_part(0))
        self.b_stats = _button("まとめ（枚数・容量）", "", lambda: self.show_part(1))
        grp = QButtonGroup(self)
        for b in (self.b_list, self.b_stats):
            b.setCheckable(True)
            b.setProperty("seg", True)
            grp.addButton(b)
        self.b_list.setChecked(True)
        self.head.addWidget(self.b_list, 0, Qt.AlignBottom)
        self.head.addWidget(self.b_stats, 0, Qt.AlignBottom)
        self.stack = QStackedWidget()
        self.stack.addWidget(w.gallery)
        self.stack.addWidget(w.stats)
        self.v.addWidget(self.stack, 1)
        self.lb_sub.setText("写真をダブルクリックすると、その写真があるフォルダが開きます。")
        self.lb_sub.setVisible(True)

    def show_part(self, i: int) -> None:
        self.stack.setCurrentIndex(i)
        (self.b_list if i == 0 else self.b_stats).setChecked(True)
        if i == 1:
            self.w.refresh_stats()


# ====================================================================== カードから取り込む
class CardPage(Page):
    def __init__(self, w: "MainWindow", shell: "Shell"):
        super().__init__("カードから取り込む",
                         "SD カードや、USB でつないだカメラの写真を、パソコンの保存場所にコピーします。カードの写真は消えません。")
        self.w, self.shell = w, shell
        self._vols: list = []
        self._key: Optional[list] = None
        self._scanning = False
        self._active = False          # この画面から始めた取り込みの最中
        self.timer = QTimer(self, interval=CARD_SCAN_MS)
        self.timer.timeout.connect(self.scan)

        card, cv = _card()
        cv.addWidget(_label("1.  カードをつなぎます", "h2"))
        cv.addWidget(_label("SD カードをパソコンのカード差し込み口（カードリーダー）に入れるか、カメラを USB ケーブルでつなぎます。",
                            "lead"))
        cv.addWidget(_label("カメラをつなぐときは、カメラの MENU → ネットワーク（またはセットアップ）→ USB接続モード を"
                            "「マスストレージ」にしてください。", "muted"))
        self.v.addWidget(card)

        card, cv = _card()
        cv.addWidget(_label("2.  取り込むカードを選びます", "h2"))
        self.vol_box = QVBoxLayout()
        self.vol_box.setSpacing(8)
        cv.addLayout(self.vol_box)
        self.vol_group = QButtonGroup(self)
        self.vol_group.buttonToggled.connect(lambda *_a: self.refresh())
        self.lb_none = _label("カードが見つかりません。差し込むと、ここに表示されます。", "lead")
        cv.addWidget(self.lb_none)
        self.lb_dest = _label("", "muted")
        cv.addWidget(self.lb_dest)
        self.b_import = _button("取り込む", "primary", self.start)
        self.b_import.setProperty("btn", "big")
        self.b_import.setMinimumWidth(200)
        self.b_rescan = _button("もう一度さがす", "", self.scan)
        cv.addLayout(_hbox(self.b_import, self.b_rescan, None))
        self.lb_busy = _label("", "muted")
        cv.addWidget(self.lb_busy)
        self.v.addWidget(card)

        # ---- 進み具合と結果
        self.run_card, rv = _card("accent")
        self.lb_run_title = _label("", "h2")
        self.bar = QProgressBar()
        self.lb_run = _label("", "lead")
        self.b_cancel = _button("中止", "", self._cancel)
        self.b_open = _button("取り込んだ写真を開く", "primary", self._open_result)
        self._result_folder = ""
        rv.addWidget(self.lb_run_title)
        rv.addWidget(self.bar)
        rv.addWidget(self.lb_run)
        rv.addLayout(_hbox(self.b_open, self.b_cancel, None))
        self.run_card.setVisible(False)
        self.v.addWidget(self.run_card)

        self.v.addLayout(_hbox(_button("フォルダを指定して整理する（上級者向け） ›", "ghost", self._advanced), None))
        self.v.addStretch(1)

        w.bridge.org_progress.connect(self._on_progress)
        w.bridge.org_done.connect(self._on_done)
        w.bridge.stage.connect(self._on_stage)

    # ------------------------------------------------------------------ カードを探す
    def showEvent(self, ev) -> None:  # noqa: N802
        super().showEvent(ev)
        self.scan()
        self.timer.start()

    def hideEvent(self, ev) -> None:  # noqa: N802
        super().hideEvent(ev)
        self.timer.stop()

    def scan(self) -> None:
        if self._scanning:
            return
        self._scanning = True       # ドライブの確認は待たされることがあるので画面を止めない
        self.w._run_async(lambda: find_camera_volumes(sony_only=False), self._on_scan)

    def _on_scan(self, res) -> None:
        self._scanning = False
        vols = [] if isinstance(res, Exception) else res
        key = [(str(v.root), v.label) for v in vols]
        if key == self._key:
            return
        self._key = key
        prev = self._selected()
        prev_root = str(prev.root) if prev else ""
        for b in self.vol_group.buttons():
            self.vol_group.removeButton(b)
        _clear_layout(self.vol_box)
        self._vols = vols
        for i, vol in enumerate(vols):
            name = vol.label or "カード"
            rb = QRadioButton(f"{name}（{vol.root}）")
            rb.setProperty("big", True)
            self.vol_group.addButton(rb, i)
            self.vol_box.addWidget(rb)
            if str(vol.root) == prev_root or (not prev_root and i == 0):
                rb.setChecked(True)
        self.refresh()

    def _selected(self):
        i = self.vol_group.checkedId()
        return self._vols[i] if 0 <= i < len(self._vols) else None

    # ------------------------------------------------------------------ 取り込み
    def start(self) -> None:
        w = self.w
        vol = self._selected()
        if vol is None or w._org_running:
            return
        if not vol.root.exists():
            QMessageBox.information(self, "SonyCamLink", "カードが取り外されました。もう一度差し込んでください。")
            self.scan()
            return
        if not w.ed_dest.text().strip():
            QMessageBox.information(self, "SonyCamLink", "「設定」で写真の保存場所を決めてください。")
            return
        w.save_config()
        self._active = True
        self._result_folder = ""
        self.run_card.setVisible(True)
        self.lb_run_title.setText(f"{vol.label or 'カード'}（{vol.root}）から取り込んでいます")
        self.bar.setRange(0, 0)
        self.lb_run.setText("カードの中身を調べています…")
        self.b_open.setVisible(False)
        self.b_cancel.setVisible(True)
        w._start_worker(vol.sources, w._options(move=False), execute=True, auto=False,   # カードからは常にコピー
                        label=f"USB({vol.root})", use_history=True)
        self.refresh()

    def _cancel(self) -> None:
        self.w._cancel.set()
        self.lb_run.setText("中止しています…")

    def _on_stage(self, text: str) -> None:
        if self._active:
            self.lb_run.setText(text)

    def _on_progress(self, i: int, n: int, obj) -> None:
        if not self._active:
            return
        if isinstance(obj, list):
            self.bar.setRange(0, max(n, 1))
            self.bar.setValue(0)
            self.lb_run.setText(f"{n} 件のファイルをコピーします…")
            return
        self.bar.setValue(i)
        self.lb_run.setText(f"{i} / {n} 件をコピーしました")

    def _on_done(self, res) -> None:
        if not self._active:
            self.refresh()
            return
        self._active = False
        plan, stats, err, known = res
        self.bar.setRange(0, 1)
        self.bar.setValue(1)
        self.b_cancel.setVisible(False)
        if err or stats is None:
            self.lb_run_title.setText("取り込みを中止しました")
            self.lb_run.setText(html.escape(str(err or "")))
        else:
            new = stats["copied"] + stats["moved"]
            lines = [f"新しく取り込んだファイル: {new} 件"]
            if stats["skipped"] + known:
                lines.append(f"取り込み済みのため飛ばしたファイル: {stats['skipped'] + known} 件")
            if stats["errors"]:
                lines.append(f"コピーできなかったファイル: {stats['errors']} 件（「困ったとき」→「動作の記録を見る」で確認できます）")
            card = stats.get("card")
            if card:
                lines.append(card[1].replace("整理先", "保存場所"))
            if not stats["errors"]:
                lines.append("カードを取り外してかまいません。")
            self.lb_run_title.setText("取り込みが終わりました")
            self.lb_run.setText(html.escape("\n".join(lines)).replace("\n", "<br>"))
            self._result_folder = stats.get("folder", "")
            self.b_open.setVisible(bool(self._result_folder))
        self.refresh()

    def _open_result(self) -> None:
        if self._result_folder:
            self.w._open_dir(self._result_folder)

    def _advanced(self) -> None:
        self.shell.go("advanced")
        self.w.tabs.setCurrentIndex(1)

    def refresh(self) -> None:
        w = self.w
        has = bool(self._vols)
        self.lb_none.setVisible(not has)
        other = w._org_running and not self._active
        self.b_import.setEnabled(has and not w._org_running and self._selected() is not None)
        self.b_import.setText("取り込んでいます…" if self._active else "取り込む")
        self.lb_busy.setText("ほかの整理が動いています。終わるまでお待ちください。" if other else "")
        self.lb_busy.setVisible(other)
        self.lb_dest.setText(f"コピー先: {html.escape(w.ed_dest.text())}（撮影した日ごとのフォルダに分けます）")


# ====================================================================== 設定
FOLDER_CHOICES = [
    ("{YYYY}/{YYYY}-{MM}-{DD}", "年 ＞ 日付", "{y} ＞ {y}-{m}-{d}"),
    ("{YYYY}/{MM}/{DD}", "年 ＞ 月 ＞ 日", "{y} ＞ {m} ＞ {d}"),
    ("{YYYY}-{MM}-{DD}", "日付だけ", "{y}-{m}-{d}"),
]
USB_CHOICES = [("auto", "自動で取り込む（おすすめ）"), ("ask", "取り込むか、毎回たずねる"), ("off", "何もしない")]


class SettingsPage(Page):
    def __init__(self, w: "MainWindow", shell: "Shell"):
        super().__init__("設定", "よく使う設定だけを並べています。変えるとすぐに保存されます。")
        self.w, self.shell = w, shell
        v = self.v

        # ---- 保存場所
        card, cv = _card()
        cv.addWidget(_label("写真の保存場所", "h2"))
        self.lb_dest = _label("", "path")
        self.lb_dest.setTextInteractionFlags(Qt.TextSelectableByMouse)
        cv.addWidget(self.lb_dest)
        cv.addLayout(_hbox(_button("保存場所を変える…", "", lambda: (choose_save_folder(w, self), self.refresh())),
                           _button("開く", "", lambda: w._open_dir(save_folder(w))), None))
        v.addWidget(card)

        # ---- 分け方
        card, cv = _card()
        cv.addWidget(_label("写真の分け方", "h2"))
        self.cb_auto = QCheckBox("届いた写真を、撮影した日ごとのフォルダに自動で分ける")
        self.cb_auto.toggled.connect(lambda on: self._set(w.cb_auto_org, on))
        cv.addWidget(self.cb_auto)
        self.split_box = QWidget()
        sb = QVBoxLayout(self.split_box)
        sb.setContentsMargins(30, 0, 0, 0)
        sb.setSpacing(10)
        now = datetime.now()
        self.rb_folders: list[tuple[QRadioButton, str]] = []
        grp = QButtonGroup(self)
        for pat, name, ex in FOLDER_CHOICES:
            rb = QRadioButton(f"{name}　　例: {ex.format(y=f'{now:%Y}', m=f'{now:%m}', d=f'{now:%d}')}")
            rb.toggled.connect(lambda on, p=pat: on and self._set_folder(p))
            grp.addButton(rb)
            sb.addWidget(rb)
            self.rb_folders.append((rb, pat))
        self.rb_custom = QRadioButton("")
        self.rb_custom.setEnabled(False)
        grp.addButton(self.rb_custom)
        sb.addWidget(self.rb_custom)
        self.cb_type = QCheckBox("RAW と JPEG を別々のフォルダに入れる")
        self.cb_type.toggled.connect(lambda on: self._set(w.cb_type, on))
        sb.addWidget(self.cb_type)
        self.cb_live = QCheckBox("カメラから送られている最中にも、1 枚ずつすぐに分ける")
        self.cb_live.toggled.connect(lambda on: self._set(w.cb_live, on))
        sb.addWidget(self.cb_live)
        sb.addWidget(_label("オフのときは、届き終わってからまとめて分けます（おすすめ）。", "muted"))
        self.lb_example = _label("", "muted")
        sb.addWidget(self.lb_example)
        cv.addWidget(self.split_box)
        v.addWidget(card)

        # ---- 自動で動かす
        card, cv = _card()
        cv.addWidget(_label("自動で動かす", "h2"))
        self.cb_resident = QCheckBox("パソコンを起動したら、自動で受け取りを始める")
        self.cb_resident.toggled.connect(lambda on: (w.set_simple_resident(on), self.refresh()))
        cv.addWidget(self.cb_resident)
        cv.addWidget(_label("SD カードを差し込んだとき・カメラを USB でつないだとき", "lead"))
        self.rb_usb: dict[str, QRadioButton] = {}
        grp = QButtonGroup(self)
        ub = QVBoxLayout()
        ub.setContentsMargins(30, 0, 0, 0)
        for key, label in USB_CHOICES:
            rb = QRadioButton(label)
            rb.toggled.connect(lambda on, k=key: on and self._set_usb(k))
            grp.addButton(rb)
            ub.addWidget(rb)
            self.rb_usb[key] = rb
        cv.addLayout(ub)
        self.cb_notify = QCheckBox("お知らせを表示する（カメラがつながったとき・取り込みが終わったとき）")
        self.cb_notify.toggled.connect(lambda on: self._set(w.cb_notify, on))
        cv.addWidget(self.cb_notify)
        v.addWidget(card)

        # ---- カメラとの接続
        card, cv = _card()
        cv.addWidget(_label("カメラとの接続", "h2"))
        self.lb_conn = _label("", "lead")
        cv.addWidget(self.lb_conn)
        cv.addLayout(_hbox(_button("カメラに入力する値を見る", "", shell.show_camera_values),
                           _button("ユーザー名・パスワードを変える…", "", lambda: (w.change_credentials(), self.refresh())),
                           None))
        v.addWidget(card)

        # ---- 暗号化
        card, cv = _card()
        cv.addWidget(_label("通信の暗号化（さらに安全にしたい方へ）", "h2"))
        self.cb_ftps = QCheckBox("カメラとの通信を暗号化する")
        self.cb_ftps.toggled.connect(lambda on: self._set(w.cb_ftps, on))
        self.b_ca = _button("証明書をカードに書き込む", "", w._write_ca_to_card)
        cv.addLayout(_hbox(self.cb_ftps, None, self.b_ca))
        self.lb_ftps = _label("", "muted")
        cv.addWidget(self.lb_ftps)
        v.addWidget(card)

        v.addLayout(_hbox(_button("もっと詳しい設定（上級者向け）  ›", "", lambda: shell.go("advanced")), None))
        v.addStretch(1)

    # ------------------------------------------------------------------
    def _set(self, cb, on: bool) -> None:
        if cb.isChecked() != on:
            cb.setChecked(on)
            self.w.save_config()
        self.refresh()

    def _set_folder(self, pattern: str) -> None:
        if self.w.cmb_folder.currentText() != pattern:
            self.w.cmb_folder.setCurrentText(pattern)
            self.w.save_config()
        self.refresh()

    def _set_usb(self, key: str) -> None:
        w = self.w
        i = w.cmb_usb.findData(key)
        if i >= 0 and i != w.cmb_usb.currentIndex():
            w.cmb_usb.setCurrentIndex(i)
            w.save_config()

    def refresh(self) -> None:
        w = self.w
        self.lb_dest.setText(html.escape(save_folder(w)))
        auto = w.cb_auto_org.isChecked()
        _check(self.cb_auto, auto)
        self.split_box.setEnabled(auto)
        pat = w.cmb_folder.currentText()
        known = False
        for rb, p in self.rb_folders:
            _check(rb, p == pat)
            known = known or p == pat
        self.rb_custom.setVisible(not known)
        self.rb_custom.setText(f"詳しい設定で決めた分け方（{pat}）")
        _check(self.rb_custom, not known)
        _check(self.cb_type, w.cb_type.isChecked())
        _check(self.cb_live, w.cb_live.isChecked())
        ex = w.lb_example.text()
        self.lb_example.setText(ex)
        _check(self.cb_resident, w.cb_autorun.isChecked() and w.cb_ftp_autostart.isChecked()
               if winsetup.IS_WINDOWS else w.cb_ftp_autostart.isChecked())
        usb = w.cmb_usb.currentData() or "off"
        for k, rb in self.rb_usb.items():
            _check(rb, k == usb)
        _check(self.cb_notify, w.cb_notify.isChecked())
        acct = w._guide_account()
        ips = [a.ip for a in w._ips if a.ip]
        cams = f"（カメラ {len(w.accounts)} 台）" if len(w.accounts) > 1 else ""
        self.lb_conn.setText(html.escape(f"ホスト名 {', '.join(ips) or '—'}　ポート {w.sp_port.value()}　"
                                         f"ユーザー名 {acct.get('user', '')}{cams}"))
        running = w.ftp.running
        _check(self.cb_ftps, w.cb_ftps.isChecked())
        self.cb_ftps.setEnabled(not running)
        self.b_ca.setVisible(w.cb_ftps.isChecked())
        if running:
            note = "切り替えるときは、ホームで［受け取りを止める］を押してから行ってください。"
        elif w.cb_ftps.isChecked():
            note = ("最初に 1 回だけ、カメラに証明書を登録します: ［証明書をカードに書き込む］→ カードをカメラのスロット1へ → "
                    "MENU → ネットワーク → ネットワークオプション → ルート証明書のインポート → FTP機能。"
                    "そのあと、カメラのサーバー設定で セキュアプロトコル を 入 にします。")
        else:
            note = ("同じネットワークにつながっているほかの機器から、写真やパスワードをのぞかれにくくします。"
                    "カメラに証明書を登録する作業が必要です。")
        self.lb_ftps.setText(note)


# ====================================================================== 困ったとき
FAQ = [
    ("カメラがパソコンにつながらない",
     "次の順に確かめてください。\n"
     "1. ホームの表示が「カメラからの写真を受け取れます」になっているか\n"
     "2. カメラとパソコンが、同じ Wi-Fi（同じルーター）につながっているか\n"
     "3. カメラに入力したホスト名（数字）が、今の値と同じか（パソコンを再起動すると変わることがあります）",
     "カメラに入力する値を見る", "camera"),
    ("写真がどこにあるかわからない", "写真は、次の場所に保存されています。", "保存場所を開く", "open_dest"),
    ("転送が遅い・途中で止まる",
     "カメラをルーター（Wi-Fi の親機）に近づけると改善することがあります。"
     "［原因を自動で調べる］で、通信が途切れた回数や速さを確認できます。", "原因を自動で調べる", "diag"),
    ("パスワードを入力しにくい・忘れた",
     "ユーザー名とパスワードは、自分で決めた値に変えられます。変えたら、カメラ側にも同じ値を入力します。",
     "ユーザー名・パスワードを変える…", "cred"),
    ("カードを抜いてもいい？",
     "「取り込みが終わりました」と表示されてから抜いてください。取り込んでもカードの写真は消えません。", "", ""),
    ("ウィンドウを閉じたらどうなる？",
     "画面右下（タスクバーの通知領域）で動き続け、写真を受け取ります。完全に終わらせるときは、"
     "そのアイコンを右クリックして「終了」を選びます。", "", ""),
]


class HelpPage(Page):
    def __init__(self, w: "MainWindow", shell: "Shell"):
        super().__init__("困ったとき")
        self.w, self.shell = w, shell
        card, cv = _card("accent")
        cv.addWidget(_label("うまく動かないときは、まず自動で調べましょう", "h2"))
        cv.addWidget(_label("よくある原因を順番に確かめて、直し方を表示します。", "lead"))
        b = _button("原因を自動で調べる", "primary", w.open_diagnostics)
        b.setProperty("btn", "big")
        cv.addLayout(_hbox(b, None))
        self.v.addWidget(card)

        self.v.addWidget(_label("よくある質問", "h2"))
        self.lb_dest = None
        for q, a, btn, action in FAQ:
            card, cv = _card()
            cv.setSpacing(8)
            cv.addWidget(_label(q, "h3"))
            cv.addWidget(_label(a, "lead"))
            if action == "open_dest":
                self.lb_dest = _label("", "path")
                self.lb_dest.setTextInteractionFlags(Qt.TextSelectableByMouse)
                cv.addWidget(self.lb_dest)
            if btn:
                cv.addLayout(_hbox(_button(btn, "", lambda a=action: self._do(a)), None))
            self.v.addWidget(card)

        card, cv = _card()
        cv.addWidget(_label("動作の記録", "h3"))
        cv.addWidget(_label("問い合わせのときは、この記録が原因を調べる手がかりになります（パスワードは記録されません）。", "lead"))
        cv.addLayout(_hbox(_button("動作の記録を見る", "", self._show_log),
                           _button("記録のフォルダを開く", "", lambda: w._open_dir(str(_config_dir()))), None))
        self.v.addWidget(card)
        self.v.addWidget(_label(f"SonyCamLink バージョン {__version__}", "muted"))
        self.v.addStretch(1)

    def _do(self, action: str) -> None:
        w = self.w
        if action == "camera":
            self.shell.show_camera_values()
        elif action == "open_dest":
            w._open_dir(save_folder(w))
        elif action == "diag":
            w.open_diagnostics()
        elif action == "cred":
            w.change_credentials()

    def _show_log(self) -> None:
        self.shell.go("advanced")
        self.w.tabs.setCurrentIndex(self.w.tabs.count() - 1)

    def refresh(self) -> None:
        if self.lb_dest is not None:
            self.lb_dest.setText(html.escape(save_folder(self.w)))


def _config_dir():
    from .config import config_dir
    return config_dir()


# ====================================================================== 詳しい設定（これまでのタブ）
class AdvancedPage(Page):
    def __init__(self, tabs: QWidget, shell: "Shell"):
        super().__init__("詳しい設定（上級者向け）", scroll=False, max_width=0, margin=16)
        b = _button("‹  設定にもどる", "ghost", lambda: shell.go("settings"))
        self.head.insertWidget(0, b, 0, Qt.AlignTop)
        self.lb_sub.setText("通常は変える必要はありません。")
        self.lb_sub.setVisible(True)
        self.v.addWidget(tabs, 1)


# ====================================================================== 外枠（左のメニュー）
class Shell(QWidget):
    NAV = [("home", "ホーム"), ("photos", "写真を見る"), ("card", "カードから取り込む"), ("settings", "設定"),
           ("help", "困ったとき")]
    NAV_OF = {"advanced": "settings"}

    def __init__(self, w: "MainWindow", tabs: QWidget):
        super().__init__()
        self.w = w
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        side = QFrame()
        side.setProperty("sidebar", True)
        side.setFixedWidth(232)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(14, 22, 14, 16)
        sv.setSpacing(6)
        brand = QHBoxLayout()
        brand.setSpacing(8)
        icon = getattr(w, "app_icon", None)
        if icon is not None and not icon.isNull():   # アプリのアイコン（タスクバー・トレイと同じ絵）
            lb_icon = QLabel()
            lb_icon.setPixmap(icon.pixmap(QSize(32, 32)))
            lb_icon.setFixedSize(32, 32)
            brand.addWidget(lb_icon)
        brand.addWidget(_label("SonyCamLink", "brand", wrap=False))
        brand.addStretch(1)
        sv.addLayout(brand)
        sv.addWidget(_label("カメラの写真をパソコンへ", "muted"))
        sv.addSpacing(18)
        self.nav: dict[str, QPushButton] = {}
        grp = QButtonGroup(self)
        for key, text in self.NAV:
            b = QPushButton(text)
            b.setProperty("nav", True)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=key: self.go(k))
            grp.addButton(b)
            sv.addWidget(b)
            self.nav[key] = b
        sv.addStretch(1)
        self.lb_side = _label("", "side")
        self.lb_side.setTextFormat(Qt.RichText)
        sv.addWidget(self.lb_side)
        h.addWidget(side)

        self.stack = QStackedWidget()
        self.pages: dict[str, Page] = {
            "home": HomePage(w, self),
            "photos": PhotosPage(w),
            "card": CardPage(w, self),
            "settings": SettingsPage(w, self),
            "help": HelpPage(w, self),
            "advanced": AdvancedPage(tabs, self),
        }
        for p in self.pages.values():
            self.stack.addWidget(p)
        h.addWidget(self.stack, 1)
        self._current = "home"

    @property
    def home(self) -> HomePage:
        return self.pages["home"]   # type: ignore[return-value]

    def current(self) -> str:
        return self._current

    def go(self, name: str) -> None:
        if name not in self.pages:
            name = "home"
        self._current = name
        self.stack.setCurrentWidget(self.pages[name])
        # 下の帯の細かな記録（専門用語が多い）は「詳しい設定」でだけ見せる
        self.w.statusBar().setVisible(name == "advanced")
        self.nav[self.NAV_OF.get(name, name)].setChecked(True)
        self.refresh()

    def show_camera_values(self) -> None:
        """カメラに入力する値（ホームの「2. カメラの設定」）を開いて見せる"""
        self.go("home")
        self.home.show_camera_values()

    def refresh(self) -> None:
        kind, head, _sub = receive_state(self.w)
        color = state_color(kind)
        short = {"info": "受け取っています", "ok": "受け取れます", "warn": "一時停止中", "idle": "止まっています",
                 "fix": "準備が必要です", "wait": "接続待ち"}[kind]
        self.lb_side.setText(f"<span style='color:{color}'>●</span>&nbsp; {short}")
        self.lb_side.setToolTip(head)
        self.pages[self._current].refresh()

    def on_theme_changed(self) -> None:
        self.refresh()
