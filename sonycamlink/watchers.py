"""接続検知（省リソース）

* DriveWatcher       : ドライブ文字のビットマスクを比較するだけ（ディスクアクセスなし）
* NetworkChangeWatcher: Windows の NotifyAddrChange で IP 変化を待機（イベント駆動・待機中 CPU 0）
"""
from __future__ import annotations

import string
import sys
import threading
import time
from pathlib import Path
from typing import Callable

IS_WINDOWS = sys.platform == "win32"


def _snapshot() -> set[str]:
    if IS_WINDOWS:
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives() & 0xFFFFFFFF
        return {f"{c}:\\" for i, c in enumerate(string.ascii_uppercase) if mask & (1 << i)}
    roots: set[str] = set()
    for base in (Path("/media"), Path("/run/media"), Path("/Volumes")):
        try:
            for p in base.iterdir():
                roots.add(str(p))
                if p.is_dir() and not p.is_mount():
                    roots.update(str(c) for c in p.iterdir() if c.is_dir())
        except OSError:
            pass
    return roots


class DriveWatcher:
    """poll() を定期的に呼ぶと、前回から増えたドライブのルートを返す"""

    def __init__(self, snapshot: Callable[[], set[str]] = _snapshot):
        self._snapshot = snapshot
        self._known = self._safe()

    def _safe(self) -> set[str]:
        try:
            return self._snapshot()
        except Exception:  # noqa: BLE001
            return set()

    def poll(self) -> list[Path]:
        now = self._safe()
        added = sorted(now - self._known)
        self._known = now
        return [Path(p) for p in added]


class NetworkChangeWatcher(threading.Thread):
    def __init__(self, on_change: Callable[[], None]):
        super().__init__(name="net-watch", daemon=True)
        self.on_change = on_change

    @staticmethod
    def supported() -> bool:
        return IS_WINDOWS

    def run(self) -> None:
        if not IS_WINDOWS:
            return
        import ctypes
        iphlpapi = ctypes.windll.iphlpapi
        iphlpapi.NotifyAddrChange.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        iphlpapi.NotifyAddrChange.restype = ctypes.c_ulong
        while True:
            rc = iphlpapi.NotifyAddrChange(None, None)  # IP アドレス表が変わるまでブロック
            if rc == 0:
                try:
                    self.on_change()
                except Exception:  # noqa: BLE001
                    pass
            else:
                time.sleep(60)  # 失敗時に CPU を使い続けないよう待機
