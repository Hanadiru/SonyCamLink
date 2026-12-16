"""起動の入口。--cleanup / --purge は GUI を読み込まずに処理する（アンインストーラーから呼ばれる）"""
from __future__ import annotations

import shutil
import sys

from . import APP_NAME

MUTEX_NAME = "SonyCamLinkAppMutex"   # インストーラー/アンインストーラーが起動中かを判定する
_MUTEX = None


def cleanup(purge: bool = False) -> int:
    """Windows に残した設定を元に戻す: 自動起動の登録・ファイアウォール規則（管理者確認あり）"""
    from . import winsetup
    from .config import config_dir
    msgs = []
    if winsetup.get_autostart():
        msgs.append("自動起動: " + ("削除" if winsetup.set_autostart(False) else "削除に失敗"))
    if winsetup.IS_WINDOWS and winsetup.firewall_rules():
        ok, detail = winsetup.disable_firewall()     # UAC の確認が表示される
        msgs.append("ファイアウォール規則: " + ("削除" if ok else f"削除できませんでした {detail[-200:]}"))
    if purge:
        d = config_dir()
        shutil.rmtree(d, ignore_errors=True)
        msgs.append(f"設定・履歴・証明書を削除: {d}")
    else:
        try:
            with open(config_dir() / "SonyCamLink.log", "a", encoding="utf-8") as f:
                for m in msgs or ["後片付け: 対象なし"]:
                    f.write(f"[cleanup] {m}\n")
        except OSError:
            pass
    if sys.stdout is not None:
        for m in msgs or ["後片付けの対象はありません"]:
            try:
                print(m)
            except (OSError, UnicodeEncodeError):
                pass
    return 0


def _hold_mutex():
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        return k32.CreateMutexW(None, False, MUTEX_NAME)
    except Exception:  # noqa: BLE001
        return None


def main() -> None:
    args = sys.argv[1:]
    if "--cleanup" in args or "--purge" in args:
        sys.exit(cleanup(purge="--purge" in args))
    if "--version" in args:
        from . import __version__
        print(f"{APP_NAME} {__version__}")
        return
    global _MUTEX
    _MUTEX = _hold_mutex()       # プロセス終了まで保持
    from .gui import main as gui_main
    gui_main()
