"""設定の保存/読み込み (%APPDATA%\\SonyCamLink\\config.json)"""
from __future__ import annotations

import json
import os
import secrets
import string
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import APP_NAME
from .secure_store import protect, unprotect


def config_dir() -> Path:
    base = os.environ.get("APPDATA") or os.path.join(Path.home(), ".config")
    d = Path(base) / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def _pictures() -> Path:
    p = Path.home() / "Pictures"
    return p if p.exists() else Path.home()


def generate_password(n: int = 10) -> str:
    # カメラで入力しやすいよう紛らわしい文字 (0/O, 1/l/I) を除外
    alphabet = "".join(c for c in string.ascii_letters + string.digits if c not in "0O1lI")
    return "".join(secrets.choice(alphabet) for _ in range(n))


@dataclass
class AppConfig:
    # --- 画面
    ui_mode: str = "simple"              # "simple"（FTP 接続だけ）| "advanced"（すべての機能）
    ftp_connected_once: bool = False     # カメラから一度でも接続できたか
    setup_done: bool = False             # カメラと一度でもつながったか（パスワード変更でも戻さない。未完了なら常に画面を出す）
    resident_offered: bool = False       # 初めてつながった後の「自動で受け取るようにしますか？」に答えたか
    # --- FTP 受信
    receive_dir: str = field(default_factory=lambda: str(_pictures() / "SonyCamLink" / "Inbox"))
    ftp_port: int = 21
    # Windows の自動割り当て範囲（49152〜65535）の外に置く。中だと他のソフトや Hyper-V などの予約と重なり転送が失敗する
    passive_start: int = 40000
    passive_end: int = 40049
    ftp_user: str = "camera"
    ftp_password: str = field(default_factory=generate_password)
    ftp_autostart: bool = False
    auto_organize: bool = True
    auto_organize_delay_sec: int = 10
    organize_live: bool = False      # 受信しながら撮影ごとにすぐ振り分ける（既定オフ: 受信が途切れてからまとめて）
    organize_live_chosen: bool = False   # 利用者が自分で切り替えたか（前の版が自動で保存した「オン」と区別する）
    # --- 常駐・自動動作
    prevent_sleep: bool = True           # 転送中・整理中のみスリープ抑止
    stop_on_public: bool = True          # パブリックネットワークでは FTP を自動停止
    usb_auto_action: str = "auto"        # "auto" | "ask" | "off"
    usb_sony_only: bool = True
    notify: bool = True
    # --- セキュリティ
    ftps_enabled: bool = False           # カメラにルート証明書を登録してから有効化する
    allowed_clients: list = field(default_factory=list)   # 空 = LAN 内すべて
    min_free_gb: int = 2
    # --- 整理
    dest_root: str = field(default_factory=lambda: str(_pictures() / "SonyCamLink" / "Library"))
    folder_pattern: str = "{YYYY}/{YYYY}-{MM}-{DD}"
    rename_pattern: str = ""
    separate_by_type: bool = True
    move_files: bool = True
    verify_copy: bool = True
    skip_imported: bool = True
    extra_sources: list = field(default_factory=list)
    # --- カメラごとの FTP アカウント
    #   [{"name","user","password","folder","allowed_ip","enabled"}]（空なら ftp_user/ftp_password を使う）
    cameras: list = field(default_factory=list)
    # --- 時計・イベント・ピック
    time_shift_minutes: int = 0
    normalize_timezone: bool = False
    event_gap_hours: float = 4.0
    pick_min_rating: int = 0
    pick_protected: bool = False
    pick_folder: str = "PICK"
    include_proxies: bool = False
    # --- バックアップ（二重保存）
    backup_targets: list = field(default_factory=list)
    backup_verify: bool = True
    # --- カード安全チェック
    card_check_after_import: bool = True
    # --- 共有用縮小コピー
    share_enabled: bool = False
    share_root: str = field(default_factory=lambda: str(_pictures() / "SonyCamLink" / "Share"))
    share_long_edge: int = 2048
    share_quality: int = 85
    share_only_picked: bool = False
    # --- 外部アプリ連携（任意コマンドは実行しない）
    post_open_folder: bool = False
    post_launch_app: str = ""            # .exe のみ。引数は整理先フォルダだけ
    hotfolder: str = ""                  # 新規ファイルをコピーする監視フォルダ（Lightroom 等の自動読み込み用）
    # --- 一覧
    thumb_size: int = 160

    @classmethod
    def load(cls) -> "AppConfig":
        path = config_dir() / "config.json"
        cfg = cls()
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                names = {f.name for f in fields(cls)}
                for k, v in data.items():
                    if k in names:
                        setattr(cfg, k, v)
                cams = []
                for c in data.get("cameras") or []:
                    if not isinstance(c, dict):
                        continue
                    c = dict(c)
                    if c.get("password_enc"):
                        c["password"] = unprotect(c.pop("password_enc")) or generate_password()
                    cams.append(c)
                cfg.cameras = cams
                if not cfg.organize_live_chosen:   # 自分で選んでいなければ既定（受信後にまとめて振り分け）
                    cfg.organize_live = False
                # 旧既定のパッシブ用ポート（50000〜50010）は新しい既定へ移す（カメラ側の変更は不要。
                # ファイアウォールの許可は画面の「PC の準備」でやり直す）
                if (data.get("passive_start"), data.get("passive_end")) == (50000, 50010):
                    cfg.passive_start, cfg.passive_end = 40000, 40049
                    cfg.migrated_passive = True
                enc = data.get("ftp_password_enc")
                if enc:
                    dec = unprotect(enc)
                    if dec:
                        cfg.ftp_password = dec
                    else:  # 別ユーザー/別PCでは復号できないため再生成
                        cfg.ftp_password = generate_password()
            except (OSError, ValueError):
                pass
        else:
            cfg.save()  # 初回生成したパスワードを固定する
        return cfg

    migrated_passive = False   # クラス属性（保存しない）: 読み込み時にパッシブ用ポートを移行した

    def camera_accounts(self) -> list[dict]:
        """カメラごとのアカウント（未設定なら従来の 1 アカウント）"""
        if self.cameras:
            return [dict(c) for c in self.cameras]
        return [{"name": "カメラ", "user": self.ftp_user, "password": self.ftp_password,
                 "folder": "", "allowed_ip": "", "enabled": True}]

    def save(self) -> None:
        path = config_dir() / "config.json"
        tmp = path.with_suffix(".tmp")
        data = asdict(self)
        enc = protect(self.ftp_password)
        if enc:  # Windows: DPAPI で暗号化し、平文は保存しない
            data["ftp_password"] = ""
            data["ftp_password_enc"] = enc
        cams = []
        for c in self.cameras:
            c = dict(c)
            enc = protect(c.get("password", ""))
            if enc:
                c["password"] = ""
                c["password_enc"] = enc
            cams.append(c)
        data["cameras"] = cams
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
