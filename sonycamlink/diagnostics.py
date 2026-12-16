"""接続診断: カメラが FTP 転送できない原因を順に調べる

すべて読み取りのみで、設定は変更しない（修正はボタン操作でユーザーが行う）。
ログインは行わないため、診断で失敗回数が増えたり BAN されたりすることはない。
"""
from __future__ import annotations

import ipaddress
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import winsetup

OK, INFO, WARN, ERROR = "ok", "info", "warn", "error"
LEVEL_JA = {OK: "OK", INFO: "情報", WARN: "注意", ERROR: "問題"}


@dataclass
class DiagItem:
    level: str
    title: str
    detail: str = ""
    hint: str = ""
    action: str = ""      # GUI の修正ボタン: start_ftp / firewall / private / unban / create_ca


@dataclass
class DiagContext:
    """診断に必要な情報（GUI から渡す。テストでは差し替え可能）"""
    port: int
    passive: tuple[int, int]
    running: bool
    tls: bool
    accounts: list[dict]
    receive_dir: str
    dest_root: str
    min_free_gb: int = 2
    allowed_clients: list = field(default_factory=list)
    banned: list = field(default_factory=list)
    ca_pem: Optional[bytes] = None          # FTPS 用ローカル CA（証明書のみ）
    ftps_enabled: bool = False
    windows_checks: bool = winsetup.IS_WINDOWS
    addresses: Optional[list] = None        # 省略時は自動取得
    ping: bool = True
    link_stats: dict = field(default_factory=dict)   # 起動後の転送中断・応答なし切断などの回数


def _probe(ip: str, port: int, ca_pem: Optional[bytes], timeout: float = 3.0) -> tuple[str, str]:
    """バナー確認と（FTPS なら）TLS ハンドシェイク＋証明書検証。ログインはしない"""
    try:
        sock = socket.create_connection((ip, port), timeout=timeout)
    except OSError as e:
        return ERROR, f"接続できません（{e.strerror or e}）"
    try:
        f = sock.makefile("rb")
        banner = f.readline(512).decode("ascii", "replace").strip()
        if not banner.startswith("220"):
            return ERROR, f"FTP の応答ではありません: {banner[:60] or '(応答なし)'}"
        if ca_pem is None:
            sock.sendall(b"QUIT\r\n")
            return OK, "FTP 応答あり"
        sock.sendall(b"AUTH TLS\r\n")
        resp = f.readline(512).decode("ascii", "replace").strip()
        if not resp.startswith("234"):
            return ERROR, f"TLS を開始できません: {resp[:60]}"
        ctx = ssl.create_default_context(cadata=ca_pem.decode("ascii"))
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            with ctx.wrap_socket(sock, server_hostname=ip) as tls:
                ver = tls.version()
                tls.sendall(b"QUIT\r\n")
        except ssl.SSLCertVerificationError as e:
            return ERROR, f"証明書を検証できません（{e.verify_message}）"
        except (ssl.SSLError, OSError) as e:
            return ERROR, f"TLS エラー（{e}）"
        return OK, f"FTPS 応答あり（{ver}・証明書の検証 OK）"
    except OSError as e:
        return ERROR, f"通信エラー（{e}）"
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _ping(ip: str) -> Optional[bool]:
    # Windows では System32 の ping を絶対パスで使う（カレントフォルダの同名ファイルを起動しない）
    exe = winsetup.system_exe("PING.EXE") if sys.platform == "win32" else shutil.which("ping")
    if not exe or not os.path.isfile(exe):
        return None
    args = [exe, "-n", "1", "-w", "1000", ip] if sys.platform == "win32" else [exe, "-c", "1", "-W", "1", ip]
    try:
        r = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                           creationflags=winsetup.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None


def _writable(path: str) -> tuple[bool, str]:
    p = Path(path)
    try:
        p.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".scl_diag_", dir=p)
        os.close(fd)
        os.remove(tmp)
        return True, ""
    except OSError as e:
        return False, str(e.strerror or e)


def _ports_of(rule: dict) -> set[int]:
    ports: set[int] = set()
    for part in str(rule.get("LocalPort", "")).replace(" ", "").split(","):
        if "-" in part:
            a, _, b = part.partition("-")
            if a.isdigit() and b.isdigit():
                ports.update(range(int(a), int(b) + 1))
        elif part.isdigit():
            ports.add(int(part))
    return ports


def camera_ips(ctx: DiagContext) -> list[str]:
    """設定に書かれた単一 IP（アカウントの接続元・許可リスト）"""
    out: list[str] = []
    for v in [a.get("allowed_ip", "") for a in ctx.accounts if a.get("enabled", True)] + list(ctx.allowed_clients):
        v = str(v).strip()
        try:
            net = ipaddress.ip_network(v, strict=False)
        except ValueError:
            continue
        if net.num_addresses == 1:
            ip = str(net.network_address)
            if ip not in out:
                out.append(ip)
    return out


