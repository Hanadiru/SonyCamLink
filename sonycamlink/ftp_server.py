"""カメラからの FTP 転送を受け取る内蔵 FTP サーバー (pyftpdlib)

セキュリティ方針
  * 書き込み専用: 一覧/アップロード/フォルダ作成のみ。ダウンロード・削除・リネーム不可
  * 受信フォルダの外には出られない（pyftpdlib の仮想ルート）
  * 写真/動画/サイドカー以外の拡張子は受け付けない
  * 接続元はプライベート/リンクローカル IP のみ。許可リスト指定時はそれ以外拒否
  * ログイン失敗が続いた IP は一定時間遮断
  * 空き容量が下限を下回ったら受信を拒否
"""
from __future__ import annotations

import ipaddress
import logging
import os
import shutil
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import sys

from pyftpdlib.authorizers import AuthenticationFailed, DummyAuthorizer

# pyftpdlib.handlers は pyOpenSSL があると FTPS 用に OpenSSL/cryptography（約10MB）を即座に読み込む。
# FTPS を使わない常駐時のメモリを抑えるため、ここでは読み込みを見送り、FTPS 開始時に読み込む。
_stubbed = "OpenSSL" not in sys.modules
if _stubbed:
    sys.modules["OpenSSL"] = None  # type: ignore[assignment]  # import を ImportError にする
try:
    from pyftpdlib.handlers.ftp.control import FTPHandler
finally:
    if _stubbed:
        del sys.modules["OpenSSL"]
from pyftpdlib.servers import FTPServer  # noqa: E402

from .organizer import MEDIA_EXTS, SIDECAR_EXTS

LogCB = Callable[[str], None]
FileCB = Callable[[Path], None]
SessionCB = Callable[[str, str, str], None]   # (event: "login"|"logout", ip, カメラ名)

ALLOWED_UPLOAD_EXTS = MEDIA_EXTS | SIDECAR_EXTS
DATA_BUFFER = 1024 * 1024     # 受信 1 回あたりの読み取り量（小さいと他の処理に待たされやすい）
DATA_STALL_SEC = 60           # 転送が止まったまま、この秒数で切断（既定 300 秒だと切れた接続が長く残る）
LOGIN_IDLE_SEC = 60           # ログイン前の無操作で切断
SESSION_IDLE_SEC = 15 * 60    # ログイン後の無操作で切断（撮影の合間も接続を保つカメラがあるため長め。
                              # 応答のない相手は TCP キープアライブで別に検出する）
STALE_SEC = 20                # 再ログイン時、この秒数以上やり取りのない古い接続だけを閉じる
TRACE_MAX_BYTES = 1024 * 1024
MAX_SOCKETS = 64              # 待ち受け・制御・データ接続を合わせた上限（DoS 対策。LAN 内のみ受け付け）
MAX_CONS_PER_IP = 10


def _set_keepalive(sock) -> None:
    """電波が途切れて応答がなくなった接続を早めに検出する（約 30 秒）"""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, "SIO_KEEPALIVE_VALS"):          # Windows
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 15_000, 5_000))
        elif hasattr(socket, "TCP_KEEPIDLE"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 15)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 5)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
    except (OSError, ValueError, AttributeError):
        pass
# e=cd l=list m=mkdir w=store a=append T=set mtime（r/d/f/M は与えない）
WRITE_ONLY_PERM = "elmwaT"


@dataclass
class SecurityPolicy:
    allowed_clients: list[str] = field(default_factory=list)   # IP または CIDR。空なら LAN 内すべて
    private_only: bool = True
    max_failures: int = 5          # この回数失敗したら
    failure_window_sec: int = 600  # この期間内に
    ban_sec: int = 1800            # この時間遮断
    min_free_bytes: int = 2 * 1024 ** 3
    auth_failed_delay: float = 3.0  # 失敗時の応答遅延（総当たり対策）

    def networks(self) -> list:
        nets = []
        for s in self.allowed_clients:
            s = s.strip()
            if s:
                try:
                    nets.append(ipaddress.ip_network(s, strict=False))
                except ValueError:
                    pass
        return nets


