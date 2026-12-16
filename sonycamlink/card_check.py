"""③ カードの安全確認：カード内の全ファイルが整理先（とバックアップ先）にそろっているか"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from .backup import target_available
from .history import ImportHistory, file_key
from .organizer import collect_files, same_content


@dataclass
class CardCheckResult:
    total: int = 0
    ok: int = 0
    missing: list[Path] = field(default_factory=list)        # 未取り込み
    mismatch: list[Path] = field(default_factory=list)       # 整理先に無い/内容が違う
    no_backup: list[Path] = field(default_factory=list)      # バックアップに無い
    unavailable_targets: list[str] = field(default_factory=list)
    full: bool = False
    cancelled: bool = False

    @property
    def safe(self) -> bool:
        return (not self.cancelled and self.total > 0 and not self.missing and not self.mismatch
                and not self.no_backup and not self.unavailable_targets)

    def summary(self) -> str:
        if self.cancelled:
            return "照合を中止しました"
        if self.total == 0:
            return "カードに対象ファイルがありません"
        mode = "内容まで完全照合" if self.full else "サイズ照合"
        if self.safe:
            return f"✔ {self.total} 件すべて整理先{'とバックアップ先' if self._had_backup else ''}にあります（{mode}）。" \
                   "このカードはフォーマットして問題ありません。"
        parts = []
        if self.missing:
            parts.append(f"未取り込み {len(self.missing)} 件")
        if self.mismatch:
            parts.append(f"整理先と不一致/欠落 {len(self.mismatch)} 件")
        if self.no_backup:
            parts.append(f"バックアップ未完了 {len(self.no_backup)} 件")
        if self.unavailable_targets:
            parts.append("未接続のバックアップ先: " + ", ".join(self.unavailable_targets))
        return "⚠ フォーマットしないでください — " + " / ".join(parts) + f"（{mode}）"

    _had_backup: bool = False


def check_card(sources: Iterable[Path], history: ImportHistory, dest_root: Path,
               backup_targets: Iterable[str] = (), include_proxies: bool = False, full: bool = False,
               cancel: Optional[threading.Event] = None,
               progress: Optional[Callable[[int, int], None]] = None) -> CardCheckResult:
    res = CardCheckResult(full=full)
    targets = list(backup_targets)
    res._had_backup = bool(targets)
    live_targets = []
    for t in targets:
        (live_targets if target_available(t) else res.unavailable_targets).append(t)
    files = collect_files(sources, include_proxies=include_proxies)
    res.total = len(files)
    keys = {p: file_key(p) for p in files}
    dsts = history.lookup(keys.values())
    for i, p in enumerate(files, 1):
        if cancel is not None and cancel.is_set():
            res.cancelled = True
            break
        dst = dsts.get(keys[p] or "")
        if not dst:
            res.missing.append(p)
        else:
            d = Path(dst)
            try:
                good = d.exists() and d.stat().st_size == p.stat().st_size and (not full or same_content(p, d))
            except OSError:
                good = False
            if not good:
                res.mismatch.append(p)
            else:
                ok = True
                for t in live_targets:
                    try:
                        b = Path(t) / d.relative_to(dest_root)
                        if not (b.exists() and b.stat().st_size == d.stat().st_size):
                            ok = False
                    except (ValueError, OSError):
                        ok = False
                if ok:
                    res.ok += 1
                else:
                    res.no_backup.append(p)
        if progress:
            progress(i, res.total)
    return res
