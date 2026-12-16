"""メインウィンドウ（PySide6）"""
from __future__ import annotations

import html
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QLockFile, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QMainWindow,
    QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QScrollArea,
    QSpinBox, QSystemTrayIcon, QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser,
    QVBoxLayout, QWidget,
)

from . import APP_NAME, APP_TITLE, __version__, winsetup
from .config import AppConfig, config_dir
from .ftp_server import FtpAccount, FtpReceiver, SecurityPolicy, camera_resolver
from .gui_home import Shell
from .theme import apply_theme, repolish
from .live_organize import LiveOrganizer, LiveState, ShotGrouper
from .gui_widgets import CameraAccountsDialog, CredentialsDialog, DiagnosticsDialog, GalleryWidget, StatsWidget
from .history import ImportHistory, file_key
from .library import LibraryDB
from .metadata import MediaInfo
from .organizer import (
    FOLDER_PRESETS, RENAME_PRESETS, TOKENS_HELP, OrganizeOptions, PlanItem, _expand, _rel_folder,
    _copy_verified, adjusted_info, build_plan, collect_files, execute_plan, remove_empty_dirs,
)
from .usb_import import CameraVolume, find_camera_volumes, inspect_volume
from .watchers import DriveWatcher, NetworkChangeWatcher

KEEP_NAME = "（元のファイル名のまま）"
CAMERA_FILE_NAME = "cacert.pem"   # certs.py と同じ（暗号ライブラリを遅延読み込みするため重複定義）
HELPGUIDE_URL = "https://helpguide.sony.net/di/ftp_2540/v1/en/index.html"
LOG_MAX_BYTES = 1024 * 1024
LIVE_SETTLE_MS = 2000      # 受信しながら振り分け: 最後の撮影は、何も受信していない状態がこの時間続いたら処理
TABLE_MAX_ROWS = 3000      # 結果の表に残す行数（常駐で受信し続けても重くしない）
CRED_GRACE_SEC = 15 * 60   # 認証情報を変えた後、カメラ側を書き換えるまでの猶予（この間は遮断しない）
USB_ACTIONS = [("auto", "自動で取り込む（コピー）"), ("ask", "確認してから取り込む"), ("off", "何もしない")]


