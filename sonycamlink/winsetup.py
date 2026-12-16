"""Windows 側の接続設定（ファイアウォール・ネットワークプロファイル・スリープ防止・自動起動）

Windows 以外で呼ばれても例外にならないよう、各関数は安全に何もしない/False を返す。
"""
from __future__ import annotations

import json
import os
import socket
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
RULE_PREFIX = "SonyCamLink"
RULE_PORTS = f"{RULE_PREFIX} FTP (TCP-In)"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
CREATE_NO_WINDOW = 0x08000000


# --------------------------------------------------------------------------- 共通
def system32() -> str:
    """Windows のシステムフォルダ（C:\\Windows\\System32）。
    コマンドは必ずここから絶対パスで起動する（カレントフォルダや PATH に置かれた同名の偽物を起動しないため）"""
    if IS_WINDOWS:
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(260)
            n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, 260)
            if 0 < n < 260:
                return buf.value
        except Exception:  # noqa: BLE001
            pass
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")


def system_exe(*parts: str) -> str:
    return os.path.join(system32(), *parts)


def powershell_exe() -> str:
    return system_exe("WindowsPowerShell", "v1.0", "powershell.exe")


def _powershell(script: str, timeout: int = 30) -> tuple[int, str]:
    if not IS_WINDOWS:
        return 1, "Windows ではありません"
    try:
        r = subprocess.run(
            [powershell_exe(), "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script],
            capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW)
        out = (r.stdout or b"").decode("utf-8", "replace") + (r.stderr or b"").decode("utf-8", "replace")
        return r.returncode, out.strip()
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)


def _json_list(text: str) -> list:
    text = text.strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    return data if isinstance(data, list) else [data]


def is_admin() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


ELEVATED_TAMPERED = 97     # スクリプトが書き換えられていたため実行しなかった
_STILL_ACTIVE = 259


def elevated_script_body(script: str) -> tuple[str, list[str]]:
    """管理者として実行するスクリプト本体と、各手順の名前。
    失敗したら「10 + 手順番号」を $global:SclCode に入れる（ログファイルは作らない）"""
    steps = [ln for ln in script.splitlines() if ln.strip()]
    lines = ["$ErrorActionPreference='Stop'", "$global:SclCode=1", "$global:SclStep=0", "try {"]
    for i, ln in enumerate(steps, 1):
        lines += [f"$global:SclStep={i}", ln]
    lines += ["$global:SclCode=0", "} catch { $global:SclCode = 10 + $global:SclStep }"]
    names = [(ln.split() or ["?"])[0] for ln in steps]
    return "\n".join(lines) + "\n", names


def elevated_command(ps1: str, sha256_hex: str) -> str:
    """管理者の PowerShell に渡す -Command。ファイルを 1 回だけ読み、ハッシュが一致したときだけ
    メモリ上の内容を実行する（書き込みから実行までの間に他のプログラムが中身をすり替えても実行されない）"""
    path = ps1.replace("'", "''")
    return ("$b=[IO.File]::ReadAllBytes('" + path + "');"
            "$h=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($b)) -replace '-','';"
            f"if($h -ne '{sha256_hex.upper()}'){{exit {ELEVATED_TAMPERED}}};"
            "& ([ScriptBlock]::Create([Text.Encoding]::UTF8.GetString($b)));"
            "exit $global:SclCode")


def describe_elevated_exit(code: int, step_names: list[str]) -> str:
    if code == 0:
        return ""
    if code == ELEVATED_TAMPERED:
        return "設定用のスクリプトが途中で書き換えられたため、実行を中止しました（セキュリティソフトを確認してください）"
    if code == _STILL_ACTIVE:
        return "管理者としての処理が時間内に終わりませんでした"
    if 10 < code <= 10 + len(step_names):
        n = code - 10
        return f"{n} 番目の手順（{step_names[n - 1]}）で失敗しました"
    return f"管理者としての処理が失敗しました（終了コード {code}）"


