"""② 二重保存（バックアップ）

整理先に置いたファイルを、外付けドライブ / NAS などのバックアップ先へ同じ構成でコピーして照合する。
バックアップ先が未接続の間は待ち行列（library.db）に残し、接続されたら追いつく。
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from .library import LibraryDB
from .organizer import _copy_verified


@dataclass
class BackupResult:
    target: str
    available: bool = True
    copied: int = 0
    already: int = 0
    vanished: int = 0
    errors: list[str] = field(default_factory=list)
    remaining: int = 0
    bytes: int = 0


def target_available(target: str) -> bool:
    try:
        return Path(target).is_dir()
    except OSError:
        return False


def validate_targets(dest_root: Path, targets: Iterable[str]) -> list[str]:
    """整理先と入れ子になっているバックアップ先は不可（無限コピー防止）"""
    problems = []
    d = os.path.normcase(os.path.abspath(dest_root))
    for t in targets:
        tt = os.path.normcase(os.path.abspath(t))
        if tt == d or tt.startswith(d + os.sep) or d.startswith(tt + os.sep):
            problems.append(t)
    return problems


def enqueue(db: LibraryDB, dest_root: Path, files: Iterable[Path], targets: Iterable[str]) -> int:
    rels = []
    root = Path(dest_root)
    for p in files:
        try:
            rels.append(Path(p).relative_to(root).as_posix())
        except ValueError:
            continue
    return db.enqueue_backup(rels, list(targets))


def run_backup(db: LibraryDB, dest_root: Path, targets: Iterable[str], verify: bool = True,
               cancel: Optional[threading.Event] = None,
               progress: Optional[Callable[[str, int, int], None]] = None) -> list[BackupResult]:
    results = []
    for target in targets:
        res = BackupResult(target)
        results.append(res)
        pending = db.backup_pending(target)
        if not pending:
            continue
        if not target_available(target):
            res.available = False
            res.remaining = len(pending)
            continue
        for i, rel in enumerate(pending, 1):
            if cancel is not None and cancel.is_set():
                break
            src = Path(dest_root) / rel
            dst = Path(target) / rel
            try:
                if not src.exists():
                    res.vanished += 1           # 整理先から削除済み → 待ち行列から外す
                elif dst.exists() and dst.stat().st_size == src.stat().st_size:
                    res.already += 1
                else:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if dst.exists():
                        dst.unlink()            # サイズ違い = 途中で途切れたコピー
                    res.bytes += _copy_verified(src, dst, verify)
                    res.copied += 1
                db.backup_done(rel, target)
            except OSError as e:
                res.errors.append(f"{rel}: {e}")
                if not target_available(target):   # 途中で取り外された
                    res.available = False
                    break
            if progress:
                progress(target, i, len(pending))
        res.remaining = len(db.backup_pending(target))
    return results