def resource_path(rel: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / rel


def _spin(lo: int, hi: int, value: int, suffix: str = "") -> QSpinBox:
    sp = QSpinBox()
    sp.setRange(lo, hi)
    sp.setValue(int(value))
    sp.setSuffix(suffix)
    return sp


class Bridge(QObject):
    """ワーカースレッド → GUI スレッドへの受け渡し"""
    log = Signal(str)
    file_received = Signal(str)
    org_progress = Signal(int, int, object)
    org_done = Signal(object)
    live_done = Signal(object)            # 受信しながら振り分け: 1 撮影分の結果
    async_done = Signal(object, object)   # (callback, result)
    session = Signal(str, str, str)       # (login/logout, ip, カメラ名)
    stage = Signal(str)                   # 整理後の処理（バックアップ等）の進行表示
    card_progress = Signal(int, int)
    net_changed = Signal()


class MainWindow(QMainWindow):
    def __init__(self, cfg: AppConfig, start_hidden: bool = False):
        super().__init__()
        self.cfg = cfg
        self.bridge = Bridge()
        self.bridge.log.connect(self.log)
        self.bridge.file_received.connect(self._on_file_received)
        self.bridge.live_done.connect(self._on_live_done)
        self.bridge.org_progress.connect(self._on_org_progress)
        self.bridge.org_done.connect(self._on_org_done)
        self.bridge.async_done.connect(lambda cb, r: cb(r))
        self.bridge.session.connect(self._on_session)
        self.bridge.net_changed.connect(lambda: (self.net_timer.start(3000), self.backup_timer.start(15_000)))
        self.bridge.stage.connect(lambda s: self.lb_org.setText(s))
        self.bridge.card_progress.connect(self._on_card_progress)
        self.ftp = FtpReceiver(on_log=self.bridge.log.emit,
                               on_file=lambda p: self.bridge.file_received.emit(str(p)),
                               on_session=self.bridge.session.emit)
        self.ftp.trace_path = config_dir() / "ftp_trace.log"   # 接続トラブルの原因調査用（パスワードは記録しない）
        self.history = ImportHistory(config_dir() / "import_history.db")
        self.library = LibraryDB(config_dir() / "library.db")
        self.accounts: list[dict] = cfg.camera_accounts()
        self._backup_running = False
        self._fw_state: Optional[str] = None     # ok / missing / mismatch / blocked / unknown
        self._net_checked = False
        self._last_login: Optional[tuple] = None  # (時刻, カメラ名, IP)
        self._prepare_running = False
        self._backup_lock = threading.Lock()
        self._card_checking = False
        self._certs = None    # 暗号ライブラリ（約10MB）は FTPS を使うときだけ読み込む
        self._certs_dir = config_dir() / "certs"
        self._cert_ips: set[str] = set()      # 現在のサーバー証明書に入っている IP
        self._cert_restart_pending = False
        self._ftp_desired = False        # ユーザーが FTP を「動かしたい」状態か
        self._ftp_suspended = ""         # 自動停止中の理由
        self._untrusted_since = 0.0      # パブリック判定を最初に見た時刻（一時的な誤判定で止めないため）
        self._last_client_ip = ""
        self._notified_at: dict[str, float] = {}
        self._usb_queue: list[CameraVolume] = []
        self._org_label = ""
        self._hidden_hint_shown = False
        self._pending: list[Path] = []
        self._plan: list[PlanItem] = []
        self._plan_rows: dict[int, int] = {}
        self._org_running = False
        self._org_auto = False
        self._cancel = threading.Event()
        self._quitting = False
        self._profiles: list[dict] = []

        self.backup_timer = QTimer(self, singleShot=True)     # NAS 等の再接続後にバックアップを追いつかせる
        self.backup_timer.timeout.connect(self.run_backup_async)
        self.auto_timer = QTimer(self, singleShot=True)
        self.auto_timer.timeout.connect(self._auto_organize)
        # 受信しながら振り分け（撮影ごと）
        self._grouper = ShotGrouper()
        self._live_state = LiveState()
        self._live = LiveOrganizer(self._live_process,
                                   on_error=lambda e: self.bridge.log.emit(f"振り分けエラー: {e}"))
        self._live_total = {"moved": 0, "skipped": 0, "errors": 0, "bytes": 0, "folders": set()}
        self._exec_lock = threading.Lock()   # 受信中の振り分けと、手動・USB の整理を同時に実行しない
        self.live_timer = QTimer(self, singleShot=True)
        self.live_timer.timeout.connect(self._settle_live)
        # ネットワーク変化（イベント駆動）→ 3 秒まとめてから判定
        self.net_timer = QTimer(self, singleShot=True)
        self.net_timer.timeout.connect(self._check_network_policy)
        # USB: ドライブ文字のビットマスク比較のみ（ディスクアクセスなし）
        self.drive_watcher = DriveWatcher()
        self.drive_timer = QTimer(self)
        self.drive_timer.setInterval(2000)
        self.drive_timer.timeout.connect(self._poll_drives)

        self.setWindowTitle(f"{APP_TITLE}  v{__version__}")
        icon_file = resource_path("assets/icon.ico")
        self.app_icon = QIcon(str(icon_file)) if icon_file.exists() else QIcon()
        self.setWindowIcon(self.app_icon)
        self.resize(1180, 820)
        self.setMinimumSize(1000, 640)    # 左のメニュー＋最も幅を使う画面（詳しい設定・写真）が横に見切れない幅

        # 詳しい設定（上級者向け）: これまでのタブをそのまま使う
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_connection_tab(), "接続（Wi-Fi / FTP）")
        self.tabs.addTab(self._build_organize_tab(), "整理のルール・フォルダ指定の整理")
        self.tabs.addTab(self._build_log_tab(), "動作の記録")
        # 写真を見る（一覧・まとめ）
        self.gallery = GalleryWidget(lambda: self.ed_dest.text(), cfg.thumb_size)
        self.stats = StatsWidget()
        self.stats.refresh_requested.connect(self.refresh_stats)
        self.stats.rescan_requested.connect(self.rescan_library)
        # やさしい画面（左のメニュー: ホーム / 写真を見る / カードから取り込む / 設定 / 困ったとき）
        self.shell = Shell(self, self.tabs)
        self.setCentralWidget(self.shell)
        for sig in (self.cb_auto_org.toggled, self.cb_autorun.toggled, self.cb_ftp_autostart.toggled,
                    self.cb_ftps.toggled, self.ed_dest.textChanged, self.ed_receive.textChanged,
                    self.b_show_pw.toggled, self.cmb_guide_cam.currentIndexChanged, self.cmb_usb.currentIndexChanged,
                    self.sp_port.valueChanged, self.cb_type.toggled, self.cb_live.toggled, self.cb_notify.toggled,
                    self.cmb_folder.currentTextChanged):
            sig.connect(self._refresh_simple)
        self.status = self.statusBar()
        self._build_tray()

        self._refresh_cameras_ui()
        self._update_example()
        self._update_ca_label()
        if cfg.ftp_connected_once and not cfg.setup_done:
            cfg.setup_done = True      # 前の版でカメラとつながっていた人は設定済み
        self.shell.go("home")
        if cfg.migrated_passive:
            self.log("パッシブ用ポートを 50000〜50010 から 40000〜40049 に変更しました（Windows の自動割り当て範囲と"
                     "重なると転送が失敗することがあるため）。「PC の準備」でファイアウォールの許可をやり直してください。"
                     "カメラ側の変更は不要です。")
            self.save_config()
        QTimer.singleShot(200, self.refresh_windows_status)
        self._apply_usb_watch()
        if NetworkChangeWatcher.supported():
            NetworkChangeWatcher(self.bridge.net_changed.emit).start()
        # 未接続だったバックアップ先へ追いつく（起動直後の負荷を避けて少し待つ）
        QTimer.singleShot(30_000, self.run_backup_async)
        if cfg.ftp_autostart:
            self._ftp_desired = True
            # パブリック判定を先に行い、問題なければ開始
            QTimer.singleShot(400, self._check_network_policy if self._net_policy_active() else self.start_ftp)
        # カメラと一度つながるまでは、自動起動（--minimized）でも画面を出す（トレイに隠れて設定にたどり着けなくなるため）
        if start_hidden and self.tray and cfg.setup_done:
            self.hide()
        else:
            self.show()

    # ================================================================== 接続設定タブ
    def _build_connection_tab(self) -> QWidget:
        w = QWidget()
        root = QHBoxLayout(w)
        left = QVBoxLayout()

        # --- FTP サーバー
        g = QGroupBox("FTP受信サーバー（カメラ → PC へ Wi-Fi / 有線LAN で転送）")
        f = QFormLayout(g)
        self.ed_receive = QLineEdit(self.cfg.receive_dir)
        btn = QPushButton("参照…")
        btn.clicked.connect(lambda: self._browse_dir(self.ed_receive))
        f.addRow("受信フォルダ", self._row(self.ed_receive, btn))
        self.sp_port = _spin(1, 65535, self.cfg.ftp_port)
        self.sp_pstart = _spin(1024, 65535, self.cfg.passive_start)
        self.sp_pend = _spin(1024, 65535, self.cfg.passive_end)
        f.addRow("ポート", self._row(self.sp_port, QLabel("パッシブ用ポート"), self.sp_pstart,
                                    QLabel("〜"), self.sp_pend, stretch=True))
        self.lb_cams = QLabel()
        self.lb_cams.setWordWrap(True)
        self.b_cams = QPushButton("カメラ/アカウントの管理…")
        self.b_cams.setToolTip("カメラごとにユーザー名・パスワード・受信フォルダ・接続元IPを分けられます")
        self.b_cams.clicked.connect(self._edit_cameras)
        f.addRow("カメラ", self._row(self.lb_cams, self.b_cams))
        self.cb_auto_org = QCheckBox("受信後に自動で整理する（受信フォルダ → 整理先へ移動）")
        self.cb_auto_org.setChecked(self.cfg.auto_organize)
        self.sp_delay = _spin(2, 600, self.cfg.auto_organize_delay_sec, " 秒")
        self.cb_live = QCheckBox("受信しながら振り分ける（転送中も撮影ごとにすぐ整理先へ）")
        self.cb_live.setChecked(self.cfg.organize_live)
        self.cb_live.setToolTip("オフにすると、受信が途切れてからまとめて整理します。")
        f.addRow(self.cb_auto_org)
        f.addRow("", self.cb_live)
        self.row_delay = self._row(self.sp_delay, QLabel("後に実行（連続転送をまとめて処理）"), stretch=True)
        f.addRow("最後の受信から", self.row_delay)

        def _sync_live(*_a):
            self.cb_live.setEnabled(self.cb_auto_org.isChecked())
            self.row_delay.setEnabled(self.cb_auto_org.isChecked() and not self.cb_live.isChecked())
        self.cb_auto_org.toggled.connect(_sync_live)
        self.cb_live.toggled.connect(_sync_live)
        self.cb_live.toggled.connect(lambda _on: (setattr(self.cfg, "organize_live_chosen", True), self.save_config()))
        _sync_live()

        self.btn_ftp = QPushButton("▶ FTPサーバー開始")
        self.btn_ftp.setProperty("kind", "primary")
        self.btn_ftp.setMinimumHeight(36)
        self.btn_ftp.clicked.connect(self.toggle_ftp)
        self.lb_ftp = QLabel("停止中")
        b_open = QPushButton("受信フォルダを開く")
        b_open.clicked.connect(lambda: self._open_dir(self.ed_receive.text()))
        b_diag = QPushButton("接続診断…")
        b_diag.setToolTip("つながらない原因（ファイアウォール・ネットワーク・証明書・ポートなど）を順に調べます")
        b_diag.clicked.connect(self.open_diagnostics)
        f.addRow(self._row(self.btn_ftp, self.lb_ftp, b_open, b_diag, stretch=True))
        self.ed_receive.textChanged.connect(self._update_camera_guide)
        for wdg in (self.sp_port, self.sp_pstart, self.sp_pend):
            wdg.valueChanged.connect(self._update_camera_guide)
        left.addWidget(g)

        # --- 暗号化（FTPS）
        g7 = QGroupBox("暗号化（FTPS）— パスワードと写真を暗号化して転送")
        f7 = QFormLayout(g7)
        self.cb_ftps = QCheckBox("FTPS（TLS 1.2以上）で暗号化する — 暗号化されていない接続は拒否")
        self.cb_ftps.setChecked(self.cfg.ftps_enabled)
        self.cb_ftps.toggled.connect(self._on_ftps_toggled)
        f7.addRow(self.cb_ftps)
        self.lb_ca = QLabel()
        self.lb_ca.setWordWrap(True)
        self.lb_ca.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f7.addRow("認証局", self.lb_ca)
        b_card = QPushButton("カードに cacert.pem を書き込む")
        b_card.setToolTip("カメラに登録するルート証明書（公開情報のみ。秘密鍵は含みません）をメモリーカードのルートに書き込みます")
        b_card.clicked.connect(self._write_ca_to_card)
        b_save = QPushButton("ファイルに保存…")
        b_save.clicked.connect(self._save_ca_file)
        b_recreate = QPushButton("認証局を作り直す")
        b_recreate.clicked.connect(self._recreate_ca)
        f7.addRow(self._row(b_card, b_save, b_recreate, stretch=True))
        note = QLabel(
            "<small>手順: ① ［カードに cacert.pem を書き込む］ → ② カードをカメラの<b>スロット1</b>に入れ、"
            "MENU → ネットワーク → ネットワークオプション → <b>ルート証明書のインポート</b> → FTP機能 → OK "
            "→ ③ カメラのサーバー設定で <b>セキュアプロトコル: 入</b> → ④ ここで FTPS を有効化。<br>"
            "<span style='color:#888'>証明書はPCのIPアドレスが変わると自動で発行し直します（カメラへの再登録は不要）。"
            "カメラのネットワーク設定をリセットした場合は再登録が必要です。この認証局はWindowsには登録しません。</span></small>")
        note.setWordWrap(True)
        f7.addRow(note)
        left.addWidget(g7)

        # --- Windows 設定
        g2 = QGroupBox("Windows側の設定を有効化")
        gl = QGridLayout(g2)
        r = 0
        gl.addWidget(QLabel("<b>ファイアウォール</b>"), r, 0)
        self.lb_fw = QLabel("確認中…")
        self.lb_fw.setWordWrap(True)
        gl.addWidget(self.lb_fw, r, 1)
        b_fw = QPushButton("受信を許可（管理者）")
        b_fw.clicked.connect(self.enable_firewall)
        b_fw_rm = QPushButton("規則を削除")
        b_fw_rm.clicked.connect(self.disable_firewall)
        gl.addWidget(self._row(b_fw, b_fw_rm), r, 2)
        r += 1
        self.cb_fw_public = QCheckBox("パブリックネットワークでも許可する（非推奨）")
        gl.addWidget(self.cb_fw_public, r, 1, 1, 2)
        r += 1
        gl.addWidget(QLabel("<b>ネットワーク</b>"), r, 0)
        self.lb_net = QLabel("確認中…")
        self.lb_net.setWordWrap(True)
        gl.addWidget(self.lb_net, r, 1)
        self.cmb_net = QComboBox()
        b_priv = QPushButton("プライベートに変更（管理者）")
        b_priv.clicked.connect(self.set_private)
        gl.addWidget(self._row(self.cmb_net, b_priv), r, 2)
        r += 1
        gl.addWidget(QLabel("<b>電源</b>"), r, 0)
        self.cb_sleep = QCheckBox("カメラからの転送中・整理中だけPCをスリープさせない")
        self.cb_sleep.setChecked(self.cfg.prevent_sleep)
        self.cb_sleep.toggled.connect(self._apply_sleep)
        gl.addWidget(self.cb_sleep, r, 1, 1, 2)
        r += 1
        gl.addWidget(QLabel("<b>直接接続</b>"), r, 0)
        lb_hs = QLabel("ルーターが無い場所では、PCのモバイルホットスポットにカメラを接続できます。")
        lb_hs.setWordWrap(True)
        gl.addWidget(lb_hs, r, 1)
        b_hs = QPushButton("モバイルホットスポット設定")
        b_hs.clicked.connect(lambda: winsetup.open_settings("ms-settings:network-mobilehotspot"))
        gl.addWidget(b_hs, r, 2)
        r += 1
        b_ref = QPushButton("状態を再確認")
        b_ref.clicked.connect(self.refresh_windows_status)
        self.lb_admin = QLabel()
        gl.addWidget(self._row(b_ref, self.lb_admin, stretch=True), r, 0, 1, 3)
        gl.setColumnStretch(1, 1)
        if not winsetup.IS_WINDOWS:
            g2.setToolTip("Windows 以外ではこの項目は利用できません")
        left.addWidget(g2)

        # --- 常駐・自動動作
        g5 = QGroupBox("常駐・自動動作（カメラ接続時に自動で処理）")
        f5 = QFormLayout(g5)
        b_res = QPushButton("おすすめ設定で常駐を有効化")
        b_res.setToolTip("自動起動・FTP自動開始・USB自動取り込み・受信後の自動整理をまとめて有効にします")
        b_res.clicked.connect(self.enable_resident_mode)
        self.lb_resident = QLabel()
        f5.addRow(self._row(b_res, self.lb_resident, stretch=True))
        self.cb_autorun = QCheckBox("Windowsのサインイン時に起動してタスクトレイに常駐")
        self.cb_autorun.setChecked(winsetup.get_autostart())
        self.cb_autorun.toggled.connect(self._apply_autorun)
        f5.addRow(self.cb_autorun)
        self.cb_ftp_autostart = QCheckBox("起動時にFTPサーバーを自動開始（カメラからのWi-Fi/LAN転送を待ち受け）")
        self.cb_ftp_autostart.setChecked(self.cfg.ftp_autostart)
        f5.addRow(self.cb_ftp_autostart)
        self.cb_stop_public = QCheckBox("パブリックネットワーク（外出先Wi-Fi等）ではFTPを自動停止し、戻ったら再開")
        self.cb_stop_public.setChecked(self.cfg.stop_on_public)
        self.cb_stop_public.toggled.connect(lambda _on: self.net_timer.start(500))
        f5.addRow(self.cb_stop_public)
        self.cmb_usb = QComboBox()
        for key, label in USB_ACTIONS:
            self.cmb_usb.addItem(label, key)
        self.cmb_usb.setCurrentIndex(max(0, [k for k, _ in USB_ACTIONS].index(self.cfg.usb_auto_action)
                                         if self.cfg.usb_auto_action in dict(USB_ACTIONS) else 0))
        self.cmb_usb.currentIndexChanged.connect(self._apply_usb_watch)
        self.cb_sony_only = QCheckBox("Sonyのカメラ/カードのみ")
        self.cb_sony_only.setChecked(self.cfg.usb_sony_only)
        f5.addRow("USB/カード接続時", self._row(self.cmb_usb, self.cb_sony_only, stretch=True))
        self.cb_notify = QCheckBox("カメラ接続・取り込み完了を通知する")
        self.cb_notify.setChecked(self.cfg.notify)
        f5.addRow(self.cb_notify)
        lb = QLabel(
            "<small>USB: カメラの <b>USB接続モード</b> を <b>「マスストレージ(MSC)」</b> にして接続（カードリーダーでも可）。"
            "取り込みは常に<b>コピー</b>で、カード内のファイルは削除しません。一度取り込んだファイルは履歴で判定してスキップします。<br>"
            "<span style='color:#888'>※ MTP / PCリモート モードはドライブとして見えないため対象外です。</span></small>")
        lb.setWordWrap(True)
        f5.addRow(lb)
        left.addWidget(g5)

        # --- セキュリティ
        g6 = QGroupBox("セキュリティ")
        f6 = QFormLayout(g6)
        self.ed_allowed = QLineEdit(", ".join(self.cfg.allowed_clients))
        self.ed_allowed.setPlaceholderText("空欄 = 同じLAN内のすべての機器（例: 192.168.1.50）")
        b_lock = QPushButton("最後に接続したカメラに限定")
        b_lock.clicked.connect(self._lock_to_last_client)
        f6.addRow("接続を許可するIP", self._row(self.ed_allowed, b_lock))
        self.sp_minfree = _spin(1, 500, self.cfg.min_free_gb, " GB")
        f6.addRow("空き容量の下限", self._row(self.sp_minfree, QLabel("を下回ったら受信・取り込みを停止"), stretch=True))
        info = QLabel(
            "<small>常時有効な保護: 書き込み専用（PCからの読み出し・削除不可）／受信フォルダ外へのアクセス不可／"
            "写真・動画以外の受信拒否／LAN外からの接続拒否／ログイン5回失敗で30分遮断／"
            "パスワードはWindowsの暗号化機能(DPAPI)で保存／ファイアウォールは同一サブネットのみ許可<br>"
            "<span style='color:#b35900'>FTPS を無効にしている間は通信が暗号化されません。上の「暗号化（FTPS）」の利用をおすすめします。"
            "カメラはDHCP予約でIPを固定して許可IPに登録すると、さらに安全です。</span></small>")
        info.setWordWrap(True)
        f6.addRow(info)
        left.addWidget(g6)
        left.addStretch(1)

        # --- カメラ側手順（受信サーバーのすぐ下）
        g4 = QGroupBox("カメラ（α7 V）に入力する設定")
        v4 = QVBoxLayout(g4)
        self.cmb_guide_cam = QComboBox()
        self.cmb_guide_cam.currentIndexChanged.connect(self._update_camera_guide)
        self.b_show_pw = QPushButton("パスワードを表示")
        self.b_show_pw.setCheckable(True)
        self.b_show_pw.toggled.connect(self._update_camera_guide)
        self.b_cred = QPushButton("ユーザー名・パスワードを変更…")
        self.b_cred.clicked.connect(lambda: self.change_credentials())
        v4.addWidget(self._row(QLabel("設定するカメラ"), self.cmb_guide_cam, self.b_show_pw, self.b_cred, stretch=True))
        self.guide = QTextBrowser()
        self.guide.setOpenExternalLinks(True)
        self.guide.setMinimumHeight(420)
        v4.addWidget(self.guide)
        b_copy = QPushButton("設定値をクリップボードにコピー")
        b_copy.clicked.connect(self._copy_camera_values)
        b_ip = QPushButton("IPアドレスを再取得")
        b_ip.clicked.connect(self._refresh_ips)
        v4.addWidget(self._row(b_copy, b_ip, stretch=True))
        left.insertWidget(1, g4)
        # 1 列に縦に並べてスクロール（左右 2 列だと、狭い画面で左の列が右の列の下に隠れて見切れていた）
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self._scroll_column(left))
        self._ips = winsetup.local_ipv4_addresses()
        return w

    # ================================================================== 整理タブ
    def _build_organize_tab(self) -> QWidget:
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(0, 0, 0, 0)
        v = QVBoxLayout()         # 1 列に縦に並べる（左右 2 列だと狭い画面で文字やボタンが見切れていた）
        top = QVBoxLayout()

        g = QGroupBox("取り込み元")
        gv = QVBoxLayout(g)
        self.lst_src = QListWidget()
        self.lst_src.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.lst_src.setMinimumHeight(70)
        self.lst_src.setMaximumHeight(140)
        for s in self.cfg.extra_sources:
            self.lst_src.addItem(s)
        gv.addWidget(self.lst_src)
        b1 = QPushButton("受信フォルダ")
        b1.clicked.connect(lambda: self._add_source(self.ed_receive.text()))
        b2 = QPushButton("フォルダ追加…")
        b2.clicked.connect(self._browse_source)
        b3 = QPushButton("カード/USBを検出")
        b3.clicked.connect(self._detect_cards)
        b4 = QPushButton("削除")
        b4.clicked.connect(lambda: [self.lst_src.takeItem(self.lst_src.row(i)) for i in self.lst_src.selectedItems()])
        gv.addWidget(self._row(b1, b2, b3, b4))
        b5 = QPushButton("カード安全チェック…")
        b5.setToolTip("カード内の全ファイルが整理先（とバックアップ先）にあるかを確認し、フォーマットしてよいかを判定します")
        b5.clicked.connect(self.manual_card_check)
        gv.addWidget(self._row(b5, stretch=True))
        top.addWidget(g)

        g2 = QGroupBox("整理ルール")
        g2v = QVBoxLayout(g2)
        self.org_tabs = QTabWidget()
        g2v.addWidget(self.org_tabs)
        basic = QWidget()
        f = QFormLayout(basic)
        self.org_tabs.addTab(basic, "基本")
        self.ed_dest = QLineEdit(self.cfg.dest_root)
        bd = QPushButton("参照…")
        bd.clicked.connect(lambda: self._browse_dir(self.ed_dest))
        bo = QPushButton("開く")
        bo.clicked.connect(lambda: self._open_dir(self.ed_dest.text()))
        f.addRow("整理先", self._row(self.ed_dest, bd, bo))
        self.cmb_folder = QComboBox(editable=True)
        self.cmb_folder.addItems(FOLDER_PRESETS)
        self.cmb_folder.setCurrentText(self.cfg.folder_pattern)
        f.addRow("フォルダ構成", self.cmb_folder)
        self.cmb_rename = QComboBox(editable=True)
        self.cmb_rename.addItems([KEEP_NAME if p == "" else p for p in RENAME_PRESETS])
        self.cmb_rename.setCurrentText(self.cfg.rename_pattern or KEEP_NAME)
        f.addRow("ファイル名", self.cmb_rename)
        tok = QLabel(f"<small>使える記号: {html.escape(TOKENS_HELP)}</small>")
        tok.setWordWrap(True)
        f.addRow(tok)
        self.cb_type = QCheckBox("種類別サブフォルダに分ける（RAW / JPEG / HEIF / MOVIE）")
        self.cb_type.setChecked(self.cfg.separate_by_type)
        f.addRow(self.cb_type)
        self.rb_copy = QRadioButton("コピー（元ファイルを残す）")
        self.rb_move = QRadioButton("移動")
        (self.rb_move if self.cfg.move_files else self.rb_copy).setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.rb_copy)
        grp.addButton(self.rb_move)
        self.cb_verify = QCheckBox("コピー後に内容を照合")
        self.cb_verify.setChecked(self.cfg.verify_copy)
        f.addRow("処理", self._row(self.rb_copy, self.rb_move, self.cb_verify, stretch=True))
        self.cb_skip_imported = QCheckBox("取り込み済みのファイルを除外（履歴で高速判定）")
        self.cb_skip_imported.setChecked(self.cfg.skip_imported)
        b_hist = QPushButton("履歴をクリア")
        b_hist.clicked.connect(self._clear_history)
        f.addRow("履歴", self._row(self.cb_skip_imported, b_hist, stretch=True))
        self.lb_example = QLabel()
        self.lb_example.setWordWrap(True)
        self.lb_example.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f.addRow("例", self.lb_example)
        for wdg in (self.cmb_folder, self.cmb_rename):
            wdg.currentTextChanged.connect(self._update_example)
        self.ed_dest.textChanged.connect(self._update_example)
        self.cb_type.toggled.connect(self._update_example)
        self._build_rule_tabs()
        top.addWidget(g2)
        v.addLayout(top)

        bar = QHBoxLayout()
        self.btn_preview = QPushButton("プレビュー")
        self.btn_preview.clicked.connect(lambda: self.start_organize(execute=False))
        self.btn_run = QPushButton("整理を実行")
        self.btn_run.setProperty("kind", "primary")
        self.btn_run.setMinimumHeight(32)
        self.btn_run.clicked.connect(lambda: self.start_organize(execute=True))
        self.btn_cancel = QPushButton("中止")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self._cancel.set)
        self.progress = QProgressBar()
        self.lb_org = QLabel()
        self.ed_label = QLineEdit()
        self.ed_label.setPlaceholderText("イベント名（任意）")
        self.ed_label.setToolTip("{label} / {_label} に入ります（例: 沖縄旅行）。手動の整理だけに使い、自動整理では空になります。")
        self.ed_label.setMaximumWidth(180)
        self.ed_label.textChanged.connect(self._update_example)
        bar.addWidget(self.ed_label)
        for x in (self.btn_preview, self.btn_run, self.btn_cancel):
            bar.addWidget(x)
        bar.addWidget(self.progress, 1)
        bar.addWidget(self.lb_org)
        v.addLayout(bar)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["状態", "元ファイル", "撮影日時", "日時の取得元", "振り分け先"])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.setWordWrap(False)
        self.table.setMinimumHeight(320)
        v.addWidget(self.table, 1)
        outer.addWidget(self._scroll_column(v, 1100))
        return w

    def _build_rule_tabs(self) -> None:
        c = self.cfg
        # --- ④⑤ 時刻・イベント
        w = QWidget()
        f = QFormLayout(w)
        self.sp_shift = _spin(-24 * 60, 24 * 60, c.time_shift_minutes, " 分")
        self.sp_shift.setToolTip("カメラの時計がずれていた分を補正します（例: 5分遅れていたなら +5）")
        b_calc = QPushButton("ずれを計算…")
        b_calc.clicked.connect(self._calc_time_shift)
        f.addRow("時計ずれ補正", self._row(self.sp_shift, b_calc, stretch=True))
        self.cb_tz = QCheckBox("撮影地の時差を PC の時刻に換算（カメラにタイムゾーンが記録されている場合）")
        self.cb_tz.setChecked(c.normalize_timezone)
        f.addRow(self.cb_tz)
        self.sp_gap = QDoubleSpinBox()
        self.sp_gap.setRange(0.5, 72)
        self.sp_gap.setSingleStep(0.5)
        self.sp_gap.setValue(float(c.event_gap_hours))
        self.sp_gap.setSuffix(" 時間")
        f.addRow("イベントの区切り", self._row(self.sp_gap, QLabel("以上撮影が空いたら {event} を分ける"), stretch=True))
        lb = QLabel("<small>フォルダ構成に <b>{event}</b> を使うと、撮影の間隔でまとまり（例: 2025-12-24, 2025-12-24_2）に分かれます。"
                    "<b>{label}</b> は下のイベント名欄の値です。</small>")
        lb.setWordWrap(True)
        f.addRow(lb)
        for wdg in (self.sp_shift, self.sp_gap):
            wdg.valueChanged.connect(self._update_example)
        self.org_tabs.addTab(w, "時刻・イベント")

        # --- ⑥⑨ 選別
        w = QWidget()
        f = QFormLayout(w)
        self.cmb_pick = QComboBox()
        self.cmb_pick.addItems(["使わない", "★1以上", "★2以上", "★3以上", "★4以上", "★5"])
        self.cmb_pick.setCurrentIndex(max(0, min(5, int(c.pick_min_rating))))
        f.addRow("レーティング", self.cmb_pick)
        self.cb_pick_prot = QCheckBox("プロテクトしたファイルも選別フォルダへ")
        self.cb_pick_prot.setChecked(c.pick_protected)
        f.addRow(self.cb_pick_prot)
        self.ed_pick = QLineEdit(c.pick_folder)
        f.addRow("選別フォルダ名", self.ed_pick)
        self.cb_proxy = QCheckBox("プロキシ動画（M4ROOT/SUB）も取り込む → PROXY フォルダ")
        self.cb_proxy.setChecked(c.include_proxies)
        f.addRow(self.cb_proxy)
        lb = QLabel("<small>カメラで付けた★やプロテクトで、日付フォルダ内の選別フォルダ（例: …/2025-12-24/PICK）に分けます。"
                    "RAW+JPEG は組で同じ場所に置きます。プロテクトされたファイルは「移動」でもカードから削除しません。</small>")
        lb.setWordWrap(True)
        f.addRow(lb)
        self.org_tabs.addTab(w, "選別")

        # --- ② バックアップ
        w = QWidget()
        f = QFormLayout(w)
        self.lst_backup = QListWidget()
        self.lst_backup.setMaximumHeight(90)
        for t in c.backup_targets:
            self.lst_backup.addItem(t)
        b_add = QPushButton("追加…")
        b_add.clicked.connect(self._add_backup_target)
        b_del = QPushButton("削除")
        b_del.clicked.connect(self._remove_backup_target)
        f.addRow("バックアップ先", self.lst_backup)
        self.cb_backup_verify = QCheckBox("コピー後に内容を照合")
        self.cb_backup_verify.setChecked(c.backup_verify)
        b_now = QPushButton("今すぐバックアップ")
        b_now.clicked.connect(lambda: self.run_backup_async(manual=True))
        f.addRow(self._row(b_add, b_del, self.cb_backup_verify, b_now, stretch=True))
        self.lb_backup = QLabel()
        self.lb_backup.setWordWrap(True)
        f.addRow(self.lb_backup)
        lb = QLabel("<small>整理したファイルを外付けドライブや NAS にも保存します。未接続の間は待ち行列に残し、"
                    "接続されたとき・起動時・次の整理後に自動で追いつきます。バックアップ先から削除はしません。</small>")
        lb.setWordWrap(True)
        f.addRow(lb)
        self.cb_card_check = QCheckBox("USB/カードからの取り込み後に安全チェック（フォーマットしてよいか）を通知")
        self.cb_card_check.setChecked(c.card_check_after_import)
        f.addRow(self.cb_card_check)
        self.org_tabs.addTab(w, "バックアップ")
        self._update_backup_label()

        # --- ⑧⑪ 共有・連携
        w = QWidget()
        f = QFormLayout(w)
        self.cb_share = QCheckBox("共有用の縮小 JPEG を作る（位置情報などのメタデータは含めません）")
        self.cb_share.setChecked(c.share_enabled)
        f.addRow(self.cb_share)
        self.ed_share = QLineEdit(c.share_root)
        bs = QPushButton("参照…")
        bs.clicked.connect(lambda: self._browse_dir(self.ed_share))
        f.addRow("出力先", self._row(self.ed_share, bs))
        self.sp_share_edge = _spin(640, 8000, c.share_long_edge, " px")
        self.sp_share_q = _spin(50, 100, c.share_quality)
        self.cb_share_pick = QCheckBox("選別したものだけ")
        self.cb_share_pick.setChecked(c.share_only_picked)
        f.addRow("長辺", self._row(self.sp_share_edge, QLabel("画質"), self.sp_share_q, self.cb_share_pick, stretch=True))
        self.cb_post_open = QCheckBox("整理後に取り込んだフォルダを開く")
        self.cb_post_open.setChecked(c.post_open_folder)
        f.addRow(self.cb_post_open)
        self.ed_post_app = QLineEdit(c.post_launch_app)
        self.ed_post_app.setPlaceholderText("例: Lightroom / Capture One / Imaging Edge の .exe")
        ba = QPushButton("選択…")
        ba.clicked.connect(self._choose_post_app)
        f.addRow("整理後に起動", self._row(self.ed_post_app, ba))
        self.ed_hot = QLineEdit(c.hotfolder)
        self.ed_hot.setPlaceholderText("空欄 = 使わない")
        bh = QPushButton("参照…")
        bh.clicked.connect(lambda: self._browse_dir(self.ed_hot))
        f.addRow("監視フォルダへコピー", self._row(self.ed_hot, bh))
        lb = QLabel("<small>起動するアプリには取り込んだフォルダだけを引数に渡します（コマンドの実行はできません）。"
                    "フォルダを開く・アプリ起動は手動とUSBの取り込みで行い、FTPの自動整理では行いません。"
                    "監視フォルダは編集ソフトの自動読み込み用で、新しく整理したファイルをコピーします。</small>")
        lb.setWordWrap(True)
        f.addRow(lb)
        self.org_tabs.addTab(w, "共有・連携")

    def _build_log_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.txt_log = QPlainTextEdit(readOnly=True)
        self.txt_log.setMaximumBlockCount(5000)
        self.txt_log.setFont(QFont("Consolas", 9))
        v.addWidget(self.txt_log)
        b = QPushButton("ログフォルダを開く")
        b.clicked.connect(lambda: self._open_dir(str(config_dir())))
        v.addWidget(self._row(b, stretch=True))
        return w

    def _build_tray(self) -> None:
        self.tray: Optional[QSystemTrayIcon] = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.app_icon, self)
        self.tray.setToolTip(APP_TITLE)
        m = QMenu()
        a_show = QAction("画面を開く", self)
        a_show.triggered.connect(self._show_normal)
        self.a_tray_ftp = QAction("受け取りを始める", self)
        self.a_tray_ftp.triggered.connect(self._tray_toggle)
        a_quit = QAction("終了", self)
        a_quit.triggered.connect(self.quit_app)
        m.addAction(a_show)
        m.addAction(self.a_tray_ftp)
        m.addSeparator()
        m.addAction(a_quit)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(
            lambda r: self._show_normal() if r in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick) else None)
        self.tray.show()
        self._tray_menu = m

    def _tray_toggle(self) -> None:
        if not self.cfg.setup_done:        # 設定前: 手順（パソコンの準備・カメラの設定）が見えるようにホームを出す
            self._show_normal()
            self.shell.go("home")
        self.toggle_ftp()

    @staticmethod
    def _scroll_column(layout, max_width: int = 1000) -> QScrollArea:
        """設定項目を 1 列に並べ、縦にスクロールする。幅が足りないときだけ横スクロールを出す（重ならない・見切れない）"""
        col = QWidget()
        col.setLayout(layout)
        col.setMaximumWidth(max_width)
        holder = QWidget()
        h = QHBoxLayout(holder)
        h.setContentsMargins(0, 8, 12, 8)
        h.addWidget(col, 1)
        h.addStretch(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(holder)
        return scroll

    # ================================================================== 共通ヘルパー
    @staticmethod
    def _row(*widgets, stretch: bool = False) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        for x in widgets:
            h.addWidget(x)
        if stretch:
            h.addStretch(1)
        return w

    def _browse_dir(self, edit: QLineEdit) -> None:
        d = QFileDialog.getExistingDirectory(self, "フォルダを選択", edit.text())
        if d:
            edit.setText(str(Path(d)))

    def _open_dir(self, path: str) -> None:
        p = Path(path)
        p.mkdir(parents=True, exist_ok=True)
        winsetup.open_folder(str(p))

    def _run_async(self, fn: Callable, callback: Callable) -> None:
        def work():
            try:
                r = fn()
            except Exception as e:  # noqa: BLE001
                r = e
            self.bridge.async_done.emit(callback, r)
        threading.Thread(target=work, daemon=True).start()

    def log(self, msg: str) -> None:
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
        self.txt_log.appendPlainText(line)
        self.status.showMessage(msg, 8000)
        try:
            path = config_dir() / "SonyCamLink.log"
            if path.exists() and path.stat().st_size > LOG_MAX_BYTES:  # 1MB で世代交代（最大2世代）
                os.replace(path, path.with_suffix(".log.1"))
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def _collect_cfg(self) -> AppConfig:
        c = self.cfg
        c.receive_dir = self.ed_receive.text().strip()
        c.ftp_port = self.sp_port.value()
        c.passive_start = self.sp_pstart.value()
        c.passive_end = self.sp_pend.value()
        c.cameras = [dict(a) for a in self.accounts]
        if self.accounts:      # 旧形式の項目も 1 台目に合わせておく
            c.ftp_user = self.accounts[0].get("user", c.ftp_user)
            c.ftp_password = self.accounts[0].get("password", c.ftp_password)
        c.auto_organize = self.cb_auto_org.isChecked()
        c.auto_organize_delay_sec = self.sp_delay.value()
        c.organize_live = self.cb_live.isChecked()
        c.ftp_autostart = self.cb_ftp_autostart.isChecked()
        c.prevent_sleep = self.cb_sleep.isChecked()
        c.stop_on_public = self.cb_stop_public.isChecked()
        c.usb_auto_action = self.cmb_usb.currentData() or "off"
        c.usb_sony_only = self.cb_sony_only.isChecked()
        c.notify = self.cb_notify.isChecked()
        c.allowed_clients = [x.strip() for x in self.ed_allowed.text().replace("、", ",").split(",") if x.strip()]
        c.min_free_gb = self.sp_minfree.value()
        c.skip_imported = self.cb_skip_imported.isChecked()
        c.ftps_enabled = self.cb_ftps.isChecked()
        c.dest_root = self.ed_dest.text().strip()
        c.folder_pattern = self.cmb_folder.currentText().strip() or FOLDER_PRESETS[0]
        rp = self.cmb_rename.currentText().strip()
        c.rename_pattern = "" if rp == KEEP_NAME else rp
        c.separate_by_type = self.cb_type.isChecked()
        c.move_files = self.rb_move.isChecked()
        c.verify_copy = self.cb_verify.isChecked()
        c.extra_sources = [self.lst_src.item(i).text() for i in range(self.lst_src.count())]
        c.time_shift_minutes = self.sp_shift.value()
        c.normalize_timezone = self.cb_tz.isChecked()
        c.event_gap_hours = self.sp_gap.value()
        c.pick_min_rating = self.cmb_pick.currentIndex()
        c.pick_protected = self.cb_pick_prot.isChecked()
        c.pick_folder = self.ed_pick.text().strip() or "PICK"
        c.include_proxies = self.cb_proxy.isChecked()
        c.backup_targets = [self.lst_backup.item(i).text() for i in range(self.lst_backup.count())]
        c.backup_verify = self.cb_backup_verify.isChecked()
        c.card_check_after_import = self.cb_card_check.isChecked()
        c.share_enabled = self.cb_share.isChecked()
        c.share_root = self.ed_share.text().strip()
        c.share_long_edge = self.sp_share_edge.value()
        c.share_quality = self.sp_share_q.value()
        c.share_only_picked = self.cb_share_pick.isChecked()
        c.post_open_folder = self.cb_post_open.isChecked()
        c.post_launch_app = self.ed_post_app.text().strip()
        c.hotfolder = self.ed_hot.text().strip()
        return c

    def save_config(self) -> None:
        try:
            self._collect_cfg().save()
        except OSError as e:
            self.log(f"設定の保存に失敗: {e}")

    # ================================================================== FTP
    def toggle_ftp(self) -> None:
        if self.ftp.running:
            self._ftp_desired = False
            self._ftp_suspended = ""
            self.stop_ftp()
        else:
            self._ftp_desired = True
            self._ftp_suspended = ""
            self.start_ftp()

    def _policy(self) -> SecurityPolicy:
        c = self.cfg
        return SecurityPolicy(allowed_clients=list(c.allowed_clients), min_free_bytes=c.min_free_gb * 1024 ** 3)

    def start_ftp(self) -> None:
        self._ftp_desired = True
        c = self._collect_cfg()
        import ipaddress
        for a in c.allowed_clients:
            try:
                ipaddress.ip_network(a, strict=False)
            except ValueError:
                QMessageBox.warning(self, APP_NAME, f"接続を許可するIPの形式が不正です: {a}")
                return
        accounts = [FtpAccount(name=a.get("name", ""), user=a.get("user", ""), password=a.get("password", ""),
                               folder=a.get("folder", ""), allowed_ip=a.get("allowed_ip", ""),
                               enabled=bool(a.get("enabled", True))) for a in self.accounts]
        if not any(a.enabled and a.user and a.password for a in accounts):
            QMessageBox.warning(self, APP_NAME, "有効なカメラ（ユーザー名とパスワード）を設定してください。")
            return
        if c.passive_start > c.passive_end:
            QMessageBox.warning(self, APP_NAME, "パッシブ用ポートの範囲が不正です。")
            return
        tls = None
        if c.ftps_enabled:
            try:
                tls, ips = self._make_tls_context()
            except Exception as e:  # noqa: BLE001
                self.log(f"FTPS 証明書の準備に失敗: {e}")
                QMessageBox.critical(self, APP_NAME, f"FTPS の証明書を準備できません: {e}")
                return
        try:
            self.ftp.start(c.receive_dir, c.ftp_port, passive_range=(c.passive_start, c.passive_end),
                           policy=self._policy(), tls_context=tls, accounts=accounts)
        except ValueError as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return
        except OSError as e:
            hint = ""
            if c.ftp_port < 1024 and not winsetup.IS_WINDOWS:
                hint = "\n1024未満のポートは管理者権限が必要です。"
            elif winsetup.port_in_use(c.ftp_port):
                hint = (f"\nポート {c.ftp_port} は他のアプリ（IIS の FTP サービス等）が使用中です。"
                        "\n別のポート（例: 2121）に変更し、カメラ側のポート設定も合わせてください。")
            QMessageBox.critical(self, APP_NAME, f"FTPサーバーを開始できません: {e}{hint}")
            self.log(f"FTPサーバー開始失敗: {e}")
            return
        if tls is not None:
            self._cert_ips = set(ips)
            self.log(f"サーバー証明書を発行: {', '.join(sorted(ips))}")
        self.save_config()
        self._apply_sleep()
        self._update_ftp_ui()

    def _make_tls_context(self):
        ips = [a.ip for a in self._ips if a.ip]
        if not ips:
            ips = [a.ip for a in winsetup.local_ipv4_addresses() if a.ip]
        host = socket.gethostname()
        ctx, _cert = self.certs.ssl_context(ips, [host] if host else [])
        return ctx, ips

    def _restart_ftp_for_new_ip(self) -> None:
        """IP が変わったら証明書を発行し直すため再起動（転送中は終わるまで待つ）"""
        if not (self.ftp.running and self.ftp.tls):
            return
        if set(a.ip for a in self._ips if a.ip) == self._cert_ips:
            return
        if self.ftp.active_sessions:
            self._cert_restart_pending = True
            return
        self._cert_restart_pending = False
        self.log("IPアドレスが変わったため、FTPS証明書を発行し直して再起動します")
        self.ftp.stop()
        self.start_ftp()

    # ------------------------------------------------------------------ FTPS 証明書
    @property
    def certs(self):
        if self._certs is None:
            from .certs import CertificateManager
            self._certs = CertificateManager(self._certs_dir)
        return self._certs

    def _update_ca_label(self) -> None:
        if not (self._certs_dir / "ca_cert.pem").exists():
            self.lb_ca.setText("<small>未作成（FTPS を有効にするか、cacert.pem を書き出すと作成されます）</small>")
            return
        if self._certs is None and not self.cb_ftps.isChecked():
            self.lb_ca.setText("<small>作成済み（FTPS を有効にすると詳細を表示）</small>")
            return
        ca = self.certs.load_or_create_ca()
        fp = ca.fingerprint
        self.lb_ca.setText(f"<small>作成済み — 有効期限 {ca.not_after:%Y-%m-%d}<br>"
                           f"SHA-256 指紋: {fp[:47]}<br>{fp[48:]}</small>")

    def _on_ftps_toggled(self, on: bool) -> None:
        if on and not self.certs.has_ca():
            self.certs.load_or_create_ca()
            self.log("FTPS 用の認証局を作成しました")
        self._update_ca_label()
        self._update_camera_guide()
        if on and not self._ca_written_once():
            QMessageBox.information(
                self, APP_NAME,
                "FTPS を使うには、先にカメラへルート証明書（cacert.pem）を登録してください。\n\n"
                "［カードに cacert.pem を書き込む］→ カメラで「ルート証明書のインポート」→ "
                "サーバー設定で「セキュアプロトコル: 入」。\n\n"
                "設定は FTP サーバーを次回開始したときに反映されます。")

    def _ca_written_once(self) -> bool:
        return (self._certs_dir / ".exported").exists()

    def _mark_exported(self) -> None:
        try:
            (self._certs_dir / ".exported").write_text(datetime.now().isoformat())
        except OSError:
            pass

    def _write_ca_to_card(self) -> None:
        vols = find_camera_volumes(sony_only=False)
        if not vols:
            QMessageBox.information(self, APP_NAME,
                                    "メモリーカードが見つかりません。\nカードリーダーに挿すか、カメラを"
                                    "マスストレージで接続してください。\n（［ファイルに保存…］で任意の場所にも保存できます）")
            return
        if len(vols) == 1:
            vol = vols[0]
        else:
            names = [f"{v.root} {v.label}".strip() for v in vols]
            choice, ok = QInputDialog.getItem(self, APP_NAME, "書き込むカードを選択", names, 0, False)
            if not ok:
                return
            vol = vols[names.index(choice)]
        target = vol.root / CAMERA_FILE_NAME
        if target.exists() and not self.certs.camera_file_matches(vol.root):
            if QMessageBox.question(self, APP_NAME, f"{target} は別の証明書です。上書きしますか？") != QMessageBox.Yes:
                return
        try:
            path = self.certs.export_camera_file(vol.root)
        except OSError as e:
            QMessageBox.critical(self, APP_NAME, f"書き込みに失敗しました: {e}")
            return
        self._mark_exported()
        self._update_ca_label()
        self.log(f"ルート証明書を書き込みました: {path}")
        QMessageBox.information(
            self, APP_NAME,
            f"{path} に書き込みました。\n\n"
            "カードをカメラのスロット1に入れ、\nMENU → ネットワーク → ネットワークオプション → "
            "ルート証明書のインポート → FTP機能 → OK\nを実行してください。")

    def _save_ca_file(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "ルート証明書を保存", CAMERA_FILE_NAME, "PEM (*.pem)")
        if not path:
            return
        try:
            self.certs.export_camera_file(Path(path))
        except OSError as e:
            QMessageBox.critical(self, APP_NAME, f"保存に失敗しました: {e}")
            return
        self._mark_exported()
        self._update_ca_label()
        self.log(f"ルート証明書を保存しました: {path}（カードのルートに cacert.pem の名前で置いてください）")

    def _recreate_ca(self) -> None:
        if QMessageBox.question(
                self, APP_NAME,
                "認証局を作り直すと、カメラに登録済みの証明書は使えなくなります。\n"
                "カメラへ cacert.pem を登録し直す必要があります。続けますか？") != QMessageBox.Yes:
            return
        self.certs.recreate_ca()
        try:
            (self._certs_dir / ".exported").unlink()
        except OSError:
            pass
        self._update_ca_label()
        self.log("認証局を作り直しました")
        if self.ftp.running and self.ftp.tls:
            self.ftp.stop()
            self.start_ftp()

    def stop_ftp(self) -> None:
        self.ftp.stop()
        self._apply_sleep()
        self._update_ftp_ui()

    def _update_ftp_ui(self) -> None:
        on = self.ftp.running
        self.btn_ftp.setText("■ FTPサーバー停止" if on else "▶ FTPサーバー開始")
        if (self.btn_ftp.property("kind") or "") != ("" if on else "primary"):
            self.btn_ftp.setProperty("kind", "" if on else "primary")
            repolish(self.btn_ftp)
        if on and self.ftp.active_sessions:
            st = f"<b style='color:#1565c0'>● カメラ接続中</b>（受信 {self.ftp.received_count} 件）"
        elif on:
            st = (f"<b style='color:#1a7f37'>● 受信待機中</b>（{'🔒FTPS' if self.ftp.tls else 'FTP'}・"
                  f"受信 {self.ftp.received_count} 件）")
        elif self._ftp_suspended:
            st = f"<b style='color:#b35900'>● 自動停止中</b>（{html.escape(self._ftp_suspended)}）"
        else:
            st = "<span style='color:#888'>● 停止中</span>"
        self.lb_ftp.setText(st)
        for wdg in (self.ed_receive, self.sp_port, self.sp_pstart, self.sp_pend, self.b_cams,
                    self.ed_allowed, self.sp_minfree, self.cb_ftps):
            wdg.setEnabled(not on)
        self.lb_resident.setText(self._resident_summary())
        self._refresh_simple()
        if self.tray:
            self.a_tray_ftp.setText("受け取りを止める" if on else "受け取りを始める")
            ftp = ("カメラから受け取っています" if self.ftp.active_sessions else "受け取れます") if on else \
                ("一時停止中" if self._ftp_suspended else "止まっています")
            usb = {"auto": "自動で取り込む", "ask": "たずねてから取り込む", "off": "何もしない"}[self.cmb_usb.currentData() or "off"]
            enc = "（暗号化）" if on and self.ftp.tls else ""
            self.tray.setToolTip(f"{APP_TITLE}\nWi-Fi: {ftp}{enc}\nカード: {usb}")

    def _resident_summary(self) -> str:
        parts = []
        parts.append("自動起動 ✔" if self.cb_autorun.isChecked() else "自動起動 ✖")
        parts.append("FTP自動開始 ✔" if self.cb_ftp_autostart.isChecked() else "FTP自動開始 ✖")
        parts.append("USB監視 ✔" if (self.cmb_usb.currentData() or "off") != "off" else "USB監視 ✖")
        return "<small>" + " ／ ".join(parts) + "</small>"

    def enable_resident_mode(self) -> None:
        self.cb_autorun.setChecked(True)
        self.cb_ftp_autostart.setChecked(True)
        self.cb_stop_public.setChecked(True)
        self.cb_auto_org.setChecked(True)
        self.cb_notify.setChecked(True)
        self.cb_sleep.setChecked(True)
        self.cmb_usb.setCurrentIndex(0)
        self.save_config()
        if not self.ftp.running:
            self._ftp_desired = True
            self._check_network_policy() if self._net_policy_active() else self.start_ftp()
        self._update_ftp_ui()
        self.log("常駐モードを有効化しました")
        if winsetup.IS_WINDOWS:
            self.refresh_windows_status()

    # ------------------------------------------------------------------ カメラ接続（FTP）
    def _on_session(self, event: str, ip: str, name: str = "") -> None:
        if event == "login":
            self._last_client_ip = ip
            self._last_login = (datetime.now(), name or "カメラ", ip)
            if not self.cfg.ftp_connected_once or not self.cfg.setup_done:
                self.cfg.ftp_connected_once = True    # ホームの「2. カメラの設定」を畳む
                self.cfg.setup_done = True            # 以後は自動起動でトレイに常駐してよい
                self.save_config()
            now = time.monotonic()
            who = f"{name}（{ip}）" if name else ip
            # 同じカメラの再接続で通知が連発しないよう 10 分間は抑止
            if self.cb_notify.isChecked() and now - self._notified_at.get(ip, -1e9) > 600:
                self._notified_at[ip] = now
                self._notify(f"カメラが接続しました: {who}。受信したファイルは自動で整理されます。"
                             if self.cb_auto_org.isChecked() else f"カメラが接続しました: {who}")
        elif event == "logout" and self._cert_restart_pending and not self.ftp.active_sessions:
            QTimer.singleShot(1000, self._restart_ftp_for_new_ip)
        if event == "logout" and not self.ftp.active_sessions:
            if self._grouper.pending:
                self._settle_live()      # カメラが切断 = 最後の撮影も送り終わった
            self._finish_live_if_idle()
        self._apply_sleep()
        self._update_ftp_ui()

    def _lock_to_last_client(self) -> None:
        if not self._last_client_ip:
            QMessageBox.information(self, APP_NAME, "まだカメラが接続していません。カメラから一度接続してから押してください。")
            return
        if self.ftp.running:
            QMessageBox.information(self, APP_NAME, "FTPサーバーを停止してから変更してください。")
            return
        self.ed_allowed.setText(self._last_client_ip)
        self.save_config()
        self.log(f"接続を許可するIPを {self._last_client_ip} に限定しました")

    def _notify(self, msg: str) -> None:
        if self.tray and self.cb_notify.isChecked():
            self.tray.showMessage(APP_TITLE, msg, QSystemTrayIcon.Information, 5000)

    # ------------------------------------------------------------------ ネットワーク判定
    def _net_policy_active(self) -> bool:
        return winsetup.IS_WINDOWS and self.cb_stop_public.isChecked()

    def _check_network_policy(self) -> None:
        if self.ftp.running and self.ftp.tls:
            self._refresh_ips()   # IP が変わっていれば証明書を発行し直す
        if not self._net_policy_active():
            if self._ftp_suspended:   # 設定がオフにされた
                self._ftp_suspended = ""
                if self._ftp_desired and not self.ftp.running:
                    self.start_ftp()
            elif self._ftp_desired and not self.ftp.running:
                self.start_ftp()
            self._update_ftp_ui()
            return
        self._run_async(winsetup.network_profiles, self._apply_network_policy)

    def _apply_network_policy(self, res) -> None:
        if isinstance(res, Exception):
            res = []
        if not res:
            # ネットワーク未接続: 受け付ける相手がいないので状態は変えない（初回は開始しておく）
            if self._ftp_desired and not self.ftp.running and not self._ftp_suspended:
                self.start_ftp()
            return
        trusted = any(p.get("Category") in ("Private", "DomainAuthenticated") for p in res)
        if trusted:
            self._untrusted_since = 0.0
        elif self.ftp.running:
            # 再接続・DHCP 更新の直後は Windows が一時的に「識別中（パブリック扱い）」と返すことがある。
            # すぐ止めると転送中のカメラが切断されるので、15 秒後にもう一度確かめてから止める
            now = time.monotonic()
            if not self._untrusted_since:
                self._untrusted_since = now
            if now - self._untrusted_since < 15:
                self.net_timer.start(5000)
                return
        if not trusted:
            self._untrusted_since = 0.0
            if self.ftp.running:
                self.ftp.stop()
                self._notify("パブリックネットワークに接続したため、FTPサーバーを自動停止しました。")
            if self._ftp_desired:
                self._ftp_suspended = "パブリックネットワーク接続中"
                self.log("パブリックネットワークのためFTPサーバーを停止しています")
        elif self._ftp_desired and not self.ftp.running:
            was = self._ftp_suspended
            self._ftp_suspended = ""
            self.start_ftp()
            if was and self.ftp.running:
                self._notify("プライベートネットワークに戻ったため、FTPサーバーを再開しました。")
        self._apply_sleep()
        self._update_ftp_ui()
        if self.isVisible():
            self._show_net(res)

    # ------------------------------------------------------------------ USB 自動取り込み
    def _apply_usb_watch(self, *_args) -> None:
        backup_drives = any(Path(t).drive and not t.startswith("\\\\") for t in self.cfg.backup_targets)
        if (self.cmb_usb.currentData() or "off") == "off" and not backup_drives:
            self.drive_timer.stop()
        else:
            self.drive_watcher = DriveWatcher()   # 既に挿さっているドライブは対象外
            self.drive_timer.start()
        if hasattr(self, "lb_resident"):
            self._update_ftp_ui()

    def _poll_drives(self) -> None:
        new = self.drive_watcher.poll()
        if new and any(Path(t).anchor and any(os.path.normcase(Path(t).anchor) == os.path.normcase(str(r))
                                               for r in new) for t in self.cfg.backup_targets):
            QTimer.singleShot(5000, self.run_backup_async)    # バックアップ用ドライブが接続された
        for root in new:
            # マウント直後はアクセスできないことがあるので少し待つ
            QTimer.singleShot(2000, lambda r=root: self._on_new_drive(r))

    def _on_new_drive(self, root: Path, retry: int = 2) -> None:
        if (self.cmb_usb.currentData() or "off") == "off":
            return
        sony_only = self.cb_sony_only.isChecked()
        vol = inspect_volume(root, sony_only)
        if vol is None:
            if retry and root.exists():
                QTimer.singleShot(2000, lambda: self._on_new_drive(root, retry - 1))
            return
        action = self.cmb_usb.currentData() or "off"
        label = f"{vol.root} {vol.label}".strip()
        self.log(f"カメラ/カードを検出: {label}")
        if action == "off":
            return
        if action == "ask":
            self._show_normal()
            ans = QMessageBox.question(self, APP_NAME, f"カメラ/カード（{label}）を検出しました。\n整理先へ取り込みますか？")
            if ans != QMessageBox.Yes:
                return
        self._usb_queue.append(vol)
        self._process_usb_queue()

    def _process_usb_queue(self) -> None:
        if self._org_running or not self._usb_queue:
            return
        vol = self._usb_queue.pop(0)
        if not vol.root.exists():
            self.log(f"取り込み中止（取り外されました）: {vol.root}")
            return self._process_usb_queue()
        self._notify(f"{vol.root} から取り込みを開始します")
        opts = self._options(move=False)   # カードからは常にコピー
        self._start_worker(vol.sources, opts, execute=True, auto=True, label=f"USB({vol.root})",
                           use_history=True)

    def _on_file_received(self, path: str) -> None:
        self._update_ftp_ui()
        if not self.cb_auto_org.isChecked():
            return
        if self.cb_live.isChecked():
            # 次の撮影が届いたら、前の撮影はそろった（RAW+JPEG、動画+XML）→ すぐ振り分ける
            for shot in self._grouper.add(Path(path)):
                self._submit_live(shot)
            self.live_timer.start(LIVE_SETTLE_MS)
            self._apply_sleep()
        else:
            self._pending.append(Path(path))
            self.auto_timer.start(self.sp_delay.value() * 1000)

    # ------------------------------------------------------------------ 受信しながら振り分け
    def _settle_live(self) -> None:
        """しばらく新しいファイルが来ない → 最後の撮影も揃ったとみなす（転送途中なら待つ）"""
        if self.ftp.receiving:
            self.live_timer.start(LIVE_SETTLE_MS)
            return
        shot = self._grouper.flush()
        if shot:
            self._submit_live(shot)

    def _submit_live(self, files: list[Path]) -> None:
        files = [p for p in files if p.exists()]
        if not files:
            return
        extra = []   # 別々に届いたサイドカー（XML/XMP）が受信フォルダに残っていれば一緒に
        for p in files:
            for sc in p.parent.glob(p.stem + "*"):
                if sc.suffix.lower() in (".xml", ".xmp") and sc not in files and sc not in extra:
                    extra.append(sc)
        opts = self._options(move=True)
        opts.live = self._live_state
        self._live.submit(files + extra, opts, self._post_settings())

    def _live_process(self, files: list[Path], opts: OrganizeOptions, post: dict) -> None:
        """ワーカースレッド: 1 撮影分を振り分ける。バックアップは受信が終わってからまとめて行う"""
        winsetup.set_background_mode(True)   # 受信や PC 操作を妨げないよう I/O 優先度を下げる
        try:
            with self._exec_lock:
                files = [p for p in files if p.exists()]   # 手動の整理などで既に移動済みなら何もしない
                if not files:
                    return
                need = sum(p.stat().st_size for p in files)
                target = Path(opts.dest_root)
                while not target.exists() and target.parent != target:
                    target = target.parent
                if shutil.disk_usage(target).free - need < self.cfg.min_free_gb * 1024 ** 3:
                    raise OSError("整理先の空き容量が不足しているため、受信フォルダに残しました")
                plan = build_plan(files, opts)
                stats = execute_plan(plan, opts.verify_copy)
                self._after_organize(plan, opts, stats, post, run_backup=False)
            self.bridge.live_done.emit((plan, stats, None))
        except Exception as e:  # noqa: BLE001
            self.bridge.live_done.emit(([], None, e))
        finally:
            winsetup.set_background_mode(False)

    def _on_live_done(self, res) -> None:
        plan, stats, err = res
        t = self._live_total
        if err:
            t["errors"] += 1
            self.log(f"[受信中の振り分け] エラー: {err}")
        else:
            self._append_table(plan)
            for p in plan:
                if p.error:
                    self.log(f"  振り分けエラー: {p.src.name} → {p.error}")
                elif p.done:
                    try:
                        rel = p.dst.relative_to(self.cfg.dest_root)
                    except ValueError:
                        rel = p.dst
                    if p.action == "skip":
                        self.log(f"振り分け: {p.src.name} は {rel} に同じファイルがあるため"
                                 + ("受信フォルダから削除しました" if "削除" in p.reason else "スキップしました"))
                    else:
                        self.log(f"振り分け: {p.src.name} → {rel}")
            t["moved"] += stats.get("moved", 0) + stats.get("copied", 0)
            t["skipped"] += stats.get("skipped", 0)
            t["errors"] += stats.get("errors", 0)
            t["bytes"] += stats.get("bytes", 0)
            if stats.get("folder"):
                t["folders"].add(stats["folder"])
        self.lb_org.setText(f"受信しながら振り分け中: {t['moved']} 件" + (f"（エラー {t['errors']}）" if t["errors"] else ""))
        self._apply_sleep()
        self._update_ftp_ui()
        self._finish_live_if_idle()

    def _finish_live_if_idle(self) -> None:
        """受信も振り分けも終わったら、まとめて報告してバックアップを行う"""
        if self._live.busy or self._grouper.pending or self.ftp.receiving or self.ftp.active_sessions:
            return
        t = self._live_total
        if not (t["moved"] or t["skipped"] or t["errors"]):
            return
        msg = (f"[FTP受信] 振り分け完了: {t['moved']} 件 / スキップ {t['skipped']} / エラー {t['errors']}"
               f"  ({t['bytes'] / 1e6:.1f} MB)")
        self.lb_org.setText(msg)
        self.log(msg)
        folder = os.path.commonpath(list(t["folders"])) if t["folders"] else ""
        self._notify(f"{t['moved']} 件を振り分けました" + (f"（{folder}）" if folder else ""))
        self._live_total = {"moved": 0, "skipped": 0, "errors": 0, "bytes": 0, "folders": set()}
        if folder:   # FTP 受信では「フォルダを開く/アプリ起動」は行わない（まとめて整理する場合と同じ）
            self.gallery.set_last_folder(folder)
        self._update_backup_label()
        self._refresh_simple()
        if self.cfg.backup_targets:
            QTimer.singleShot(1000, self.run_backup_async)

    def _append_table(self, plan: list[PlanItem]) -> None:
        if not plan:
            return
        if not getattr(self, "_live_table", False):   # 受信中の振り分けの初回は表を空にしてから追記
            self._fill_table([])
            self._live_table = True
        self._plan = list(getattr(self, "_plan", [])) + plan
        if len(self._plan) > TABLE_MAX_ROWS:
            drop = len(self._plan) - TABLE_MAX_ROWS
            self._plan = self._plan[drop:]
            self.table.setUpdatesEnabled(False)
            for _ in range(drop):
                self.table.removeRow(0)
            self.table.setUpdatesEnabled(True)
        start = self.table.rowCount()
        self.table.setRowCount(start + len(plan))
        for i, p in enumerate(plan):
            self._set_row(start + i, p)
        self._plan_rows = {id(p): r for r, p in enumerate(self._plan)}
        self.table.scrollToBottom()

    def _auto_organize(self) -> None:
        if self._org_running:
            self.auto_timer.start(3000)  # 整理中なら後で再試行
            return
        files = [p for p in self._pending if p.exists()]
        self._pending.clear()
        if not files:
            return
        # 同じ名前ベースのサイドカー（XML/XMP）も一緒に処理
        extra = []
        for p in files:
            for sc in p.parent.glob(p.stem + "*"):
                if sc.suffix.lower() in (".xml", ".xmp") and sc not in files:
                    extra.append(sc)
        self.log(f"自動整理: {len(files)} 件")
        opts = self._options(move=True)
        self._start_worker(files + extra, opts, execute=True, auto=True, label="FTP受信", use_history=False)

    # ================================================================== Windows 設定
    def refresh_windows_status(self) -> None:
        if not winsetup.IS_WINDOWS:
            self.lb_fw.setText("Windows 以外では利用できません")
            self.lb_net.setText("—")
            self.lb_admin.setText("")
            self._refresh_simple()
            return
        self._fw_state = None
        self._net_checked = False
        self._refresh_simple()
        self.lb_fw.setText("確認中…")
        self.lb_net.setText("確認中…")
        self.lb_admin.setText("（管理者として実行中）" if winsetup.is_admin() else
                              "<small>※ 変更時は Windows の確認画面（UAC）が表示されます</small>")
        self._run_async(lambda: (winsetup.firewall_rules(), winsetup.blocking_rules_for_app()), self._show_fw)
        self._run_async(winsetup.network_profiles, self._show_net)

    def _show_fw(self, res) -> None:
        try:
            self._show_fw_inner(res)
        finally:
            self._refresh_simple()

    def _show_fw_inner(self, res) -> None:
        if isinstance(res, Exception):
            self._fw_state = "unknown"
            self.lb_fw.setText(f"確認できませんでした: {res}")
            return
        rules, blocks = res
        port_rule = next((r for r in rules if r.get("Name") == winsetup.RULE_PORTS), None)
        need = {str(self.sp_port.value()), f"{self.sp_pstart.value()}-{self.sp_pend.value()}"}
        if port_rule and port_rule.get("Enabled") == "True":
            ports = set(str(port_rule.get("LocalPort", "")).split(","))
            if need <= ports:
                txt = f"<b style='color:#1a7f37'>許可済み</b>（ポート {port_rule.get('LocalPort')} / {port_rule.get('Profile')}）"
            else:
                txt = (f"<b style='color:#b35900'>ポートが一致しません</b>（規則: {port_rule.get('LocalPort')}）"
                       " →［受信を許可］で更新してください")
        else:
            txt = "<b style='color:#c62828'>未設定</b> — カメラからの接続がブロックされる可能性があります"
        if port_rule and port_rule.get("Program") and \
                os.path.normcase(str(port_rule.get("Program"))) != os.path.normcase(winsetup.app_executable()):
            txt += "<br><b style='color:#b35900'>アプリの場所が変わりました</b> →［受信を許可］で更新してください"
        if blocks:
            txt += f"<br><b style='color:#c62828'>このアプリをブロックする規則があります</b>（{len(blocks)} 件）→［受信を許可］で削除されます"
        self.lb_fw.setText(txt)
        prog_ok = not (port_rule and port_rule.get("Program")) or \
            os.path.normcase(str(port_rule.get("Program"))) == os.path.normcase(winsetup.app_executable())
        if blocks:
            self._fw_state = "blocked"
        elif not (port_rule and port_rule.get("Enabled") == "True"):
            self._fw_state = "missing"
        elif not need <= set(str(port_rule.get("LocalPort", "")).split(",")) or not prog_ok:
            self._fw_state = "mismatch"
        else:
            self._fw_state = "ok"

    def _show_net(self, res) -> None:
        try:
            self._show_net_inner(res)
        finally:
            self._net_checked = True
            self._refresh_simple()

    def _show_net_inner(self, res) -> None:
        self.cmb_net.clear()
        if isinstance(res, Exception) or not res:
            self._profiles = []
            self.lb_net.setText("ネットワーク接続が見つかりません")
            return
        self._profiles = res
        parts = []
        for p in res:
            cat = p.get("Category", "")
            ja = winsetup.CATEGORY_JA.get(cat, cat)
            color = "#c62828" if cat == "Public" else "#1a7f37"
            parts.append(f"{html.escape(str(p.get('InterfaceAlias')))}（{html.escape(str(p.get('Name')))}）: "
                         f"<b style='color:{color}'>{ja}</b>")
            self.cmb_net.addItem(f"{p.get('InterfaceAlias')} - {ja}", p.get("InterfaceIndex"))
        msg = "<br>".join(parts)
        if any(p.get("Category") == "Public" for p in res) and not self.cb_fw_public.isChecked():
            msg += "<br><small>パブリックのネットワークではカメラからの接続が許可されません。自宅/職場のネットワークならプライベートに変更してください。</small>"
        self.lb_net.setText(msg)

    def enable_firewall(self) -> None:
        if not winsetup.IS_WINDOWS:
            return
        port, ps = self.sp_port.value(), (self.sp_pstart.value(), self.sp_pend.value())
        pub = self.cb_fw_public.isChecked()
        self.log(f"ファイアウォール規則を登録します（TCP {port}, {ps[0]}-{ps[1]}）")
        self._run_async(lambda: winsetup.enable_firewall(port, ps, pub), self._after_admin("ファイアウォール許可"))

    def disable_firewall(self) -> None:
        if winsetup.IS_WINDOWS:
            self._run_async(winsetup.disable_firewall, self._after_admin("ファイアウォール規則の削除"))

    def set_private(self) -> None:
        idx = self.cmb_net.currentData()
        if idx is None:
            return
        self._run_async(lambda: winsetup.set_network_private(idx), self._after_admin("ネットワークのプライベート化"))

    def _after_admin(self, what: str) -> Callable:
        def cb(res):
            if isinstance(res, Exception):
                ok, detail = False, str(res)
            else:
                ok, detail = res
            self.log(f"{what}: {'完了' if ok else '失敗'}")
            if not ok:
                QMessageBox.warning(self, APP_NAME, f"{what}に失敗しました。\n{detail[-800:]}")
            self.refresh_windows_status()
        return cb

    def _apply_sleep(self, *_args) -> None:
        # 待機中はスリープを妨げない（常駐時の電力消費を抑える）。転送中・整理中だけ抑止
        busy = (self.ftp.active_sessions > 0 or self._org_running or bool(self._pending)
                or self._live.busy or bool(self._grouper.pending))
        winsetup.set_prevent_sleep(self.cb_sleep.isChecked() and busy)

    def _apply_autorun(self, on: bool) -> None:
        if winsetup.set_autostart(on):
            self.log(f"自動起動: {'有効' if on else '無効'}")
        elif winsetup.IS_WINDOWS:
            QMessageBox.warning(self, APP_NAME, "自動起動の設定に失敗しました。")

    # ================================================================== カメラ側ガイド
    def _refresh_ips(self) -> None:
        self._run_async(winsetup.local_ipv4_addresses, self._set_ips)

    def _set_ips(self, res) -> None:
        if not isinstance(res, Exception):
            self._ips = res
        self._update_camera_guide()
        self._refresh_simple()
        self._restart_ftp_for_new_ip()

    def _guide_account(self) -> dict:
        i = self.cmb_guide_cam.currentIndex() if hasattr(self, "cmb_guide_cam") else 0
        if 0 <= i < len(self.accounts):
            return self.accounts[i]
        return self.accounts[0] if self.accounts else {}

    def _camera_values(self) -> list[tuple[str, str]]:
        ips = ", ".join(a.ip for a in self._ips) or "（IPアドレスを取得できません）"
        acct = self._guide_account()
        return [
            ("ホスト名 / IPアドレス", ips),
            ("ポート", str(self.sp_port.value())),
            ("ユーザー名", acct.get("user", "")),
            ("パスワード", acct.get("password", "") if self.b_show_pw.isChecked() else "（［パスワードを表示］で表示）"),
            ("パッシブモード", "入"),
            ("セキュアプロトコル", "入" if self.cb_ftps.isChecked() else "切"),
        ]

    def _update_camera_guide(self, *_args) -> None:
        e = html.escape
        ip_rows = "".join(
            f"<li><b style='font-size:13pt'>{e(a.ip)}</b> <span style='color:#888'>{e(a.interface)}</span></li>"
            for a in self._ips) or "<li>取得できません（ネットワーク接続を確認）</li>"
        vals = "".join(f"<tr><td style='padding-right:12px'>{e(k)}</td><td><b>{e(v)}</b></td></tr>"
                       for k, v in self._camera_values()[1:])
        self.guide.setHtml(f"""
<h3 style='margin:0'>PCのIPアドレス</h3>
<ul style='margin-top:4px'>{ip_rows}</ul>
<p style='color:#888;margin-top:0'>カメラと同じネットワーク（Wi-Fi/有線）のアドレスを使います。
固定したい場合はルーターでDHCP予約してください。</p>
<h3 style='margin-bottom:2px'>① ネットワークに接続</h3>
<p style='margin-top:0'>MENU → <b>ネットワーク</b> → Wi-Fi → アクセスポイント登録 で、PCと同じWi-Fiに接続します
（有線LANの場合は USB-LAN アダプター経由で接続）。</p>
{self._ftps_guide_html()}
<h3 style='margin-bottom:2px'>② FTPサーバーを登録</h3>
<p style='margin-top:0'>MENU → <b>ネットワーク</b> → <b>転送/リモート</b> → <b>FTP転送機能</b> → <b>サーバー設定</b> → サーバー1</p>
<table>
<tr><td style='padding-right:12px'>表示名</td><td><b>PC</b>（任意）</td></tr>
<tr><td style='padding-right:12px'>接続先設定 → ホスト名</td><td><b>上記IPアドレス</b></td></tr>
{vals}
<tr><td style='padding-right:12px'>ディレクトリ設定</td><td>指定ディレクトリ: 空欄 / 同名ファイル上書き: <b>上書きしない</b></td></tr>
</table>
<h3 style='margin-bottom:2px'>③ 転送を有効化</h3>
<p style='margin-top:0'><b>FTP転送機能</b> を <b>入</b>、接続先サーバーを <b>サーバー1</b> に。<br>
撮影と同時に送るなら <b>自動FTP転送</b> を <b>入</b>。撮影済みの画像は <b>FTP転送</b> → 対象を選んで転送実行。<br>
送るファイル形式（RAW / JPEG / HEIF / 動画）はカメラの転送対象設定で選びます。</p>
<p style='color:#888'>※ メニューの名称・階層はファームウェアのバージョンにより異なる場合があります。
詳しくは <a href='{HELPGUIDE_URL}'>Sony FTPヘルプガイド</a>（URL の /en/ を /ja/ にすると日本語版）を参照してください。<br>
※ 接続できない場合: ファイアウォール許可・ネットワークのプライベート化を確認し、「ログ」タブの接続記録を確認してください。</p>
""")

    # ================================================================== 画面モード
    def _refresh_simple(self, *_a) -> None:
        """やさしい画面の表示を今の状態に合わせる（見えている画面だけを更新）"""
        shell = getattr(self, "shell", None)
        if shell is not None:
            shell.refresh()

    def set_mode(self, mode: str, save: bool = True) -> None:
        """互換用: advanced = 詳しい設定（タブ）/ それ以外 = ホーム"""
        mode = "advanced" if mode == "advanced" else "simple"
        self.shell.go("advanced" if mode == "advanced" else "home")
        self.cfg.ui_mode = mode
        if save:
            self.save_config()

    def prepare_pc(self) -> None:
        """ファイアウォール許可とネットワークのプライベート化を 1 回の管理者確認で行う"""
        if not winsetup.IS_WINDOWS or self._prepare_running:
            return
        port, ps = self.sp_port.value(), (self.sp_pstart.value(), self.sp_pend.value())
        pub = [int(p["InterfaceIndex"]) for p in self._profiles
               if p.get("Category") == "Public" and p.get("InterfaceIndex") is not None]
        self._prepare_running = True
        self._refresh_simple()
        self.log(f"PC の設定: ファイアウォール許可（TCP {port}, {ps[0]}-{ps[1]}）"
                 + (f"・ネットワークをプライベートに（{len(pub)} 件）" if pub else ""))
        done = self._after_admin("PC の設定")

        def cb(res):
            self._prepare_running = False
            done(res)
            QTimer.singleShot(1500, self._check_network_policy)   # プライベートになったら自動で受信再開
        self._run_async(lambda: winsetup.prepare_pc(port, ps, self.cb_fw_public.isChecked(), pub), cb)

    def set_simple_resident(self, on: bool) -> None:
        """シンプルモードの「起動時から待ち受け」: 自動起動＋FTP 自動開始（USB などの設定は変えない）"""
        self.cb_autorun.setChecked(on)
        self.cb_ftp_autostart.setChecked(on)
        if on:
            self.cb_stop_public.setChecked(True)
            self.cb_notify.setChecked(True)
            if not self.ftp.running:
                self._ftp_desired = True
                self._check_network_policy() if self._net_policy_active() else self.start_ftp()
        self.save_config()
        self._update_ftp_ui()
        self.log("起動時からの待ち受け: " + ("有効" if on else "無効"))

    def _ftps_guide_html(self) -> str:
        if not self.cb_ftps.isChecked():
            return ""
        return ("<h3 style='margin-bottom:2px'>①' ルート証明書を登録（FTPS・初回のみ）</h3>"
                "<p style='margin-top:0'>左の［カードに cacert.pem を書き込む］→ カードを<b>スロット1</b>へ → "
                "MENU → <b>ネットワーク</b> → <b>ネットワークオプション</b> → <b>ルート証明書のインポート</b> → "
                "<b>FTP機能</b> → OK</p>")

    def _copy_camera_values(self) -> None:
        text = "\n".join(f"{k}: {v}" for k, v in self._camera_values())
        QGuiApplication.clipboard().setText(text)
        self.log("カメラ設定値をクリップボードにコピーしました")

    # ================================================================== 整理
    def _options(self, move: Optional[bool] = None, label: str = "") -> OrganizeOptions:
        c = self._collect_cfg()
        return OrganizeOptions(dest_root=Path(c.dest_root), folder_pattern=c.folder_pattern,
                               rename_pattern=c.rename_pattern, separate_by_type=c.separate_by_type,
                               move=c.move_files if move is None else move, verify_copy=c.verify_copy,
                               time_shift_minutes=c.time_shift_minutes, normalize_timezone=c.normalize_timezone,
                               event_gap_hours=c.event_gap_hours, label=label,
                               pick_min_rating=c.pick_min_rating, pick_protected=c.pick_protected,
                               pick_folder=c.pick_folder, include_proxies=c.include_proxies,
                               camera_of=camera_resolver(c.receive_dir, self.accounts))

    def _update_example(self, *_args) -> None:
        if not hasattr(self, "sp_shift"):
            return
        o = self._options(label=self.ed_label.text().strip() if hasattr(self, "ed_label") else "")
        cam = next((a.get("name", "") for a in self.accounts if a.get("folder")), "")
        info = adjusted_info(MediaInfo(datetime(2025, 12, 24, 18, 30, 15), "exif", "ILCE-7M5", rating=3), o)
        src = Path("DSC01234.ARW")
        extra = {"camera": cam, "event": f"{info.taken:%Y-%m-%d}", "label": o.label}
        folder = Path(o.dest_root) / _rel_folder(o.folder_pattern, info, src, "RAW", extra)
        if o.pick_min_rating and info.rating >= o.pick_min_rating:
            folder /= o.pick_folder
        if o.separate_by_type:
            folder /= "RAW"
        name = src.name
        if o.rename_pattern:
            name = _expand(o.rename_pattern, info, src, "RAW", extra) + ".ARW"
        # 長いパスでも画面の幅に収まるよう、フォルダの区切りで折り返せるようにする（見た目だけ。ゼロ幅スペース）
        path = html.escape(str(folder / name)).replace("\\", "\\\u200b").replace("/", "/\u200b")
        self.lb_example.setText(f"<small>DSC01234.ARW（2025/12/24 18:30撮影・★3）→ {path}</small>")

    def _add_source(self, path: str) -> None:
        if path and not self.lst_src.findItems(path, Qt.MatchExactly):
            self.lst_src.addItem(path)

    def _browse_source(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "取り込み元フォルダを選択")
        if d:
            self._add_source(str(Path(d)))

    def _detect_cards(self) -> None:
        vols = find_camera_volumes()
        if not vols:
            QMessageBox.information(self, APP_NAME,
                                    "カメラ/メモリーカードが見つかりません。\n"
                                    "カメラの USB接続モードが「マスストレージ」になっているか確認してください。")
            return
        for v in vols:
            for s in v.sources:
                self._add_source(str(s))
            self.log(f"検出: {v.root} {v.label}")

    def start_organize(self, execute: bool) -> None:
        if self._org_running:
            return
        srcs = [self.lst_src.item(i).text() for i in range(self.lst_src.count())]
        sel = [i.text() for i in self.lst_src.selectedItems()]
        if sel:
            srcs = sel
        if not srcs:
            QMessageBox.information(self, APP_NAME, "取り込み元を追加してください。")
            return
        opts = self._options()
        if not str(opts.dest_root):
            QMessageBox.warning(self, APP_NAME, "整理先を指定してください。")
            return
        dest = Path(opts.dest_root).resolve()
        for s in srcs:
            sp = Path(s).resolve()
            if sp == dest or dest in sp.parents:
                QMessageBox.warning(self, APP_NAME, f"取り込み元が整理先の中にあります:\n{s}")
                return
        self.save_config()
        opts.label = self.ed_label.text().strip()
        self._start_worker([Path(s) for s in srcs], opts, execute, auto=False,
                           use_history=self.cb_skip_imported.isChecked())

    def _clear_history(self) -> None:
        n = self.history.count()
        if QMessageBox.question(self, APP_NAME, f"取り込み履歴（{n} 件）を削除しますか？\n"
                                "次回は全ファイルを内容比較で判定します（整理先の既存ファイルはスキップされます）。") \
                == QMessageBox.Yes:
            self.history.clear()
            self.log("取り込み履歴をクリアしました")

    def _post_settings(self) -> dict:
        c = self._collect_cfg()
        return {"share": c.share_enabled and bool(c.share_root), "share_root": c.share_root,
                "share_edge": c.share_long_edge, "share_q": c.share_quality, "share_picked": c.share_only_picked,
                "hotfolder": c.hotfolder, "targets": list(c.backup_targets), "backup_verify": c.backup_verify,
                "card_check": c.card_check_after_import}

    def _start_worker(self, sources: list[Path], opts: OrganizeOptions, execute: bool, auto: bool,
                      label: str = "", use_history: bool = False) -> None:
        self._org_running = True
        self._org_auto = auto
        self._org_label = label
        self._cancel.clear()
        self._set_org_ui(True)
        self.lb_org.setText("解析中…")
        self.progress.setRange(0, 0)
        self._apply_sleep()
        history = self.history if use_history else None
        min_free = self.cfg.min_free_gb * 1024 ** 3
        post = self._post_settings()
        is_card = label.startswith("USB")

        def work():
            winsetup.set_background_mode(True)   # CPU/I/O 優先度を下げて PC 操作を妨げない
            known = 0
            if execute:
                self._exec_lock.acquire()        # 受信しながらの振り分けと同時に書き込まない
            try:
                files = collect_files(sources, include_proxies=opts.include_proxies)
                if history is not None:
                    files, known = history.split_new(files)
                plan = build_plan(files, opts)
                stats = None
                if execute and plan:
                    need = sum(p.src.stat().st_size for p in plan if p.action != "skip" and p.src.exists())
                    target = Path(opts.dest_root)
                    while not target.exists() and target.parent != target:
                        target = target.parent
                    free = shutil.disk_usage(target).free
                    if free - need < min_free:
                        raise OSError(f"整理先の空き容量が不足しています（必要 {need / 1024 ** 3:.1f} GB、"
                                      f"空き {free / 1024 ** 3:.1f} GB、下限 {min_free / 1024 ** 3:.0f} GB）")
                    keys = {id(p): file_key(p.src) for p in plan} if history is not None else {}
                    self.bridge.org_progress.emit(0, len(plan), plan)
                    stats = execute_plan(plan, opts.verify_copy,
                                         progress=lambda i, n, it: self.bridge.org_progress.emit(i, n, it),
                                         cancel=self._cancel)
                    if history is not None:
                        history.add((keys.get(id(p)), str(p.dst)) for p in plan if p.done and not p.error)
                    if opts.move:
                        for s in sources:
                            if s.is_dir():
                                remove_empty_dirs(s)
                    self._after_organize(plan, opts, stats, post)
                elif execute:
                    stats = {"copied": 0, "moved": 0, "skipped": 0, "errors": 0, "bytes": 0}
                if stats is not None:
                    stats["known"] = known
                    # ③ カードの安全チェック（USB 取り込み後・エラーなし・中止なし）
                    if is_card and post["card_check"] and history is not None and not stats.get("errors") \
                            and not self._cancel.is_set():
                        from .card_check import check_card
                        self.bridge.stage.emit("カードを照合中…")
                        res = check_card(sources, history, opts.dest_root, post["targets"],
                                         include_proxies=opts.include_proxies, cancel=self._cancel)
                        stats["card"] = (res.safe, res.summary())
                self.bridge.org_done.emit((plan, stats, None, known))
            except Exception as e:  # noqa: BLE001
                self.bridge.org_done.emit(([], None, e, known))
            finally:
                if execute:
                    self._exec_lock.release()
                winsetup.set_background_mode(False)

        threading.Thread(target=work, daemon=True, name="organizer").start()

    def _after_organize(self, plan: list[PlanItem], opts: OrganizeOptions, stats: dict, post: dict,
                        run_backup: bool = True) -> None:
        """整理後の処理（ワーカースレッド）: 統計 DB・共有用縮小・監視フォルダ・バックアップ"""
        done = [p for p in plan if p.done and not p.error]
        media = [p for p in done if p.category != "SIDECAR"]
        rows = []
        for p in media:
            try:
                size = p.dst.stat().st_size
            except OSError:
                continue
            rows.append((p.dst, p.taken, p.category, p.info.model if p.info else "", size,
                         p.info.rating if p.info else 0))
        try:
            self.library.add_media(rows)
        except Exception as e:  # noqa: BLE001 - 統計の失敗で整理結果を失わない
            self.bridge.log.emit(f"統計の記録に失敗: {e}")
        new = [p for p in media if p.action != "skip"]
        folders = {p.dst.parent.parent if p.dst.parent.name in opts.type_folder_names.values() else p.dst.parent
                   for p in new}
        if folders:
            try:
                stats["folder"] = os.path.commonpath([str(f) for f in folders])
                if not Path(stats["folder"]).is_relative_to(opts.dest_root):
                    stats["folder"] = str(opts.dest_root)
            except ValueError:
                stats["folder"] = str(opts.dest_root)
        # ⑧ 共有用の縮小コピー
        if post["share"] and done:
            from .imaging import make_share_copy, share_targets
            pairs = share_targets(done, Path(opts.dest_root), Path(post["share_root"]),
                                  set(opts.type_folder_names.values()), post["share_picked"])
            made = 0
            for i, (src, dst) in enumerate(pairs, 1):
                if self._cancel.is_set():
                    break
                self.bridge.stage.emit(f"共有用コピーを作成中… {i}/{len(pairs)}")
                if dst.exists():
                    continue
                try:
                    made += make_share_copy(src, dst, post["share_edge"], post["share_q"])
                except Exception as e:  # noqa: BLE001
                    self.bridge.log.emit(f"共有用コピー失敗: {src.name}: {e}")
            stats["shared"] = made
        # ⑪ 監視フォルダ（編集ソフトの自動読み込み用）
        if post["hotfolder"] and new:
            hot = Path(post["hotfolder"])
            n = 0
            try:
                hot.mkdir(parents=True, exist_ok=True)
                for p in new:
                    if self._cancel.is_set():
                        break
                    dst = hot / p.dst.name
                    if dst.exists():
                        if dst.stat().st_size == p.dst.stat().st_size:
                            continue
                        dst = hot / f"{p.dst.stem}_{int(time.time())}{p.dst.suffix}"
                    _copy_verified(p.dst, dst, False)
                    n += 1
            except OSError as e:
                self.bridge.log.emit(f"監視フォルダへのコピーに失敗: {e}")
            stats["hot"] = n
        # ② バックアップ
        if post["targets"] and done:
            from .backup import enqueue
            enqueue(self.library, Path(opts.dest_root), [p.dst for p in done], post["targets"])
            if run_backup:   # 受信しながらの振り分けでは、受信と書き込みが競合しないよう受信後にまとめて行う
                stats["backup"] = self._do_backup(Path(opts.dest_root), post["targets"], post["backup_verify"])

    def _do_backup(self, dest_root: Path, targets: list[str], verify: bool) -> list:
        from .backup import run_backup
        with self._backup_lock:
            return run_backup(self.library, dest_root, targets, verify, cancel=self._cancel,
                              progress=lambda t, i, n: self.bridge.stage.emit(f"バックアップ中（{t}）… {i}/{n}"))

    def _set_org_ui(self, running: bool) -> None:
        self.btn_preview.setEnabled(not running)
        self.btn_run.setEnabled(not running)
        self.btn_cancel.setEnabled(running)

    def _on_org_progress(self, i: int, n: int, obj) -> None:
        if isinstance(obj, list):  # 実行開始: 計画を表示
            self._fill_table(obj)
            self.progress.setRange(0, max(n, 1))
            self.progress.setValue(0)
            return
        self.progress.setValue(i)
        self.lb_org.setText(f"{i} / {n}")
        row = self._plan_rows.get(id(obj), -1)
        if row >= 0:
            self._set_status_cell(row, obj)

    def _on_org_done(self, res) -> None:
        plan, stats, err, known = res
        self._org_running = False
        self._set_org_ui(False)
        self.progress.setRange(0, 1)
        self.progress.setValue(1)
        self._apply_sleep()
        label = f"[{self._org_label}] " if self._org_label else ""
        try:
            if err:
                self.log(f"{label}整理エラー: {err}")
                if self._org_auto:
                    self._notify(f"{label}整理を中止しました: {err}")
                else:
                    QMessageBox.critical(self, APP_NAME, f"整理中にエラーが発生しました:\n{err}")
                return
            self._fill_table(plan)
            known_txt = f" / 取り込み済み {known}" if known else ""
            if stats is None:
                n_skip = sum(1 for p in plan if p.action == "skip")
                self.lb_org.setText(f"プレビュー: {len(plan)} 件（既存のためスキップ {n_skip} 件{known_txt}）")
                return
            msg = (f"{label}{'自動' if self._org_auto else ''}整理完了: コピー {stats['copied']} / 移動 {stats['moved']} / "
                   f"スキップ {stats['skipped']}{known_txt} / エラー {stats['errors']}  ({stats['bytes'] / 1e6:.1f} MB)")
            if stats.get("removed_dup"):
                msg += f" / 整理先と同じため元を削除 {stats['removed_dup']}"
            if stats.get("kept_protected"):
                msg += f" / プロテクトのため元を残した {stats['kept_protected']}"
            extra = []
            if "shared" in stats:
                extra.append(f"共有用コピー {stats['shared']} 件")
            if "hot" in stats:
                extra.append(f"監視フォルダへ {stats['hot']} 件")
            for r in stats.get("backup", []):
                if not r.available:
                    extra.append(f"バックアップ先 {r.target} は未接続（{r.remaining} 件待ち）")
                elif r.errors:
                    extra.append(f"バックアップ {r.target}: エラー {len(r.errors)} 件")
                    for e in r.errors[:20]:
                        self.log(f"  バックアップエラー: {e}")
                else:
                    extra.append(f"バックアップ {r.copied} 件 → {r.target}")
            self.lb_org.setText(msg)
            self.log(msg)
            for x in extra:
                self.log(f"  {x}")
            for p in plan:
                if p.error:
                    self.log(f"  エラー: {p.src} → {p.error}")
            card = stats.get("card")
            if card:
                self.log(f"  カード照合: {card[1]}")
            if stats.get("folder"):
                self.gallery.set_last_folder(stats["folder"])
            if self._org_auto or self.isHidden():
                if card:
                    msg += "\n" + card[1]
                elif self._org_label.startswith("USB") and not stats["errors"]:
                    msg += "\nカードを取り外せます。"
                self._notify(msg)
            elif card and not card[0]:
                QMessageBox.warning(self, APP_NAME, card[1])
            if not self._org_label.startswith("FTP") and (stats["copied"] or stats["moved"]) and stats.get("folder"):
                self._run_post_actions(stats["folder"])
            self._update_backup_label()
            if self.stats.isVisible():
                self.refresh_stats()
        finally:
            self._refresh_simple()
            if self._pending:
                self.auto_timer.start(1000)
            QTimer.singleShot(0, self._process_usb_queue)

    def _fill_table(self, plan: list[PlanItem]) -> None:
        self._plan = plan
        self._plan_rows = {id(p): r for r, p in enumerate(plan)}
        self._live_table = False
        self.table.setRowCount(len(plan))
        for r, p in enumerate(plan):
            self._set_row(r, p)

    def _set_row(self, r: int, p: PlanItem) -> None:
        if True:
            self._set_status_cell(r, p)
            it_src = QTableWidgetItem(str(p.src))
            it_src.setToolTip(str(p.src))
            self.table.setItem(r, 1, it_src)
            self.table.setItem(r, 2, QTableWidgetItem(p.taken.strftime("%Y-%m-%d %H:%M:%S") if p.taken else ""))
            src_ja = {"exif": "Exif", "xml": "XML", "mvhd": "動画ヘッダー", "mtime": "更新日時(代替)"}
            it = QTableWidgetItem(src_ja.get(p.date_source, p.date_source))
            if p.date_source == "mtime":
                it.setForeground(QColor("#b35900"))
            self.table.setItem(r, 3, it)
            it_dst = QTableWidgetItem(str(p.dst))
            it_dst.setToolTip(str(p.dst) + (f"\n理由: {p.reason}" if p.reason else ""))
            self.table.setItem(r, 4, it_dst)

    def _set_status_cell(self, row: int, p: PlanItem) -> None:
        if p.error:
            txt, color = "エラー", "#c62828"
        elif p.done:
            txt, color = {"copy": "コピー済", "move": "移動済", "skip": "スキップ"}[p.action], "#1a7f37"
            if p.action == "skip" and p.drop_source and "削除" in p.reason:
                txt = "重複（元を削除）"
        else:
            txt, color = {"copy": "コピー予定", "move": "移動予定", "skip": "スキップ(重複)"}[p.action], "#555"
        it = QTableWidgetItem(txt)
        it.setForeground(QColor(color))
        if p.error:
            it.setToolTip(p.error)
        self.table.setItem(row, 0, it)


    # ================================================================== ⑩ カメラ別アカウント
    def _refresh_cameras_ui(self) -> None:
        en = [a for a in self.accounts if a.get("enabled", True)]
        off = len(self.accounts) - len(en)
        names = "、".join(html.escape(f"{a.get('name')}（{a.get('user')}）") for a in en[:4])
        more = " ほか" if len(en) > 4 else ""
        self.lb_cams.setText(f"{len(en)} 台: {names}{more}" + (f"<br><small>無効 {off} 台</small>" if off else ""))
        cur = self.cmb_guide_cam.currentIndex()
        self.cmb_guide_cam.blockSignals(True)
        self.cmb_guide_cam.clear()
        for a in self.accounts:
            self.cmb_guide_cam.addItem(f"{a.get('name')}（{a.get('user')}）" + ("" if a.get("enabled", True) else " 無効"))
        self.cmb_guide_cam.setCurrentIndex(min(max(cur, 0), len(self.accounts) - 1))
        self.cmb_guide_cam.blockSignals(False)
        self.cmb_guide_cam.setVisible(len(self.accounts) > 1)
        self._update_camera_guide()
        self._refresh_simple()

    def change_credentials(self) -> None:
        """ガイドで選んでいるカメラのユーザー名/パスワードを自分で決める（受信中でも変更できる）"""
        if not self.accounts:
            return
        i = self.cmb_guide_cam.currentIndex()
        if not 0 <= i < len(self.accounts):
            i = 0
        a = self.accounts[i]
        others = [x.get("user", "") for j, x in enumerate(self.accounts) if j != i]
        dlg = CredentialsDialog(self, a.get("user", ""), a.get("password", ""), others,
                                a.get("name", "") if len(self.accounts) > 1 else "")
        if not dlg.exec() or not dlg.changed():
            return
        if self.ftp.running and self.ftp.active_sessions and QMessageBox.question(
                self, APP_NAME, "カメラが接続中です。変更を反映すると、転送中のファイルは中断されます"
                                "（途中のファイルは削除され、カメラ側を設定し直したあとに送り直されます）。続けますか？"
        ) != QMessageBox.Yes:
            return
        user, pw = dlg.values()
        a["user"], a["password"] = user, pw
        self.cfg.ftp_connected_once = False      # カメラ側の入力し直しが必要なので手順を開いて見せる
        self.save_config()
        if self.ftp.running:                     # 新しい値で受け付けるよう再起動
            self.ftp.stop()
            self.start_ftp()
        # カメラ側を書き換えるまで、カメラは古い値で再試行を続ける。そのせいで遮断されないようにする
        self.ftp.relax_ban(CRED_GRACE_SEC)
        self._refresh_cameras_ui()
        self.log(f"ユーザー名/パスワードを変更しました（{a.get('name', '')}・ユーザー {user}）")
        QMessageBox.information(
            self, APP_NAME,
            "保存しました。カメラ側も同じ値に変更してください。\n\n"
            "α7 V: MENU → ネットワーク → 転送/リモート → FTP転送機能 → サーバー設定 → サーバー1 → "
            "ユーザー名 / パスワード\n\n"
            f"変更後 {CRED_GRACE_SEC // 60} 分間は、カメラが古い値で接続を試みても PC 側でブロックしません。")

    def _edit_cameras(self) -> None:
        if self.ftp.running:
            QMessageBox.information(self, APP_NAME, "FTPサーバーを停止してから変更してください。")
            return
        dlg = CameraAccountsDialog(self, self.accounts)
        if dlg.exec():
            self.accounts = dlg.accounts()
            self.save_config()
            self._refresh_cameras_ui()
            self._update_example()
            self.log(f"カメラのアカウントを更新しました（{len(self.accounts)} 台）")

    # ================================================================== ① 接続診断
    def _diag_context(self):
        from .diagnostics import DiagContext
        c = self._collect_cfg()
        ca = None
        if c.ftps_enabled and (self._certs_dir / "ca_cert.pem").exists():
            try:
                ca = (self._certs_dir / "ca_cert.pem").read_bytes()
            except OSError:
                ca = None
        return DiagContext(port=c.ftp_port, passive=(c.passive_start, c.passive_end), running=self.ftp.running,
                           tls=self.ftp.tls, accounts=[dict(a) for a in self.accounts], receive_dir=c.receive_dir,
                           dest_root=c.dest_root, min_free_gb=c.min_free_gb,
                           allowed_clients=list(c.allowed_clients), banned=self.ftp.banned_ips(), ca_pem=ca,
                           ftps_enabled=c.ftps_enabled, addresses=list(self._ips) or None,
                           link_stats=dict(self.ftp.stats) if self.ftp.running else {})

    def open_diagnostics(self) -> None:
        def private():
            for i, prof in enumerate(self._profiles):
                if prof.get("Category") == "Public":
                    self.cmb_net.setCurrentIndex(i)
                    break
            self.set_private()

        def unban():
            self.ftp.unban_all()
            self.log("ログイン失敗によるブロックを解除しました")

        def create_ca():
            self.certs.load_or_create_ca()
            self._update_ca_label()

        actions = {"start_ftp": lambda: (self.ftp.running or self.toggle_ftp()), "firewall": self.enable_firewall,
                   "private": private, "unban": unban, "create_ca": create_ca,
                   "open_trace": lambda: self._open_dir(str(config_dir()))}
        DiagnosticsDialog(self, self._diag_context, actions).exec()

    # ================================================================== ④ 時計ずれ
    def _calc_time_shift(self) -> None:
        now = datetime.now()
        text, ok = QInputDialog.getText(
            self, "時計ずれを計算",
            "カメラの画面に表示されている現在時刻を入力してください（例: 14:05）。\n"
            "撮影した写真に PC の時刻とのずれ分を補正します。", text=f"{now:%H:%M}")
        if not ok or not text.strip():
            return
        try:
            hh, mm = [int(x) for x in text.strip().replace("：", ":").split(":")[:2]]
            cam = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        except ValueError:
            QMessageBox.warning(self, APP_NAME, "時:分 の形式で入力してください。")
            return
        diff = round((now.replace(second=0, microsecond=0) - cam).total_seconds() / 60)
        if diff > 12 * 60:
            diff -= 24 * 60
        elif diff < -12 * 60:
            diff += 24 * 60
        self.sp_shift.setValue(diff)
        self.log(f"時計ずれ補正を {diff:+d} 分に設定しました")

    # ================================================================== ② バックアップ
    def _add_backup_target(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "バックアップ先（外付けドライブ・NAS）を選択")
        if not d:
            return
        from .backup import validate_targets
        d = str(Path(d))
        if validate_targets(Path(self.ed_dest.text()), [d]):
            QMessageBox.warning(self, APP_NAME, "整理先の中（または整理先を含むフォルダ）はバックアップ先にできません。")
            return
        if self.lst_backup.findItems(d, Qt.MatchExactly):
            return
        self.lst_backup.addItem(d)
        self.save_config()
        self._apply_usb_watch()
        if QMessageBox.question(self, APP_NAME, "整理先にある既存のファイルもこのバックアップ先へコピーしますか？\n"
                                "（いいえ: 今後整理したファイルだけ）") == QMessageBox.Yes:
            self._run_async(lambda: self._queue_existing(d), lambda n: (self.log(f"バックアップ待ちに追加: {n} 件"),
                                                                        self.run_backup_async(manual=True)))
        self._update_backup_label()

    def _queue_existing(self, target: str) -> int:
        from .backup import enqueue
        root = Path(self.cfg.dest_root)
        files = [p for p in root.rglob("*") if p.is_file() and not p.name.endswith(".sclpart")] if root.exists() else []
        return enqueue(self.library, root, files, [target])

    def _remove_backup_target(self) -> None:
        for it in self.lst_backup.selectedItems():
            t = it.text()
            self.lst_backup.takeItem(self.lst_backup.row(it))
            self.library.drop_target(t)
        self.save_config()
        self._apply_usb_watch()
        self._update_backup_label()

    def _update_backup_label(self) -> None:
        targets = [self.lst_backup.item(i).text() for i in range(self.lst_backup.count())]
        if not targets:
            self.lb_backup.setText("<small>未設定</small>")
            return
        try:
            counts = self.library.backup_counts()
        except Exception:  # noqa: BLE001
            counts = {}
        from .backup import target_available
        parts = []
        for t in targets:
            st = "接続中" if target_available(t) else "<span style='color:#b35900'>未接続</span>"
            n = counts.get(t, 0)
            parts.append(f"{html.escape(t)} — {st}・{'待ち ' + str(n) + ' 件' if n else '最新'}")
        self.lb_backup.setText("<small>" + "<br>".join(parts) + "</small>")

    def run_backup_async(self, manual: bool = False) -> None:
        targets = list(self.cfg.backup_targets)
        if not targets or self._backup_running:
            return
        if self._live.busy or self.ftp.receiving:   # 受信・振り分けが終わってから（_finish_live_if_idle が呼ぶ）
            return
        if self._org_running:      # 整理の最後にバックアップも行うので任せる
            if manual:
                QMessageBox.information(self, APP_NAME, "整理中です。整理の最後にバックアップも行います。")
            return
        try:
            if not self.library.backup_pending() and not manual:
                return
        except Exception:  # noqa: BLE001
            return
        self._backup_running = True
        dest, verify = Path(self.cfg.dest_root), self.cfg.backup_verify

        def work():
            winsetup.set_background_mode(True)
            winsetup.set_prevent_sleep(self.cfg.prevent_sleep)
            try:
                return self._do_backup(dest, targets, verify)
            finally:
                winsetup.set_prevent_sleep(False)
                winsetup.set_background_mode(False)
        self._run_async(work, lambda r: self._on_backup_done(r, manual))

    def _on_backup_done(self, res, manual: bool) -> None:
        self._backup_running = False
        self._update_backup_label()
        if isinstance(res, Exception):
            self.log(f"バックアップエラー: {res}")
            return
        copied = sum(r.copied for r in res)
        for r in res:
            for e in r.errors[:20]:
                self.log(f"  バックアップエラー: {e}")
        waiting = [r for r in res if not r.available and r.remaining]
        if copied or manual:
            msg = f"バックアップ: {copied} 件コピー" + (
                f"（未接続 {len(waiting)} か所は接続時に再開）" if waiting else "")
            self.log(msg)
            if not self._org_running:
                self.lb_org.setText(msg)
            if copied and self.isHidden():
                self._notify(msg)

    # ================================================================== ⑪ 外部アプリ連携
    def _choose_post_app(self) -> None:
        flt = "アプリ (*.exe)" if winsetup.IS_WINDOWS else "すべて (*)"
        f, _ = QFileDialog.getOpenFileName(self, "整理後に起動するアプリ", "", flt)
        if f:
            self.ed_post_app.setText(str(Path(f)))

    def _run_post_actions(self, folder: str) -> None:
        if not Path(folder).is_dir():
            return
        if self.cb_post_open.isChecked():
            winsetup.open_folder(folder)
        app = self.ed_post_app.text().strip()
        if app:
            exe = Path(app)
            if not exe.is_file() or (winsetup.IS_WINDOWS and exe.suffix.lower() != ".exe"):
                self.log(f"整理後に起動するアプリが見つかりません（.exe のみ）: {app}")
                return
            try:
                # シェルを介さず、引数は整理したフォルダだけ
                subprocess.Popen([str(exe), folder], shell=False, close_fds=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.log(f"起動: {exe.name} {folder}")
            except OSError as e:
                self.log(f"アプリを起動できません: {e}")

    # ================================================================== ③ カード安全チェック
    def manual_card_check(self) -> None:
        if self._card_checking:
            return
        vols = find_camera_volumes()
        if not vols:
            QMessageBox.information(self, APP_NAME, "カメラ/メモリーカードが見つかりません。")
            return
        vol = vols[0]
        if len(vols) > 1:
            names = [f"{v.root} {v.label}".strip() for v in vols]
            name, ok = QInputDialog.getItem(self, APP_NAME, "照合するカード", names, 0, False)
            if not ok:
                return
            vol = vols[names.index(name)]
        box = QMessageBox(self)
        box.setWindowTitle("カード安全チェック")
        box.setText(f"{vol.root} の全ファイルが整理先（とバックアップ先）にあるかを確認します。")
        b_full = box.addButton("内容まで完全に照合（時間がかかります）", QMessageBox.AcceptRole)
        b_quick = box.addButton("サイズで照合（速い）", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        if box.clickedButton() not in (b_full, b_quick):
            return
        full = box.clickedButton() is b_full
        c = self._collect_cfg()
        self._card_checking = True
        self._cancel.clear()
        self.btn_cancel.setEnabled(True)
        self.progress.setRange(0, 0)
        self.lb_org.setText("カードを照合中…")

        def work():
            from .card_check import check_card
            winsetup.set_background_mode(True)
            try:
                return check_card(vol.sources, self.history, Path(c.dest_root), c.backup_targets,
                                  include_proxies=c.include_proxies, full=full, cancel=self._cancel,
                                  progress=lambda i, n: self.bridge.card_progress.emit(i, n))
            finally:
                winsetup.set_background_mode(False)
        self._run_async(work, self._on_card_done)

    def _on_card_progress(self, i: int, n: int) -> None:
        self.progress.setRange(0, max(n, 1))
        self.progress.setValue(i)
        self.lb_org.setText(f"カードを照合中… {i} / {n}")

    def _on_card_done(self, res) -> None:
        self._card_checking = False
        self.btn_cancel.setEnabled(self._org_running)
        self.progress.setRange(0, 1)
        self.progress.setValue(1)
        if isinstance(res, Exception):
            QMessageBox.critical(self, APP_NAME, f"照合に失敗しました: {res}")
            return
        self.lb_org.setText(res.summary())
        self.log(f"カード照合: {res.summary()}")
        detail = [f"未取り込み: {p}" for p in res.missing[:30]] + [f"不一致: {p}" for p in res.mismatch[:30]] + \
                 [f"バックアップ未完了: {p}" for p in res.no_backup[:30]]
        for d in detail:
            self.log(f"  {d}")
        box = QMessageBox(QMessageBox.Information if res.safe else QMessageBox.Warning, "カード安全チェック",
                          res.summary(), parent=self)
        if detail:
            box.setDetailedText("\n".join(detail))
        box.exec()

    # ================================================================== ⑦⑬ 一覧・統計
    def refresh_stats(self) -> None:
        dest = self.ed_dest.text().strip()
        self._run_async(lambda: (self.library.stats(Path(dest) if dest else None), self.library.backup_counts()),
                        lambda r: None if isinstance(r, Exception) else self.stats.set_stats(*r))

    def rescan_library(self) -> None:
        root = Path(self.ed_dest.text().strip())
        if not root.is_dir():
            QMessageBox.information(self, APP_NAME, "整理先フォルダがありません。")
            return
        self.stats.lb_sub.setText("スキャン中…（バックグラウンドで実行しています）")

        def work():
            from .metadata import read_media_info
            from .organizer import MEDIA_EXTS, category_of
            winsetup.set_background_mode(True)
            try:
                removed = self.library.remove_missing(root)
                known = self.library.known_paths()
                rows = []
                for p in root.rglob("*"):
                    if p.suffix.lower() not in MEDIA_EXTS or str(p) in known or not p.is_file():
                        continue
                    try:
                        info = read_media_info(p)
                        rows.append((p, info.taken, category_of(p), info.model, p.stat().st_size, info.rating))
                    except Exception:  # noqa: BLE001
                        continue
                    if len(rows) >= 500:
                        self.library.add_media(rows)
                        rows = []
                self.library.add_media(rows)
                return removed
            finally:
                winsetup.set_background_mode(False)
        self._run_async(work, lambda r: (self.log(f"統計を再集計しました（削除済み {r} 件を除外）")
                                         if not isinstance(r, Exception) else self.log(f"再集計エラー: {r}"),
                                         self.refresh_stats()))

    # ================================================================== 終了処理
    def _show_normal(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, ev) -> None:  # noqa: N802
        resident = self._ftp_desired or (self.cmb_usb.currentData() or "off") != "off"
        if not self._quitting and self.tray and resident:
            self.save_config()
            self.hide()
            if not self._hidden_hint_shown:
                self._hidden_hint_shown = True
                self.tray.showMessage(APP_TITLE, "タスクトレイで常駐しています。終了はトレイアイコンの右クリックから。",
                                      QSystemTrayIcon.Information, 4000)
            ev.ignore()
            return
        self.quit_app()
        ev.accept()

    def quit_app(self) -> None:
        self.drive_timer.stop()
        if self._org_running:
            self._cancel.set()
        self._quitting = True
        self.save_config()
        self.ftp.stop()
        shot = self._grouper.flush()
        if shot:
            self._submit_live(shot)
        self._live.wait_idle(15)         # 振り分け中の撮影を途中で止めない
        winsetup.set_prevent_sleep(False)
        if self.tray:
            self.tray.hide()
        QApplication.quit()


def _instance_name() -> str:
    """同じユーザーの 2 つ目の起動だけが話しかけられる名前（ユーザーごとの設定フォルダから作る）"""
    import hashlib
    return f"{APP_NAME}-{hashlib.sha256(str(config_dir()).encode('utf-8')).hexdigest()[:16]}"


def ask_running_instance_to_show() -> bool:
    from PySide6.QtNetwork import QLocalSocket
    sock = QLocalSocket()
    sock.connectToServer(_instance_name())
    if not sock.waitForConnected(1000):
        return False
    sock.write(b"show\n")
    ok = sock.waitForBytesWritten(1000)
    sock.disconnectFromServer()
    return ok


def listen_for_show_requests(show: Callable[[], None]):
    """2 つ目の起動からの「画面を出して」だけを受け付ける（それ以外の内容は読まずに捨てる）"""
    from PySide6.QtNetwork import QLocalServer
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)   # 同じユーザーだけ
    QLocalServer.removeServer(_instance_name())               # 前回の異常終了で残った名前を片付ける
    if not server.listen(_instance_name()):
        return None

    def on_conn():
        while server.hasPendingConnections():
            c = server.nextPendingConnection()

            def read(c=c):
                if bytes(c.read(16)).startswith(b"show"):
                    show()
                c.disconnectFromServer()
            c.readyRead.connect(read)
            c.disconnected.connect(c.deleteLater)
    server.newConnection.connect(on_conn)
    return server


def main() -> None:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SonyCamLink.App")
        except Exception:  # noqa: BLE001
            pass
    winsetup.suppress_drive_error_dialogs()
    # FTP 受信スレッドが整理・サムネイル作成などの処理に待たされないよう、スレッド切り替えを細かくする
    # （既定 5ms のままだと、計算処理が重なったとき受信速度が大きく落ちる）
    sys.setswitchinterval(0.001)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)

    lock = QLockFile(str(config_dir() / "app.lock"))
    if not lock.tryLock(100):
        # 既に起動している（トレイに隠れている）: アイコンをもう一度押したら、その画面を前に出す
        if not ask_running_instance_to_show():
            QMessageBox.information(None, APP_NAME, "SonyCamLink は既に起動しています。\n"
                                    "画面右下（タスクバーの通知領域）のアイコンをクリックしてください。")
        sys.exit(0)

    cfg = AppConfig.load()
    win = MainWindow(cfg, start_hidden="--minimized" in sys.argv)
    win._update_ftp_ui()
    win._instance_server = listen_for_show_requests(win._show_normal)   # 終了まで保持
    code = app.exec()
    lock.unlock()
    sys.exit(code)