def run_diagnostics(ctx: DiagContext, progress: Optional[Callable[[str], None]] = None) -> list[DiagItem]:
    say = progress or (lambda s: None)
    items: list[DiagItem] = []
    add = items.append

    # ---- アカウント
    say("アカウントを確認中…")
    enabled = [a for a in ctx.accounts if a.get("enabled", True)]
    users = [a.get("user", "") for a in enabled]
    if not enabled:
        add(DiagItem(ERROR, "有効なカメラがありません", hint="カメラの一覧で 1 台以上を有効にしてください。"))
    dup = sorted({u for u in users if users.count(u) > 1})
    if dup:
        add(DiagItem(ERROR, "ユーザー名が重複しています", ", ".join(dup), "カメラごとに別のユーザー名にしてください。"))
    weak = [a.get("name", "") for a in enabled if len(a.get("password", "")) < 8]
    if weak:
        add(DiagItem(WARN, "短いパスワードのカメラがあります", ", ".join(weak), "8 文字以上を推奨します（「再生成」で作り直せます）。"))
    for a in enabled:
        ip = str(a.get("allowed_ip", "")).strip()
        if ip:
            try:
                ipaddress.ip_network(ip, strict=False)
            except ValueError:
                add(DiagItem(ERROR, f"{a.get('name')}: 接続元 IP の書式が不正です", ip,
                             "例: 192.168.1.50 または 192.168.1.0/24。空欄なら制限しません。"))

    # ---- IP アドレス
    say("PC の IP アドレスを確認中…")
    addrs = ctx.addresses if ctx.addresses is not None else winsetup.local_ipv4_addresses()
    if not addrs:
        add(DiagItem(ERROR, "PC の IP アドレスが見つかりません",
                     hint="Wi-Fi / 有線 LAN に接続しているか確認してください。"))
    else:
        add(DiagItem(INFO, "PC の IP アドレス",
                     "\n".join(f"{a.ip}/{a.prefix}　{a.interface}" for a in addrs),
                     "カメラの「サーバー名（ホスト名）」にはカメラと同じネットワークの IP を入力します。"))

    # ---- カメラが同じネットワークにいるか
    nets = []
    for a in addrs:
        try:
            nets.append(a.network())
        except ValueError:
            pass
    for ip in camera_ips(ctx):
        addr = ipaddress.ip_address(ip)
        same = any(addr in n for n in nets)
        alive = _ping(ip) if ctx.ping else None
        state = {True: "ping 応答あり", False: "ping 応答なし", None: "ping 未確認"}[alive]
        if not same:
            add(DiagItem(ERROR, f"カメラ {ip} は PC と別のネットワークです", state,
                         "カメラと PC を同じ Wi-Fi（同じルーター）に接続してください。ゲスト用 Wi-Fi は端末同士が通信できないことがあります。"))
        elif alive is False:
            add(DiagItem(WARN, f"カメラ {ip} から応答がありません", state,
                         "カメラの電源・Wi-Fi 接続を確認してください（機種や設定により ping に応答しない場合もあります）。"))
        else:
            add(DiagItem(OK, f"カメラ {ip} は同じネットワークです", state))

    # ---- サーバー
    say("FTP サーバーを確認中…")
    if not ctx.running:
        if winsetup.port_in_use(ctx.port):
            add(DiagItem(ERROR, f"ポート {ctx.port} は他のソフトが使用中です",
                         hint="他の FTP サーバーを止めるか、ポート番号を変えてカメラ側も合わせてください。"))
        add(DiagItem(ERROR, "FTP サーバーが停止しています", hint="「FTP サーバー開始」を押してください。",
                     action="start_ftp"))
    else:
        add(DiagItem(OK, "FTP サーバー稼働中",
                     f"ポート {ctx.port} / パッシブ {ctx.passive[0]}-{ctx.passive[1]}" + ("・FTPS" if ctx.tls else "")))
        busy = [p for p in range(ctx.passive[0], ctx.passive[1] + 1) if winsetup.port_in_use(p)]
        n_pasv = ctx.passive[1] - ctx.passive[0] + 1
        if ctx.windows_checks:
            excl = winsetup.excluded_port_ranges()
            hit = sorted({p for a, b in excl for p in range(max(a, ctx.passive[0]), min(b, ctx.passive[1]) + 1)})
            if any(a <= ctx.port <= b for a, b in excl):
                add(DiagItem(ERROR, f"ポート {ctx.port} は Windows が予約しています",
                             "Hyper-V・WSL・Docker などが使う予約範囲に入っています。",
                             "ポート番号を変更し、カメラ側も同じ番号にしてください。"))
            if hit:
                add(DiagItem(ERROR if len(hit) >= n_pasv else WARN,
                             f"パッシブ用ポートのうち {len(hit)} 個を Windows が予約しています",
                             f"予約中: {hit[0]}〜{hit[-1]}（Hyper-V・WSL・Docker など。再起動のたびに変わることがあります）",
                             "パッシブ用ポートを 49152 未満の範囲（例: 40000〜40049）に変え、PC の準備をやり直してください。"))
        if ctx.passive[1] >= winsetup.DYNAMIC_PORTS[0] and ctx.passive[0] <= winsetup.DYNAMIC_PORTS[1]:
            add(DiagItem(WARN, "パッシブ用ポートが Windows の自動割り当て範囲（49152〜65535）と重なっています",
                         f"現在 {ctx.passive[0]}〜{ctx.passive[1]}。他のソフトの通信や Hyper-V などの予約と重なり、"
                         "転送が失敗することがあります。",
                         "詳細モードの ①接続設定 でパッシブ用ポートを 40000〜40049 などに変え、PC の準備をやり直してください"
                         "（カメラ側の変更は不要です）。"))
        if len(busy) > (ctx.passive[1] - ctx.passive[0] + 1) // 2:
            add(DiagItem(WARN, "パッシブポートの多くが使用中です", ", ".join(map(str, busy[:10])),
                         "パッシブポートの範囲を変更してください。"))
        for a in addrs:
            say(f"{a.ip} に接続中…")
            level, msg = _probe(a.ip, ctx.port, ctx.ca_pem if ctx.tls else None)
            add(DiagItem(level, f"{a.ip}:{ctx.port} への接続", msg,
                         "" if level == OK else "ファイアウォールやセキュリティソフトが通信を止めていないか確認してください。"))

    # ---- FTPS
    if ctx.ftps_enabled and not ctx.ca_pem:
        add(DiagItem(ERROR, "FTPS 用のルート証明書がありません", hint="「証明書を作成してカードへ書き出す」を実行してください。",
                     action="create_ca"))
    elif ctx.ftps_enabled:
        add(DiagItem(INFO, "FTPS が有効です",
                     hint="カメラ側でルート証明書のインポートと「暗号化: する（FTPS）」の設定が必要です。"))
    else:
        add(DiagItem(INFO, "暗号化なし（FTP）で受信します", hint="家庭内 LAN 以外で使う場合は FTPS を推奨します。"))

    # ---- Windows ファイアウォール・ネットワーク
    if ctx.windows_checks:
        say("ファイアウォールを確認中…")
        rules = [r for r in winsetup.firewall_rules() if str(r.get("Action", "")).lower() == "allow"
                 and str(r.get("Enabled", "")).lower() in ("true", "1")]
        need = {ctx.port, *range(ctx.passive[0], ctx.passive[1] + 1)}
        have: set[int] = set()
        exe = winsetup.app_executable().lower()
        prog_ok = True
        for r in rules:
            have |= _ports_of(r)
            prog = str(r.get("Program") or "").lower()
            if prog and prog not in ("any", exe):
                prog_ok = False
        if not rules:
            add(DiagItem(ERROR, "ファイアウォールの許可規則がありません", hint="「ファイアウォールを設定」を押してください。",
                         action="firewall"))
        elif not need <= have:
            miss = sorted(need - have)
            add(DiagItem(ERROR, "ファイアウォールで許可されていないポートがあります",
                         ", ".join(map(str, miss[:10])), "「ファイアウォールを設定」で作り直してください。", action="firewall"))
        elif not prog_ok:
            add(DiagItem(WARN, "ファイアウォール規則のプログラムが現在のアプリと異なります",
                         hint="アプリを移動・更新した場合は「ファイアウォールを設定」で作り直してください。", action="firewall"))
        else:
            add(DiagItem(OK, "ファイアウォールの許可規則", ", ".join(str(r.get("Name")) for r in rules)))
        blocks = winsetup.blocking_rules_for_app()
        if blocks:
            add(DiagItem(ERROR, "このアプリをブロックする規則があります", "\n".join(blocks),
                         "初回起動時に「許可しない」を選ぶと作られます。「ファイアウォールを設定」で削除できます。",
                         action="firewall"))
        say("ネットワークの種類を確認中…")
        for prof in winsetup.network_profiles():
            cat = prof.get("Category", "")
            name = f"{prof.get('Name', '')}（{prof.get('InterfaceAlias', '')}）"
            if cat == "Public":
                add(DiagItem(WARN, f"{name} はパブリックネットワークです",
                             "パブリックでは安全のため受信しません（許可規則もプライベート/ドメインのみ）。",
                             "自宅などの信頼できるネットワークなら「プライベートにする」を押してください。",
                             action="private"))
            else:
                add(DiagItem(OK, f"{name}", winsetup.CATEGORY_JA.get(cat, cat)))

    # ---- BAN
    if ctx.banned:
        add(DiagItem(WARN, "ログイン失敗でブロック中の IP があります", ", ".join(ctx.banned),
                     "カメラのユーザー名/パスワードを確認してから解除してください。", action="unban"))

    # ---- 接続の安定性（サーバー起動後の記録）
    st = ctx.link_stats or {}
    drops = st.get("interrupted", 0) + st.get("stalled", 0) + st.get("evicted", 0)
    if st.get("refused_limit"):
        add(DiagItem(WARN, f"同時接続数の上限で接続を断った回数: {st['refused_limit']}",
                     hint="カメラが短時間に何度も再接続しています。下の「受信が途中で切れた」の対策も確認してください。"))
    if drops:
        add(DiagItem(WARN, "受信が途中で切れています",
                     f"転送中断 {st.get('interrupted', 0)} 回 / 応答なし切断 {st.get('stalled', 0)} 回 / "
                     f"再接続 {st.get('evicted', 0)} 回（FTPサーバー開始後）",
                     "多くは Wi-Fi の電波状況が原因です。① カメラとアクセスポイントを近づける ② 5GHz 帯の SSID につなぐ "
                     "③ PC は有線 LAN で接続（PC も Wi-Fi だと同じ電波を往復で使うため速度が半分以下になります） "
                     "④ PC の Wi-Fi アダプターの省電力（「電力の節約のために、コンピューターでこのデバイスの電源をオフにできるようにする」）"
                     "をオフ ⑤ カメラ側の省電力・自動電源オフの設定を確認。途中までのファイルは自動で削除され、カメラが送り直します。"))
    elif ctx.running and st:
        add(DiagItem(OK, "受信の途中切断はありません"))
    if st.get("passive_fallback"):
        add(DiagItem(ERROR, f"パッシブ用ポートが足りませんでした（{st['passive_fallback']} 回）",
                     "範囲外のポートはファイアウォールで遮断されるため、転送が失敗します。",
                     "詳細モードの ①接続設定 でパッシブ用ポートの範囲を広げ（例: 40000〜40049）、"
                     "PC の準備（ファイアウォールの許可）をやり直してください。", action="firewall"))
    if st.get("idle_timeout"):
        add(DiagItem(INFO, f"無操作のため切断した接続: {st['idle_timeout']} 回",
                     "カメラが長時間何も送らなかった接続です。次の撮影時にカメラが自動で再接続します。"))
    if st.get("files"):
        sec = st.get("seconds") or 0
        rate = st["bytes"] / sec / 1e6 if sec > 0 else 0
        lvl = WARN if 0 < rate < 3 else INFO
        add(DiagItem(lvl, f"受信速度（平均）: {rate:.1f} MB/秒（{st['files']} ファイル・{st['bytes'] / 1e6:.0f} MB）",
                     hint=("かなり遅い状態です。カメラを 5GHz 帯につなぐ、PC を有線 LAN にする、アクセスポイントに近づけると"
                           "改善します。" if lvl == WARN else "")))
    if ctx.running:
        add(DiagItem(INFO, "通信記録: ftp_trace.log",
                     "カメラと PC のやり取り（コマンド・応答・切断理由・ファイルごとの速度）を記録しています。"
                     "パスワードは記録しません。",
                     "つながらない・切れる原因を調べるときに、このファイルの内容を確認してください。",
                     action="open_trace"))

    # ---- フォルダ
    say("フォルダを確認中…")
    for label, path in (("受信フォルダ", ctx.receive_dir), ("整理先フォルダ", ctx.dest_root)):
        ok, err = _writable(path)
        if not ok:
            add(DiagItem(ERROR, f"{label}に書き込めません", f"{path}\n{err}", "フォルダの場所やアクセス権を確認してください。"))
            continue
        try:
            free = shutil.disk_usage(path).free
        except OSError:
            free = -1
        if 0 <= free < ctx.min_free_gb * 1024 ** 3:
            add(DiagItem(ERROR, f"{label}の空き容量が不足しています", f"{path}\n空き {free / 1024 ** 3:.1f} GB",
                         f"{ctx.min_free_gb} GB 未満では受信を拒否します。"))
        else:
            add(DiagItem(OK, label, f"{path}\n空き {free / 1024 ** 3:.1f} GB" if free >= 0 else path))
    return items


def summarize(items: Iterable[DiagItem]) -> str:
    items = list(items)
    errs = sum(1 for i in items if i.level == ERROR)
    warns = sum(1 for i in items if i.level == WARN)
    if errs:
        return f"問題 {errs} 件・注意 {warns} 件"
    if warns:
        return f"注意 {warns} 件（問題なし）"
    return "問題は見つかりませんでした"
