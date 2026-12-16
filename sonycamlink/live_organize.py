"""受信しながら振り分ける（転送中の逐次整理）

カメラは撮影ごとにファイルを順に送ってくる（RAW → JPEG、MP4 → XML など）。
次の撮影のファイルが届いた時点で前の撮影は揃ったとみなし、その撮影分だけをすぐに振り分ける。
こうすると RAW+JPEG の★・プロテクト共有や、動画と XML を同じフォルダに置く処理を保ったまま、
転送が終わるのを待たずに整理が進む。

Qt に依存しない（テストしやすいように）。GUI はファイル受信ごとに ShotGrouper へ渡し、
揃った撮影を LiveOrganizer へ投入する。
"""
from __future__ import annotations

import os
import queue
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional


def shot_key(p: Path) -> tuple[str, str]:
    """同じ撮影のファイルをまとめるキー（フォルダ + 名前ベース。Sony の動画 XML「C0001M01.XML」は C0001）"""
    stem = p.stem
    if p.suffix.lower() == ".xml" and stem.upper().endswith("M01"):
        stem = stem[:-3]
    return os.path.normcase(str(p.parent)), stem.lower()


class ShotGrouper:
    """受信順に届くファイルを撮影ごとにまとめる。GUI スレッドからだけ使う"""

    def __init__(self) -> None:
        self._key: Optional[tuple[str, str]] = None
        self._files: list[Path] = []

    def add(self, p: Path) -> list[list[Path]]:
        """ファイルを追加し、揃った（＝別の撮影が届いた）撮影のリストを返す"""
        p = Path(p)
        k = shot_key(p)
        done: list[list[Path]] = []
        if self._files and k != self._key:
            done.append(self._files)
            self._files = []
        self._key = k
        if p not in self._files:
            self._files.append(p)
        return done

    def flush(self) -> list[Path]:
        """待っている撮影を取り出す（しばらく何も届かない・カメラが切断したとき）"""
        files, self._files, self._key = self._files, [], None
        return files

    @property
    def pending(self) -> int:
        return len(self._files)


class EventTracker:
    """{event}（撮影間隔でのイベント分け）を、少しずつ届くファイルに対しても一貫して付ける。

    まとめて整理する場合と同じく、撮影時刻の間隔が gap_hours 以内なら同じイベント
    （gap_hours <= 0 なら同じ日を同じイベント）。名前はそのイベントで最初に処理した撮影の時刻。"""

    def __init__(self, gap_hours: float) -> None:
        self.gap_hours = gap_hours
        self._gap = timedelta(hours=gap_hours) if gap_hours > 0 else None
        self._events: list[list] = []      # [開始, 終了, 名前]
        self._lock = threading.Lock()

    def _find(self, t: datetime) -> Optional[list]:
        best, dist = None, None
        for ev in self._events:
            start, end, _name = ev
            if self._gap is None:
                hit = start.date() == t.date()
                d = timedelta(0)
            else:
                hit = start - self._gap <= t <= end + self._gap
                d = timedelta(0) if start <= t <= end else min(abs(t - start), abs(t - end))
            if hit and (dist is None or d < dist):
                best, dist = ev, d
        return best

    def assign(self, times: dict[Path, datetime]) -> dict[Path, str]:
        out: dict[Path, str] = {}
        with self._lock:
            for p, t in sorted(times.items(), key=lambda kv: (kv[1], str(kv[0]))):
                ev = self._find(t)
                if ev is None:
                    ev = [t, t, f"{t:%Y-%m-%d_%H%M}"]
                    self._events.append(ev)
                    if len(self._events) > 500:          # 常駐が長くてもメモリを増やし続けない
                        self._events.sort(key=lambda e: e[1])
                        del self._events[:-250]
                else:
                    ev[0], ev[1] = min(ev[0], t), max(ev[1], t)
                out[p] = ev[2]
        return out


class LiveState:
    """受信しながら整理するときに、撮影をまたいで引き継ぐ情報"""

    def __init__(self) -> None:
        self.events: Optional[EventTracker] = None
        self.picked: dict[tuple[str, str], bool] = {}   # 撮影キー → 選別（★/プロテクト）フォルダ行きか
        self._lock = threading.Lock()

    def tracker(self, gap_hours: float) -> EventTracker:
        with self._lock:
            if self.events is None or self.events.gap_hours != gap_hours:
                self.events = EventTracker(gap_hours)
            return self.events

    def remember_pick(self, key: tuple[str, str], picked: bool) -> bool:
        """同じ撮影の片方が先に選別済みなら、後から届いたもう片方も同じにする"""
        with self._lock:
            picked = picked or self.picked.get(key, False)
            self.picked[key] = picked
            if len(self.picked) > 5000:
                for k in list(self.picked)[:2500]:
                    del self.picked[k]
            return picked


Job = tuple


class LiveOrganizer:
    """撮影ごとの整理を 1 本のバックグラウンドスレッドで順に実行する。
    しばらく仕事がなければスレッドは終了する（待機中に資源を使わない）"""

    IDLE_EXIT_SEC = 30

    def __init__(self, process: Callable[..., None], on_error: Optional[Callable[[Exception], None]] = None):
        self._process = process
        self._on_error = on_error or (lambda e: None)
        self._q: "queue.Queue[Job]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._active = 0          # 投入済みで未完了の件数

    def submit(self, *job) -> None:
        with self._lock:
            self._active += 1
            self._q.put(job)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="live-organizer", daemon=True)
                self._thread.start()

    @property
    def busy(self) -> bool:
        return self._active > 0

    def wait_idle(self, timeout: float = 10.0) -> bool:
        end = threading.Event()
        deadline = timeout
        while self.busy and deadline > 0:
            end.wait(0.05)
            deadline -= 0.05
        return not self.busy

    def _run(self) -> None:
        while True:
            try:
                job = self._q.get(timeout=self.IDLE_EXIT_SEC)
            except queue.Empty:
                with self._lock:
                    if self._q.empty():
                        self._thread = None
                        return
                continue
            try:
                self._process(*job)
            except Exception as e:  # noqa: BLE001 - 1 撮影の失敗で止めない
                self._on_error(e)
            finally:
                with self._lock:
                    self._active -= 1