def run_powershell_elevated(script: str, timeout_ms: int = 120_000) -> tuple[bool, str]:
    """UAC 昇格して PowerShell スクリプトを実行し、終了を待つ。"""
    if not IS_WINDOWS:
        return False, "Windows ではありません"
    import ctypes
    import hashlib
    from ctypes import wintypes

    body, names = elevated_script_body(script)
    data = body.encode("utf-8")
    fd, ps1 = tempfile.mkstemp(suffix=".ps1", prefix="sonycamlink_")
    with os.fdopen(fd, "wb") as f:
        f.write(data)

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR),
                    ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                    ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                    ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(sei)
    sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = powershell_exe()
    sei.lpParameters = ('-NoProfile -NonInteractive -WindowStyle Hidden -Command "'
                        + elevated_command(ps1, hashlib.sha256(data).hexdigest()) + '"')
    sei.lpDirectory = system32()
    sei.nShow = 0
    ctypes.windll.shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    ctypes.windll.shell32.ShellExecuteExW.restype = wintypes.BOOL
    try:
        if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
            return False, "管理者権限での実行がキャンセルされました"
        k32 = ctypes.windll.kernel32
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.WaitForSingleObject(sei.hProcess, timeout_ms)
        code = wintypes.DWORD()
        k32.GetExitCodeProcess(sei.hProcess, ctypes.byref(code))
        k32.CloseHandle(sei.hProcess)
        return code.value == 0, describe_elevated_exit(code.value, names)
    finally:
        try:
            os.remove(ps1)
        except OSError:
            pass


def app_executable() -> str:
    """ファイアウォールのプログラム規則に使う実行ファイル"""
    return sys.executable


# --------------------------------------------------------------------------- IP アドレス
@dataclass
class LocalAddress:
    ip: str
    interface: str
    prefix: int = 24     # サブネットのプレフィックス長（カメラが同じネットワークにいるかの判定用）

    def network(self):
        import ipaddress
        return ipaddress.ip_network(f"{self.ip}/{self.prefix}", strict=False)


def local_ipv4_addresses() -> list[LocalAddress]:
    addrs: list[LocalAddress] = []
    if IS_WINDOWS:
        code, out = _powershell(
            "Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' -and "
            "$_.IPAddress -notlike '169.254.*' } | Select-Object IPAddress,InterfaceAlias,PrefixLength | ConvertTo-Json")
        if code == 0:
            for d in _json_list(out):
                try:
                    prefix = int(d.get("PrefixLength") or 24)
                except (TypeError, ValueError):
                    prefix = 24
                addrs.append(LocalAddress(d.get("IPAddress", ""), d.get("InterfaceAlias", ""), prefix))
    if not addrs:
        seen = set()
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("192.0.2.1", 9))  # 実際には送信しない（経路決定のみ）
            ip = s.getsockname()[0]
            s.close()
            seen.add(ip)
            addrs.append(LocalAddress(ip, "既定のネットワーク"))
        except OSError:
            pass
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                if ip not in seen and not ip.startswith(("127.", "169.254.")):
                    seen.add(ip)
                    addrs.append(LocalAddress(ip, ""))
        except OSError:
            pass
    return addrs


# --------------------------------------------------------------------------- ファイアウォール
def firewall_rules() -> list[dict]:
    """登録済みの SonyCamLink 規則（非管理者でも参照可）"""
    code, out = _powershell(
        f"Get-NetFirewallRule -DisplayName '{RULE_PREFIX}*' -ErrorAction SilentlyContinue | ForEach-Object {{"
        " $pf = $_ | Get-NetFirewallPortFilter; $af = $_ | Get-NetFirewallApplicationFilter;"
        " [pscustomobject]@{Name=$_.DisplayName; Enabled=[string]$_.Enabled; Action=[string]$_.Action;"
        " Profile=[string]$_.Profile; LocalPort=($pf.LocalPort -join ','); Program=$af.Program } } | ConvertTo-Json")
    return _json_list(out) if code == 0 else []


