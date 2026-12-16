"""ライブラリ DB（統計・バックアップ待ち行列）

library.db
  media        : 整理先に置いたファイル（統計用）
  backup_queue : バックアップ先へのコピー待ち（未接続のドライブ/NAS は接続時に追いつく）
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional


class LibraryDB:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        with closing(self._conn()) as c, c:
            c.execute("""CREATE TABLE IF NOT EXISTS media (
                dst TEXT PRIMARY KEY, taken TEXT, category TEXT, model TEXT,
                size INTEGER, rating INTEGER, added TEXT)""")
            c.execute("CREATE INDEX IF NOT EXISTS media_taken ON media(taken)")
            c.execute("""CREATE TABLE IF NOT EXISTS backup_queue (
                rel TEXT, target TEXT, queued TEXT, PRIMARY KEY (rel, target))""")

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10)

    # ------------------------------------------------------------------ 統計
    def add_media(self, rows: Iterable[tuple]) -> None:
        """rows: (dst, taken: datetime, category, model, size, rating)"""
        now = datetime.now().isoformat(timespec="seconds")
        data = [(str(d), t.isoformat(timespec="seconds") if t else None, c, m or "", int(s or 0), int(r or 0), now)
                for d, t, c, m, s, r in rows]
        if data:
            with closing(self._conn()) as c, c:
                c.executemany("INSERT OR REPLACE INTO media VALUES (?,?,?,?,?,?,?)", data)

    def remove_missing(self, under: Optional[Path] = None) -> int:
        """存在しなくなったファイルを統計から除く"""
        with closing(self._conn()) as c:
            rows = [r[0] for r in c.execute("SELECT dst FROM media")]
        prefix = str(under) if under else ""
        gone = [d for d in rows if d.startswith(prefix) and not Path(d).exists()]
        if gone:
            with closing(self._conn()) as c, c:
                c.executemany("DELETE FROM media WHERE dst=?", [(d,) for d in gone])
        return len(gone)

    def known_paths(self) -> set[str]:
        with closing(self._conn()) as c:
            return {r[0] for r in c.execute("SELECT dst FROM media")}

    def stats(self, under: Optional[Path] = None) -> dict:
        where, args = "", []
        if under:
            where, args = "WHERE dst LIKE ?", [str(under).rstrip("\\/") + "%"]
        q = lambda sql: c.execute(sql.format(where=where), args).fetchall()  # noqa: E731
        with closing(self._conn()) as c:
            total = q("SELECT COUNT(*), COALESCE(SUM(size),0) FROM media {where}")[0]
            by_month = q("SELECT substr(taken,1,7) m, COUNT(*), SUM(size) FROM media {where} "
                         "GROUP BY m ORDER BY m")
            by_cat = q("SELECT category, COUNT(*), SUM(size) FROM media {where} GROUP BY category "
                       "ORDER BY COUNT(*) DESC")
            by_model = q("SELECT CASE model WHEN '' THEN '不明' ELSE model END mo, COUNT(*), SUM(size) "
                         "FROM media {where} GROUP BY mo ORDER BY COUNT(*) DESC")
            by_rating = q("SELECT rating, COUNT(*) FROM media {where} GROUP BY rating ORDER BY rating")
        return {"count": total[0], "bytes": total[1],
                "by_month": [(m or "不明", n, b or 0) for m, n, b in by_month],
                "by_category": [(k or "不明", n, b or 0) for k, n, b in by_cat],
                "by_model": [(k, n, b or 0) for k, n, b in by_model],
                "by_rating": [(r, n) for r, n in by_rating]}

    # ------------------------------------------------------------------ バックアップ待ち行列
    def enqueue_backup(self, rels: Iterable[str], targets: Iterable[str]) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        rows = [(r, t, now) for r in rels for t in targets]
        if rows:
            with closing(self._conn()) as c, c:
                c.executemany("INSERT OR IGNORE INTO backup_queue VALUES (?,?,?)", rows)
        return len(rows)

    def backup_pending(self, target: Optional[str] = None) -> list[str]:
        with closing(self._conn()) as c:
            if target is None:
                return [r[0] for r in c.execute("SELECT DISTINCT rel FROM backup_queue")]
            return [r[0] for r in c.execute("SELECT rel FROM backup_queue WHERE target=? ORDER BY rel",
                                            (target,))]

    def backup_counts(self) -> dict[str, int]:
        with closing(self._conn()) as c:
            return {t: n for t, n in c.execute("SELECT target, COUNT(*) FROM backup_queue GROUP BY target")}

    def backup_done(self, rel: str, target: str) -> None:
        with closing(self._conn()) as c, c:
            c.execute("DELETE FROM backup_queue WHERE rel=? AND target=?", (rel, target))

    def drop_target(self, target: str) -> None:
        with closing(self._conn()) as c, c:
            c.execute("DELETE FROM backup_queue WHERE target=?", (target,))