@dataclass
class FtpAccount:
    """カメラごとの FTP アカウント（紛失時はそのカメラだけ無効化できる）"""
    name: str                  # 表示名・{camera} の値
    user: str
    password: str
    folder: str = ""           # 受信フォルダ内のサブフォルダ（空ならルート）
    allowed_ip: str = ""       # このアカウントで接続できる IP / CIDR（空なら制限なし）
    enabled: bool = True

    def ip_allowed(self, ip: str) -> bool:
        if not self.allowed_ip.strip():
            return True
        try:
            return ipaddress.ip_address(ip) in ipaddress.ip_network(self.allowed_ip.strip(), strict=False)
        except ValueError:
            return False


USER_MAX, PW_MIN, PW_MAX = 32, 8, 64
_USER_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-@")


def validate_credentials(user: str, password: str, other_users=()) -> list[str]:
    """カメラのキーボードで入力できる半角文字だけを許可する。問題がなければ空のリスト"""
    errs = []
    if not user:
        errs.append("ユーザー名を入力してください。")
    elif len(user) > USER_MAX:
        errs.append(f"ユーザー名は {USER_MAX} 文字以内にしてください。")
    elif not set(user) <= _USER_CHARS:
        errs.append("ユーザー名に使えるのは半角英数字と . _ - @ です（スペース・全角は使えません）。")
    elif user in set(other_users):
        errs.append("ほかのカメラと同じユーザー名は使えません。")
    if len(password) < PW_MIN:
        errs.append(f"パスワードは {PW_MIN} 文字以上にしてください。")
    elif len(password) > PW_MAX:
        errs.append(f"パスワードは {PW_MAX} 文字以内にしてください。")
    elif not all(0x21 <= ord(ch) <= 0x7E for ch in password):
        errs.append("パスワードに使えるのは半角英数字と記号です（スペース・全角は使えません）。")
    elif user and password.lower() == user.lower():
        errs.append("パスワードをユーザー名と同じにはできません。")
    return errs


def safe_folder_name(name: str) -> str:
    """受信サブフォルダ名を 1 階層の安全な名前に（.. や区切り文字・予約文字を除去）"""
    import re
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (name or "").strip()).strip(" .")
    return "" if name in ("", ".", "..") else name[:64]


_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                 *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}


def unsafe_upload_name(name: str) -> str:
    """カメラから届いたファイル名・フォルダ名が Windows で安全か。問題があれば理由、なければ ""。
    : は NTFS の代替データストリーム、CON などはデバイス名になるため受け付けない"""
    if not name or len(name) > 200:
        return "名前が空か長すぎます"
    if any(ord(c) < 0x20 for c in name) or any(c in name for c in '<>:"|?*\\'):
        return "使えない文字を含む名前"
    if name.startswith(".") or name != name.rstrip(" ."):
        return "先頭が . か、末尾が空白・. の名前"
    if name.split(".")[0].strip().upper() in _WIN_RESERVED:
        return "Windows の予約名"
    return ""


def camera_resolver(root, accounts) -> Callable[[Path], str]:
    """受信フォルダ内のパス → カメラ名（アカウントの受信サブフォルダで判定。該当なしは ""＝機種名を使う）"""
    root = Path(root)
    by_folder = {}
    for a in accounts:
        folder = safe_folder_name(a.folder if isinstance(a, FtpAccount) else a.get("folder", ""))
        name = a.name if isinstance(a, FtpAccount) else a.get("name", "")
        if folder:
            by_folder[folder.lower()] = name

    def resolve(path: Path) -> str:
        try:
            first = Path(path).relative_to(root).parts[0]
        except (ValueError, IndexError):
            return ""
        return by_folder.get(first.lower(), "")
    return resolve


class _CameraAuthorizer(DummyAuthorizer):
    """パスワードに加え、アカウントごとの接続元 IP も検証する"""

    def __init__(self, accounts: dict[str, FtpAccount]):
        super().__init__()
        self.accounts = accounts

    def get_home_dir(self, username):
        home = super().get_home_dir(username)
        try:   # 手動整理（移動）で空の受信サブフォルダが消されていても作り直す
            Path(home).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return home

    def validate_authentication(self, username, password, handler):
        super().validate_authentication(username, password, handler)
        acct = self.accounts.get(username)
        if acct is None or not acct.ip_allowed(handler.remote_ip):
            raise AuthenticationFailed("Authentication failed.")