def blocking_rules_for_app() -> list[str]:
    """「アクセスを許可しない」を選んだ時に Windows が作るブロック規則を検出"""
    exe = app_executable().replace("'", "''")
    code, out = _powershell(
        f"Get-NetFirewallApplicationFilter -Program '{exe}' -ErrorAction SilentlyContinue | Get-NetFirewallRule |"
        " Where-Object { $_.Action -eq 'Block' -and $_.Direction -eq 'Inbound' } | Select-Object -ExpandProperty DisplayName")
    return [l for l in out.splitlines() if l.strip()] if code == 0 else []


def firewall_script(port: int, passive: tuple[int, int], allow_public: bool) -> str:
    exe = app_executable().replace("'", "''")
    profile = "Any" if allow_public else "Private,Domain"
    return "\n".join([
        f"Get-NetFirewallRule -DisplayName '{RULE_PREFIX}*' -ErrorAction SilentlyContinue | Remove-NetFirewallRule",
        # 過去に「キャンセル」した際のブロック規則を削除（ブロックは許可より優先されるため）
        f"Get-NetFirewallApplicationFilter -Program '{exe}' -ErrorAction SilentlyContinue | Get-NetFirewallRule |"
        " Where-Object { $_.Action -eq 'Block' -and $_.Direction -eq 'Inbound' } | Remove-NetFirewallRule",
        # -RemoteAddress LocalSubnet: 同じネットワーク（サブネット）内の機器からのみ許可
        f"New-NetFirewallRule -DisplayName '{RULE_PORTS}' -Direction Inbound -Action Allow -Protocol TCP"
        f" -LocalPort {int(port)},'{int(passive[0])}-{int(passive[1])}' -Profile {profile}"
        f" -RemoteAddress LocalSubnet -Program '{exe}'"
        " -Description 'Sony camera FTP transfer (SonyCamLink)' | Out-Null",
    ])


def enable_firewall(port: int, passive: tuple[int, int], allow_public: bool = False) -> tuple[bool, str]:
    return run_powershell_elevated(firewall_script(port, passive, allow_public))


def prepare_pc_script(port: int, passive: tuple[int, int], allow_public: bool,
                      private_interfaces: list[int]) -> str:
    """FTP 受信に必要な Windows 設定（ファイアウォール許可＋ネットワークのプライベート化）を 1 回の管理者確認で"""
    lines = [firewall_script(port, passive, allow_public)]
    for idx in private_interfaces:
        lines.append(f"Set-NetConnectionProfile -InterfaceIndex {int(idx)} -NetworkCategory Private")
    return "\n".join(lines)


def prepare_pc(port: int, passive: tuple[int, int], allow_public: bool = False,
               private_interfaces: list[int] | None = None) -> tuple[bool, str]:
    return run_powershell_elevated(prepare_pc_script(port, passive, allow_public, private_interfaces or []))


def disable_firewall() -> tuple[bool, str]:
    return run_powershell_elevated(
        f"Get-NetFirewallRule -DisplayName '{RULE_PREFIX}*' -ErrorAction SilentlyContinue | Remove-NetFirewallRule")


# --------------------------------------------------------------------------- ネットワークプロファイル
_CATEGORY = {"0": "Public", "1": "Private", "2": "DomainAuthenticated"}
CATEGORY_JA = {"Public": "パブリック", "Private": "プライベート", "DomainAuthenticated": "ドメイン"}


def network_profiles() -> list[dict]:
    code, out = _powershell(
        "Get-NetConnectionProfile | Select-Object Name,InterfaceAlias,InterfaceIndex,"
        "@{n='Category';e={[string]$_.NetworkCategory}} | ConvertTo-Json")
    res = []
    for d in (_json_list(out) if code == 0 else []):
        cat = str(d.get("Category", ""))
        d["Category"] = _CATEGORY.get(cat, cat)
        res.append(d)
    return res


