"""取り込み履歴（SQLite）

カードを挿すたびに全ファイルをハッシュ比較すると重いため、
「名前 + サイズ + 更新日時」をキーに取り込み済みかを stat だけで判定する。
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Iterable


def file_key(p: Path) -> str | None:
    try:
        st = p.stat()
    except OSError:
        return None
    # FAT/exFAT の更新日時は 2 秒単位なので秒に丸める
    return f"{p.name.lower()}|{st.st_size}|{int(st.st_mtime)}"


class ImportHistory:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        with closing(self._conn()) as c, c:
            c.execute("CREATE TABLE IF NOT EXISTS imported (key TEXT PRIMARY KEY, dst TEXT, at TEXT)")

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10)

    def split_new(self, files: Iterable[Path]) -> tuple[list[Path], int]:
        """(未取り込みファイル, 取り込み済みとして除外した件数)"""
        files = list(files)
        keyed = [(p, file_key(p)) for p in files]
        keys = [k for _, k in keyed if k]
        known: set[str] = set()
        with closing(self._conn()) as c:
            for i in range(0, len(keys), 500):
                chunk = keys[i:i + 500]
                q = f"SELECT key FROM imported WHERE key IN ({','.join('?' * len(chunk))})"
                known.update(r[0] for r in c.execute(q, chunk))
        new = [p for p, k in keyed if not k or k not in known]
        return new, len(files) - len(new)

    def add(self, pairs: Iterable[tuple[str, str]]) -> None:
        """pairs: (key, dst)"""
        now = datetime.now().isoformat(timespec="seconds")
        rows = [(k, d, now) for k, d in pairs if k]
        if not rows:
            return
        with closing(self._conn()) as c, c:
            c.executemany("INSERT OR REPLACE INTO imported VALUES (?,?,?)", rows)

    def lookup(self, keys: Iterable[str]) -> dict[str, str]:
        """key -> 取り込み先パス"""
        keys = [k for k in keys if k]
        out: dict[str, str] = {}
        with closing(self._conn()) as c:
            for i in range(0, len(keys), 500):
                chunk = keys[i:i + 500]
                q = f"SELECT key, dst FROM imported WHERE key IN ({','.join('?' * len(chunk))})"
                out.update({k: d for k, d in c.execute(q, chunk)})
        return out

    def count(self) -> int:
        with closing(self._conn()) as c:
            return c.execute("SELECT COUNT(*) FROM imported").fetchone()[0]

    def clear(self) -> None:
        with closing(self._conn()) as c, c:
            c.execute("DELETE FROM imported")
        with closing(self._conn()) as c:
            c.execute("VACUUM")