class _PyftpdlibForwarder(logging.Handler):
    """pyftpdlib の警告（パッシブ用ポート不足など）をアプリのログ・通信記録へ回す"""
    receiver = None

    def emit(self, record):
        r = self.receiver
        if r is None:
            return
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return
        r._trace(f"[pyftpdlib] {msg}")
        if "valid passive port" in msg:
            r.stats["passive_fallback"] += 1
            r.on_log("警告: パッシブ用ポートがすべて使用中のため範囲外のポートを使いました。"
                     "ファイアウォールで遮断され転送が失敗する可能性があります（パッシブ用ポートの範囲を広げてください）")


_FORWARDER = _PyftpdlibForwarder(logging.WARNING)


class FtpReceiver:
    def __init__(self, on_log: Optional[LogCB] = None, on_file: Optional[FileCB] = None,
                 on_session: Optional[SessionCB] = None):
        self.on_log = on_log or (lambda s: None)
        self.on_file = on_file or (lambda p: None)
        self.on_session = on_session or (lambda e, ip, name: None)
        self.accounts: dict[str, FtpAccount] = {}
        self._server: Optional[FTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._fails: dict[str, deque] = {}
        self._banned: dict[str, float] = {}
        self._grace_until = 0.0      # 認証情報の変更直後は、古いパスワードで再試行するカメラを遮断しない
        self._nets: list = []
        self.policy = SecurityPolicy()
        self.received_count = 0
        self.receiving = 0               # 受信中（転送途中）のファイル数（GUI が「撮影が揃ったか」の判断に使う）
        self.active_sessions = 0
        self.tls = False
        # 接続の安定性（診断で表示）: 転送中断・応答なし切断・上限による拒否・古い接続の整理
        self.stats = {"interrupted": 0, "stalled": 0, "refused_limit": 0, "evicted": 0, "idle_timeout": 0,
                      "passive_fallback": 0, "files": 0, "bytes": 0, "seconds": 0.0}
        # 通信記録（コマンドと応答。パスワードは記録しない）。原因調査用。None なら記録しない
        self.trace_path: Optional[Path] = None
        self._trace_lock = threading.Lock()
        self._handlers: set = set()      # FTP スレッド内でのみ操作

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ------------------------------------------------------------------ 接続元チェック
    def check_client(self, ip: str) -> tuple[bool, str]:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False, "不正なアドレス"
        with self._lock:
            until = self._banned.get(ip)
            if until and until > time.monotonic():
                return False, "ログイン失敗が続いたため一時遮断中"
            self._banned.pop(ip, None)
        if self._nets:
            if not any(addr in n for n in self._nets):
                return False, "許可リストにないIP"
        elif self.policy.private_only and not (addr.is_private or addr.is_link_local or addr.is_loopback):
            return False, "LAN外（グローバルIP）からの接続"
        return True, ""

    def relax_ban(self, seconds: float) -> None:
        """ユーザー名/パスワードを変えた直後用: 遮断を解除し、しばらく遮断しない
        （カメラ側を書き換えるまでの間、カメラが古い値で再試行し続けるため）。失敗時の応答遅延は残る"""
        with self._lock:
            self._banned.clear()
            self._fails.clear()
            self._grace_until = time.monotonic() + seconds

    def record_failure(self, ip: str) -> bool:
        """失敗を記録し、遮断した場合 True"""
        now = time.monotonic()
        with self._lock:
            if now < self._grace_until:
                return False
            q = self._fails.setdefault(ip, deque())
            q.append(now)
            while q and now - q[0] > self.policy.failure_window_sec:
                q.popleft()
            if len(q) >= self.policy.max_failures:
                self._banned[ip] = now + self.policy.ban_sec
                q.clear()
                return True
            if len(self._fails) > 1000:  # メモリ肥大防止
                self._fails = {k: v for k, v in self._fails.items() if v}
        return False

    def banned_ips(self) -> list[str]:
        now = time.monotonic()
        with self._lock:
            return sorted(ip for ip, until in self._banned.items() if until > now)

    def unban_all(self) -> None:
        with self._lock:
            self._banned.clear()
            self._fails.clear()

    def _trace(self, line: str) -> None:
        path = self.trace_path
        if path is None:
            return
        try:
            with self._trace_lock:
                if path.exists() and path.stat().st_size > TRACE_MAX_BYTES:
                    os.replace(path, path.with_suffix(path.suffix + ".1"))
                with open(path, "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {line}\n")
        except OSError:
            pass

    def _session(self, event: str, ip: str, name: str = "") -> None:
        with self._lock:
            self.active_sessions = max(0, self.active_sessions + (1 if event == "login" else -1))
        self.on_session(event, ip, name)

    def camera_for_path(self, path: Path, root: Path) -> str:
        return camera_resolver(root, self.accounts.values())(Path(path))

    # ------------------------------------------------------------------ 起動/停止
    def start(self, root: str, port: int, user: str = "", password: str = "",
              passive_range: tuple[int, int] = (40000, 40049), host: str = "0.0.0.0",
              policy: Optional[SecurityPolicy] = None, tls_context=None,
              accounts: Optional[list[FtpAccount]] = None) -> None:
        """tls_context: pyOpenSSL の SSL.Context を渡すと FTPS（明示的 TLS）必須で起動
        accounts: カメラごとのアカウント（省略時は user/password の 1 アカウント）"""
        if self.running:
            return
        if policy is not None:
            self.policy = policy
        self._nets = self.policy.networks()
        root_p = Path(root)
        root_p.mkdir(parents=True, exist_ok=True)
        # pyftpdlib は未設定だと INFO を stderr に出すため、専用ハンドラーで抑制
        lg = logging.getLogger("pyftpdlib")
        if _FORWARDER not in lg.handlers:
            lg.addHandler(_FORWARDER)
        _FORWARDER.receiver = self
        lg.setLevel(logging.WARNING)
        lg.propagate = False

        if accounts is None:
            accounts = [FtpAccount(name=user, user=user, password=password)]
        active = [a for a in accounts if a.enabled and a.user and a.password]
        if not active:
            raise ValueError("有効なカメラ（アカウント）がありません")
        if len({a.user for a in active}) != len(active):
            raise ValueError("ユーザー名が重複しています")
        self.accounts = {a.user: a for a in active}
        authorizer = _CameraAuthorizer(self.accounts)
        for a in active:
            a.folder = safe_folder_name(a.folder)
            home = root_p / a.folder if a.folder else root_p
            home.mkdir(parents=True, exist_ok=True)
            authorizer.add_user(a.user, a.password, str(home), perm=WRITE_ONLY_PERM,
                                msg_login="Welcome.", msg_quit="Bye.")
        receiver = self
        if tls_context is not None:
            from pyftpdlib.handlers.ftps.control import TLS_FTPHandler
            base = TLS_FTPHandler
        else:
            base = FTPHandler

        class DTP(base.dtp_handler):
            ac_in_buffer_size = DATA_BUFFER
            timeout = DATA_STALL_SEC

            def __init__(self, sock, cmd_channel):
                super().__init__(sock, cmd_channel)
                _set_keepalive(sock)

            _counted_rx = False

            def enable_receiving(self, type, cmd):
                if not self._counted_rx:
                    self._counted_rx = True
                    receiver.receiving += 1
                super().enable_receiving(type, cmd)

            def handle_read(self):
                super().handle_read()
                self.cmd_channel._last_activity = time.monotonic()

            def close(self):
                if self._counted_rx:
                    self._counted_rx = False
                    receiver.receiving = max(0, receiver.receiving - 1)
                if not self._closed and self.receive and self.file_obj is not None:
                    n, el = self.get_transmitted_bytes(), self.get_elapsed_time()
                    self.cmd_channel._last_rate = (n, el)
                    receiver._trace(f"{self.cmd_channel.remote_ip} 転送{'完了' if self.transfer_finished else '中断'} "
                                    f"{Path(self.file_obj.name).name} {n / 1e6:.1f}MB {el:.1f}秒"
                                    + (f" {n / el / 1e6:.1f}MB/s" if el > 0 else ""))
                super().close()

            def handle_timeout(self):
                if self.get_transmitted_bytes() <= self._lastdata:
                    self.cmd_channel._why = f"転送が {DATA_STALL_SEC} 秒停止"
                    receiver.stats["stalled"] += 1
                    receiver.on_log(f"転送が {DATA_STALL_SEC} 秒止まったため切断しました（{self.cmd_channel.remote_ip}）"
                                    "※電波状況・カメラの省電力設定を確認")
                super().handle_timeout()

        class Handler(base):
            banner = "Ready."           # ソフト名・バージョンを出さない
            dtp_handler = DTP
            timeout = LOGIN_IDLE_SEC    # ログイン前の無操作で切断（ログイン後は SESSION_IDLE_SEC）
            auth_failed_timeout = receiver.policy.auth_failed_delay
            max_login_attempts = 3
            permit_foreign_addresses = False
            permit_privileged_ports = False
            use_sendfile = False
            _counted = False
            _why = ""
            _last_rate = None

            def handle(self):
                _set_keepalive(self.socket)
                self._last_activity = time.monotonic()
                receiver._handlers.add(self)
                receiver._trace(f"{self.remote_ip} 接続")
                super().handle()

            def pre_process_command(self, line, cmd, arg):
                self._last_activity = time.monotonic()
                receiver._trace(f"{self.remote_ip} > " + ("PASS ******" if cmd == "PASS" else line[:200]))
                return super().pre_process_command(line, cmd, arg)

            def respond(self, resp, *a, **k):
                receiver._trace(f"{self.remote_ip} < {resp[:120]}")
                return super().respond(resp, *a, **k)

            def handle_timeout(self):
                self._why = "無操作タイムアウト"
                if self.authenticated:
                    receiver.stats["idle_timeout"] += 1
                super().handle_timeout()

            def close(self):
                receiver._handlers.discard(self)
                super().close()

            def handle_max_cons(self):
                receiver.stats["refused_limit"] += 1
                receiver.on_log(f"接続拒否: {self.remote_ip}（同時接続数の上限）")
                super().handle_max_cons()

            def handle_max_cons_per_ip(self):
                receiver.stats["refused_limit"] += 1
                receiver.on_log(f"接続拒否: {self.remote_ip}（同じ機器からの同時接続数の上限）")
                super().handle_max_cons_per_ip()

            def on_connect(self):
                ok, why = receiver.check_client(self.remote_ip)
                if not ok:
                    receiver.on_log(f"接続拒否: {self.remote_ip}（{why}）")
                    self.respond("421 Service not available.")
                    self.close_when_done()

            def on_login(self, username):
                # 同じカメラ（同じ IP・同じユーザー）が再ログインし、古い接続が「転送の途中で STALE_SEC 以上
                # データが届いていない」= 電波断などで切れて PC 側に残った接続。閉じる（途中までのファイルは削除）。
                # 待機中（転送していない）の接続や、データが届いている接続は閉じない
                # （撮影の合間も接続を保つカメラや、複数の接続を同時に使うカメラを切らないため。
                #   待機中の接続が本当に切れていれば TCP キープアライブで検出される）
                now = time.monotonic()
                old = [h for h in list(receiver._handlers)
                       if h is not self and h.remote_ip == self.remote_ip and h.username == username
                       and h.data_channel is not None
                       and now - getattr(h, "_last_activity", 0) >= STALE_SEC]
                for h in old:
                    receiver.stats["evicted"] += 1
                    h._why = "応答がなく、カメラが再接続したため"
                    receiver.on_log(f"再接続を検出: {self.remote_ip} の応答のない古い接続を閉じました")
                    h.close()
                # ログイン後は無操作の許容時間を長くする（撮影の合間も接続を保つカメラがあるため）
                self.timeout = SESSION_IDLE_SEC
                if self._idler is not None and not self._idler.cancelled:
                    self._idler.cancel()
                    self._idler = self.ioloop.call_later(self.timeout, self.handle_timeout,
                                                         _errback=self.handle_error)
                self._counted = True
                acct = receiver.accounts.get(username)
                self._camera = acct.name if acct else username
                receiver.on_log(f"カメラ接続: {self._camera}（{self.remote_ip}・ユーザー {username}）")
                receiver._session("login", self.remote_ip, self._camera)

            def on_logout(self, username):
                self._why = self._why or "正常終了"
                self._end()

            def on_disconnect(self):
                self._end()

            def _end(self):
                receiver._trace(f"{self.remote_ip} 切断（{self._why or 'カメラ側から切断'}）")
                if self._counted:
                    self._counted = False
                    receiver.on_log(f"切断: {getattr(self, '_camera', '')} {self.remote_ip}"
                                    f"（{self._why or 'カメラ側から切断'}）")
                    receiver._session("logout", self.remote_ip, getattr(self, "_camera", ""))

            def on_login_failed(self, username, password):
                banned = receiver.record_failure(self.remote_ip)
                receiver.on_log(f"ログイン失敗: {str(username)[:32]!r} ({self.remote_ip})"
                                + ("→ 一時遮断しました" if banned else " ※カメラのユーザー名/パスワードを確認"))
                if banned:
                    self.close_when_done()

            def ftp_STOR(self, file, mode="w"):
                name = Path(file).name
                why = unsafe_upload_name(name)
                if why:
                    receiver.on_log(f"受信拒否（{why}）: {name[:80]!r} ({self.remote_ip})")
                    self.respond("553 File name not allowed.")
                    return None
                ext = Path(file).suffix.lower()
                if ext not in ALLOWED_UPLOAD_EXTS:
                    receiver.on_log(f"受信拒否（対象外のファイル形式）: {name} ({self.remote_ip})")
                    self.respond("553 File type not allowed.")
                    return None
                try:
                    free = shutil.disk_usage(self.fs.root).free
                except OSError:
                    free = 0
                if free < receiver.policy.min_free_bytes:
                    receiver.on_log(f"受信拒否（空き容量不足 {free / 1024 ** 3:.1f} GB）: {Path(file).name}")
                    self.respond("552 Insufficient storage space.")
                    return None
                return super().ftp_STOR(file, mode)

            def ftp_MKD(self, path):
                why = unsafe_upload_name(Path(path).name)
                if why:
                    receiver.on_log(f"フォルダ作成を拒否（{why}）: {Path(path).name[:80]!r} ({self.remote_ip})")
                    self.respond("553 Folder name not allowed.")
                    return None
                return super().ftp_MKD(path)

            def ftp_STOU(self, line):
                self.respond("502 Command not implemented.")

            def on_file_received(self, file):
                receiver.received_count += 1
                rate = ""
                if self._last_rate:
                    n, el = self._last_rate
                    receiver.stats["files"] += 1
                    receiver.stats["bytes"] += n
                    receiver.stats["seconds"] += el
                    rate = f"（{n / 1e6:.1f}MB" + (f"・{n / el / 1e6:.1f}MB/s）" if el > 0.05 else "）")
                receiver.on_log(f"受信完了: {file}{rate}")
                try:
                    receiver.on_file(Path(file))
                except Exception as e:  # noqa: BLE001
                    receiver.on_log(f"受信後処理エラー: {e}")

            def on_incomplete_file_received(self, file):
                receiver.stats["interrupted"] += 1
                receiver.on_log(f"受信中断（不完全なファイルを削除）: {file}")
                try:
                    Path(file).unlink(missing_ok=True)
                except OSError:
                    pass

        Handler.authorizer = authorizer
        Handler.passive_ports = range(passive_range[0], passive_range[1] + 1)
        if tls_context is not None:
            Handler.ssl_context = tls_context
            Handler.tls_control_required = True   # 暗号化前のログインを拒否（パスワード保護）
            Handler.tls_data_required = True      # 暗号化されていないファイル転送を拒否
        self.tls = tls_context is not None
        # 例外はここで送出させる（ポート使用中・権限不足など）
        self._server = FTPServer((host, int(port)), Handler)
        self._server.max_cons = MAX_SOCKETS
        self._server.max_cons_per_ip = MAX_CONS_PER_IP
        self.active_sessions = 0
        self._handlers = set()
        self.receiving = 0
        self.stats = dict.fromkeys(self.stats, 0)
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="ftp-server", daemon=True)
        self._thread.start()
        scope = "許可リストのIPのみ" if self._nets else "LAN内のみ"
        proto = "FTPS（TLS暗号化必須）" if self.tls else "FTP（暗号化なし）"
        self.on_log(f"{proto}サーバー開始: ポート {port} / パッシブ {passive_range[0]}-{passive_range[1]} / "
                    f"保存先 {root_p} / 接続元 {scope}")

    def _loop(self) -> None:
        srv = self._server
        try:
            while not self._stop.is_set():
                srv.ioloop.loop(1.0, blocking=False)   # 待機中は select() でスリープ
        except Exception as e:  # noqa: BLE001
            self.on_log(f"FTPサーバー異常終了: {e}")
        finally:
            try:
                srv.close_all()
            except Exception:  # noqa: BLE001
                pass

    def stop(self) -> None:
        if not self.running:
            return
        self._stop.set()
        self._thread.join(timeout=5)
        self._thread = None
        self._server = None
        if self.active_sessions:
            self.active_sessions = 0
            self.on_session("logout", "", "")
        self.on_log("FTPサーバー停止")