def set_network_private(interface_index: int) -> tuple[bool, str]:
    return run_powershell_elevated(
        f"Set-NetConnectionProfile -InterfaceIndex {int(interface_index)} -NetworkCategory Private")


# --------------------------------------------------------------------------- スリープ防止
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def set_prevent_sleep(enabled: bool) -> bool:
    """FTP 受信中に PC がスリープして転送が途切れるのを防ぐ（呼び出しスレッドに適用）"""
    if not IS_WINDOWS:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        fn = ctypes.windll.kernel32.SetThreadExecutionState
        fn.argtypes = [wintypes.DWORD]
        fn.restype = wintypes.DWORD
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if enabled else 0)
        return bool(fn(flags))
    except Exception:  # noqa: BLE001
        return False


THREAD_MODE_BACKGROUND_BEGIN = 0x00010000
THREAD_MODE_BACKGROUND_END = 0x00020000


def set_background_mode(enabled: bool) -> bool:
    """呼び出しスレッドの CPU/I/O/メモリ優先度を下げる（整理処理で PC の操作を妨げない）"""
    if not IS_WINDOWS:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.GetCurrentThread.restype = wintypes.HANDLE
        k32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        k32.SetThreadPriority.restype = wintypes.BOOL
        mode = THREAD_MODE_BACKGROUND_BEGIN if enabled else THREAD_MODE_BACKGROUND_END
        return bool(k32.SetThreadPriority(k32.GetCurrentThread(), mode))
    except Exception:  # noqa: BLE001 - 優先度変更の失敗で処理を止めない
        return False


def suppress_drive_error_dialogs() -> None:
    """空のカードリーダー等にアクセスした際の「ディスクを挿入してください」ダイアログを抑止"""
    if IS_WINDOWS:
        import ctypes
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x8000)  # FAILCRITICALERRORS | NOOPENFILEERRORBOX


# --------------------------------------------------------------------------- 自動起動
def _autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else exe}" -m sonycamlink --minimized'


def get_autostart(name: str = "SonyCamLink") -> bool:
    if not IS_WINDOWS:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, name)
            return True
    except OSError:
        return False


def set_autostart(enabled: bool, name: str = "SonyCamLink") -> bool:
    if not IS_WINDOWS:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if enabled:
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, _autostart_command())
            else:
                try:
                    winreg.DeleteValue(k, name)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- その他
DYNAMIC_PORTS = (49152, 65535)   # Windows が他のソフトの通信に自動で割り当てるポート範囲（既定）


def parse_port_ranges(text: str) -> list[tuple[int, int]]:
    """netsh の出力から「開始ポート 終了ポート」の行を取り出す"""
    out = []
    for line in text.splitlines():
        m = re.match(r"\s*(\d{1,5})\s+(\d{1,5})\b", line)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if 0 < a <= b <= 65535:
                out.append((a, b))
    return out


def excluded_port_ranges() -> list[tuple[int, int]]:
    """Hyper-V・WSL・Docker などが予約しているポート範囲（このポートは他のソフトが使えない）。
    予約は再起動のたびに変わることがあり、パッシブ用ポートと重なると転送が失敗する"""
    if not IS_WINDOWS:
        return []
    try:
        r = subprocess.run([system_exe("netsh.exe"), "interface", "ipv4", "show", "excludedportrange", "protocol=tcp"],
                           capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW)
        return parse_port_ranges((r.stdout or b"").decode("utf-8", "replace"))
    except (OSError, subprocess.SubprocessError):
        return []


def port_in_use(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if not IS_WINDOWS:   # 直前の接続の TIME_WAIT を「使用中」と誤判定しない（Windows では不要かつ意味が異なる）
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", int(port)))
        return False
    except OSError:
        return True
    finally:
        s.close()


def open_settings(uri: str) -> None:
    """ms-settings:network-mobilehotspot など Windows の設定画面を開く"""
    if IS_WINDOWS:
        os.startfile(uri)  # type: ignore[attr-defined]


def open_folder(path: str) -> None:
    if IS_WINDOWS:
        os.startfile(path)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
