"""転送後ファイルの整理（撮影日別・種類別フォルダへのコピー/移動、リネーム、重複スキップ）

追加ルール:
  * 時刻補正: カメラの時計ずれ（分単位のずらし）/ 撮影地の時差を PC の時刻に揃える
  * イベント分割: 撮影間隔が N 時間以上空いたら別イベント（{event}）
  * 選別: ★N 以上・プロテクト付きを専用フォルダへ
  * プロキシ動画（M4ROOT/SUB）の取り込み可否
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional

from .metadata import (
    HEIF_EXTS, JPEG_EXTS, MOVIE_EXTS, TIFF_EXTS, MediaInfo, is_protected, read_media_info,
)

RAW_EXTS = {".arw", ".dng", ".srf", ".sr2"}
CATEGORY_EXTS = {
    "RAW": RAW_EXTS,
    "JPEG": JPEG_EXTS,
    "HEIF": HEIF_EXTS,
    "MOVIE": MOVIE_EXTS | {".mxf"},
    "TIFF": TIFF_EXTS - RAW_EXTS,
}
SIDECAR_EXTS = {".xml", ".xmp"}
MEDIA_EXTS = set().union(*CATEGORY_EXTS.values())
# カード内で取り込み対象外とするフォルダ（サムネイル・管理データ）
SKIP_DIR_NAMES = {"thmbnl", "general", "avf_info", "$recycle.bin", "system volume information"}
TEMP_SUFFIX = ".sclpart"

FOLDER_PRESETS = [
    "{YYYY}/{YYYY}-{MM}-{DD}",
    "{YYYY}/{MM}/{DD}",
    "{YYYY}-{MM}-{DD}",
    "{YYYY}/{YYYY}{MM}{DD}",
    "{YYYY}/{YYYY}-{MM}-{DD}{_label}",
    "{YYYY}/{event}{_label}",
    "{camera}/{YYYY}-{MM}-{DD}",
    "{model}/{YYYY}-{MM}-{DD}",
]
RENAME_PRESETS = [
    "",  # 元のファイル名のまま
    "{YYYY}{MM}{DD}_{hh}{mm}{ss}_{name}",
    "{YYYY}-{MM}-{DD}_{name}",
    "{model}_{YYYY}{MM}{DD}_{name}",
    "{camera}_{YYYY}{MM}{DD}_{name}",
]
TOKENS_HELP = ("{YYYY} {YY} {MM} {DD} {hh} {mm} {ss} {name}(元の名前) {model}(機種) {camera}(カメラ名) "
               "{type}(RAW/JPEG…) {event}(イベント) {label}/{_label}(イベント名) {rating}(★)")


def is_proxy(path: Path) -> bool:
    """XAVC のプロキシ動画（PRIVATE/M4ROOT/SUB/C0001S03.MP4）"""
    return path.parent.name.upper() == "SUB" and path.parent.parent.name.upper() == "M4ROOT"


def category_of(path: Path) -> str:
    if is_proxy(path) and path.suffix.lower() in MOVIE_EXTS:
        return "PROXY"
    ext = path.suffix.lower()
    for cat, exts in CATEGORY_EXTS.items():
        if ext in exts:
            return cat
    return "OTHER"


@dataclass
class OrganizeOptions:
    dest_root: Path
    folder_pattern: str = FOLDER_PRESETS[0]
    rename_pattern: str = ""
    separate_by_type: bool = True
    move: bool = False                 # False=コピー / True=移動
    verify_copy: bool = True           # コピー後にサイズ+ハッシュを照合
    type_folder_names: dict = field(default_factory=lambda: {
        "RAW": "RAW", "JPEG": "JPEG", "HEIF": "HEIF", "MOVIE": "MOVIE", "PROXY": "PROXY",
        "TIFF": "TIFF", "OTHER": "OTHER"})
    # --- 時刻
    time_shift_minutes: int = 0        # カメラの時計ずれ補正（+で進める）
    normalize_timezone: bool = False   # 撮影地の時差 (OffsetTimeOriginal) を PC の時刻に換算
    # --- イベント
    event_gap_hours: float = 4.0       # {event}: この時間以上空いたら別イベント
    label: str = ""                    # {label} / {_label}
    # --- 選別
    pick_min_rating: int = 0           # 0=無効。★N 以上を pick_folder へ
    pick_protected: bool = False       # プロテクト付きも pick_folder へ
    pick_folder: str = "PICK"
    # --- その他
    include_proxies: bool = False
    camera_of: Optional[Callable[[Path], str]] = None   # {camera} の解決（FTP アカウント名など）
    # 受信しながら少しずつ整理するときに撮影をまたいで引き継ぐ状態（live_organize.LiveState）。
    # None ならこれまでどおり、渡されたファイルだけでイベント分け・選別を判断する
    live: Optional[object] = None


@dataclass
class PlanItem:
    src: Path
    dst: Path
    taken: Optional[datetime]
    date_source: str
    action: str          # "copy" | "move" | "skip"
    reason: str = ""
    category: str = ""
    done: bool = False
    error: str = ""
    info: Optional[MediaInfo] = None
    picked: bool = False
    # 移動指定で、整理先に同じ内容のファイルが既にある → 元（受信フォルダ側）を削除して残さない
    drop_source: bool = False


_ILLEGAL = re.compile(r'[<>:"|?*\x00-\x1f]')


_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
             *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}
NAME_MAX = 120   # 1 つのフォルダ名・ファイル名の長さの上限（撮影データの機種名などが異常に長い場合）


def _sanitize(s: str) -> str:
    """フォルダ名・ファイル名 1 つ分として安全な文字列にする。
    機種名などは写真ファイルの中の値なので、区切り文字（/ \\）や .. で整理先の外に出られないようにする"""
    s = _ILLEGAL.sub("_", s).replace("/", "_").replace("\\", "_").strip().rstrip(". ")
    s = s[:NAME_MAX].rstrip(". ")
    if s.split(".")[0].strip().upper() in _RESERVED:   # Windows の予約名（CON.jpg なども不可）
        s = "_" + s
    return s or "_"


def _expand(pattern: str, info: MediaInfo, src: Path, category: str, extra: Optional[dict] = None) -> str:
    t = info.taken
    extra = extra or {}
    label = _ILLEGAL.sub("_", str(extra.get("label", ""))).replace("/", "_").replace("\\", "_").strip()
    values = {
        "YYYY": f"{t.year:04d}", "YY": f"{t.year % 100:02d}", "MM": f"{t.month:02d}",
        "DD": f"{t.day:02d}", "hh": f"{t.hour:02d}", "mm": f"{t.minute:02d}", "ss": f"{t.second:02d}",
        "name": src.stem, "model": info.model or "UnknownCamera", "type": category,
        "camera": extra.get("camera") or info.model or "UnknownCamera",
        "event": extra.get("event") or f"{t:%Y-%m-%d}",
        "label": label, "_label": f"_{label}" if label else "",
        "rating": str(max(info.rating, 0)),
    }

    def repl(m: re.Match) -> str:
        return values.get(m.group(1), m.group(0))

    return re.sub(r"\{(\w+)\}", repl, pattern)


def _rel_folder(pattern: str, info: MediaInfo, src: Path, category: str, extra: Optional[dict] = None) -> Path:
    expanded = _expand(pattern, info, src, category, extra)
    parts = [p for p in re.split(r"[\\/]+", expanded) if p and p not in (".", "..")]
    return Path(*[_sanitize(p) for p in parts]) if parts else Path()


def adjusted_info(info: MediaInfo, opts: OrganizeOptions) -> MediaInfo:
    """時差換算・時計ずれ補正を適用した撮影情報"""
    t = info.taken
    if opts.normalize_timezone:
        off = info.utc_offset()
        if off is not None:
            t = t.replace(tzinfo=timezone(off)).astimezone().replace(tzinfo=None)
    if opts.time_shift_minutes:
        t += timedelta(minutes=opts.time_shift_minutes)
    return info if t == info.taken else replace(info, taken=t)


def file_hash(path: Path, chunk: int = 4 * 1024 * 1024) -> str:
    h = hashlib.blake2b(digest_size=20)
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def same_content(a: Path, b: Path) -> bool:
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
        return file_hash(a) == file_hash(b)
    except OSError:
        return False


def collect_files(sources: Iterable[Path | str], include_proxies: bool = False) -> list[Path]:
    """フォルダ/ファイルから対象メディアとサイドカーを再帰的に集める"""
    out: list[Path] = []
    seen: set[str] = set()
    for src in sources:
        src = Path(src)
        if src.is_file():
            cand = [src]
        elif src.is_dir():
            cand = []
            for root, dirs, files in os.walk(src):
                dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIR_NAMES and not d.startswith(".")]
                cand.extend(Path(root) / f for f in files)
        else:
            continue
        for p in cand:
            ext = p.suffix.lower()
            if p.name.endswith(TEMP_SUFFIX) or p.name.startswith("."):
                continue
            if not include_proxies and is_proxy(p):
                continue
            if ext in MEDIA_EXTS or ext in SIDECAR_EXTS:
                key = os.path.normcase(str(p.resolve()))
                if key not in seen:
                    seen.add(key)
                    out.append(p)
    out.sort(key=lambda p: str(p).lower())
    return out


def _find_primary(sidecar: Path, by_dir_stem: dict[tuple[str, str], list[Path]]) -> Optional[Path]:
    d = os.path.normcase(str(sidecar.parent))
    stem = sidecar.stem
    if sidecar.suffix.lower() == ".xml" and stem.upper().endswith("M01"):
        stem = stem[:-3]
    for p in by_dir_stem.get((d, stem.lower()), []):
        if p.suffix.lower() in MEDIA_EXTS:
            return p
    return None


def _assign_events(times: dict[Path, datetime], gap_hours: float) -> dict[Path, str]:
    """撮影時刻順に並べ、間隔が gap_hours 以上空いたら新しいイベントにする"""
    events: dict[Path, str] = {}
    gap = timedelta(hours=gap_hours) if gap_hours > 0 else None
    prev: Optional[datetime] = None
    name = ""
    for p, t in sorted(times.items(), key=lambda kv: (kv[1], str(kv[0]))):
        new = prev is None or (t - prev > gap if gap else t.date() != prev.date())
        if new:
            name = f"{t:%Y-%m-%d_%H%M}"
        events[p] = name
        prev = t
    return events


def build_plan(files: Iterable[Path], opts: OrganizeOptions,
               info_cache: Optional[dict] = None) -> list[PlanItem]:
    files = list(files)
    info_cache = {} if info_cache is None else info_cache
    by_dir_stem: dict[tuple[str, str], list[Path]] = {}
    for p in files:
        by_dir_stem.setdefault((os.path.normcase(str(p.parent)), p.stem.lower()), []).append(p)

    planned: set[str] = set()
    plan: list[PlanItem] = []
    primary_dst: dict[Path, Path] = {}
    dest_root = Path(opts.dest_root)

    def info_for(p: Path) -> MediaInfo:
        if p not in info_cache:
            info_cache[p] = adjusted_info(read_media_info(p), opts)
        return info_cache[p]

    def unique_dst(src: Path, dst: Path) -> tuple[Path, str, str]:
        """衝突を解決して (dst, action, reason) を返す"""
        action = "move" if opts.move else "copy"
        cand = dst
        n = 1
        while True:
            key = os.path.normcase(str(cand))
            if key in planned:
                pass
            elif cand.exists():
                if same_content(src, cand):
                    return cand, "skip", "同一ファイルが既に存在"
            else:
                return cand, action, ""
            cand = dst.with_name(f"{dst.stem}_{n}{dst.suffix}")
            n += 1

    primaries = [p for p in files if p.suffix.lower() not in SIDECAR_EXTS]
    sidecars = [p for p in files if p.suffix.lower() in SIDECAR_EXTS]
    patterns = opts.folder_pattern + opts.rename_pattern
    events: dict[Path, str] = {}
    if "{event}" in patterns:
        times = {p: info_for(p).taken for p in primaries}
        if opts.live is not None:
            events = opts.live.tracker(opts.event_gap_hours).assign(times)
        else:
            events = _assign_events(times, opts.event_gap_hours)

    # RAW+JPEG 等の同名グループで★・プロテクトを共有（どちらか一方にしか記録されない場合に備える）
    group_pick: dict[tuple[str, str], bool] = {}
    if opts.pick_min_rating > 0 or opts.pick_protected:
        for key, members in by_dir_stem.items():
            infos = [info_for(m) for m in members if m.suffix.lower() not in SIDECAR_EXTS]
            group_pick[key] = any(
                (opts.pick_min_rating > 0 and i.rating >= opts.pick_min_rating) or
                (opts.pick_protected and i.protected) for i in infos)
            if opts.live is not None:
                group_pick[key] = opts.live.remember_pick(key, group_pick[key])

    def extra_for(p: Path) -> dict:
        return {"camera": opts.camera_of(p) if opts.camera_of else "", "event": events.get(p, ""),
                "label": opts.label}

    def folder_for(p: Path, info: MediaInfo, cat: str) -> tuple[Path, bool]:
        folder = dest_root / _rel_folder(opts.folder_pattern, info, p, cat, extra_for(p))
        picked = group_pick.get((os.path.normcase(str(p.parent)), p.stem.lower()), False)
        if picked:
            folder = folder / _sanitize(opts.pick_folder or "PICK")
        if opts.separate_by_type:
            folder = folder / opts.type_folder_names.get(cat, cat)
        return folder, picked

    # 1) メディア本体
    for src in primaries:
        info = info_for(src)
        cat = category_of(src)
        folder, picked = folder_for(src, info, cat)
        name = src.name
        if opts.rename_pattern.strip():
            name = _sanitize(_expand(opts.rename_pattern, info, src, cat, extra_for(src))) + src.suffix.upper()
        dst, action, reason = unique_dst(src, folder / name)
        planned.add(os.path.normcase(str(dst)))
        primary_dst[src] = dst
        plan.append(PlanItem(src, dst, info.taken, info.source, action, reason, cat, info=info, picked=picked,
                             drop_source=opts.move and action == "skip"))

    # 2) サイドカー（XML/XMP）は本体と同じフォルダ・同じ名前ベースで
    for src in sidecars:
        primary = _find_primary(src, by_dir_stem)
        is_sony_xml = src.suffix.lower() == ".xml" and src.stem.upper().endswith("M01")
        picked = False
        if primary is not None and primary in primary_dst:
            pdst = primary_dst[primary]
            info = info_for(primary)
            base = pdst.stem
        else:
            if src.suffix.lower() == ".xml" and not is_sony_xml:
                continue  # 無関係な XML は扱わない
            info = info_for(src)
            cat = "MOVIE" if is_sony_xml else "OTHER"
            pseudo = src.with_name((src.stem[:-3] if is_sony_xml else src.stem) + ".MP4")
            folder, picked = folder_for(pseudo, info, cat)
            base = pseudo.stem
            if opts.rename_pattern.strip():
                base = _sanitize(_expand(opts.rename_pattern, info, pseudo, cat, extra_for(pseudo)))
            pdst = folder / (base + ".MP4")
        name = base + ("M01.XML" if is_sony_xml else src.suffix.lower())
        dst, action, reason = unique_dst(src, pdst.parent / name)
        planned.add(os.path.normcase(str(dst)))
        plan.append(PlanItem(src, dst, info.taken, info.source, action, reason, "SIDECAR", info=info,
                             picked=picked, drop_source=opts.move and action == "skip"))
    return plan


ProgressCB = Callable[[int, int, PlanItem], None]


def _copy_verified(src: Path, dst: Path, verify: bool) -> int:
    """一時ファイルへコピー→照合→確定。読み取り専用属性は引き継がない（整理先は編集可能に）"""
    size = src.stat().st_size
    tmp = dst.with_name(dst.name + TEMP_SUFFIX)
    try:
        shutil.copyfile(src, tmp)
        st = src.stat()
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        if verify and not same_content(src, tmp):
            raise IOError("コピー後の照合に失敗しました")
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return size


def _rename_no_overwrite(src: Path, dst: Path) -> bool:
    """同じドライブ内の移動は名前の付け替えだけで済ませる（データを読み書きしないので速く、受信中の転送も妨げない）。
    既存ファイルは上書きしない。別ドライブ・非対応のファイルシステムでは False（呼び出し側でコピー）"""
    try:
        if src.stat().st_dev != dst.parent.stat().st_dev:
            return False
        if os.name == "nt":
            os.rename(src, dst)          # Windows は移動先が存在すると失敗する（上書きしない）
        else:
            os.link(src, dst)            # 移動先が存在すると失敗する（rename は黙って上書きするため使わない）
            os.unlink(src)
        return True
    except FileExistsError:
        raise
    except OSError:
        return False


def execute_plan(plan: list[PlanItem], verify_copy: bool = True,
                 progress: Optional[ProgressCB] = None,
                 cancel: Optional[threading.Event] = None) -> dict:
    stats = {"copied": 0, "moved": 0, "skipped": 0, "errors": 0, "bytes": 0, "kept_protected": 0,
             "removed_dup": 0}

    def drop_duplicate(item: PlanItem) -> None:
        """整理先に同じ内容がある元ファイルを削除する（移動指定のときだけ）。
        削除の直前にもう一度内容を照合し、カメラでプロテクトしたファイルは消さない"""
        if not item.drop_source or not item.src.exists():
            return
        if is_protected(item.src):
            item.reason = "同一ファイルが既に存在（プロテクトのため元ファイルを残しました）"
            stats["kept_protected"] += 1
        elif same_content(item.src, item.dst):
            item.src.unlink()
            item.reason = "同一ファイルが既に存在するため、元ファイルを削除しました"
            stats["removed_dup"] += 1
        else:
            raise FileExistsError(f"出力先の内容が変わったため元ファイルを残しました: {item.dst}")

    total = len(plan)
    for i, item in enumerate(plan, 1):
        if cancel is not None and cancel.is_set():
            break
        try:
            if item.action == "skip":
                stats["skipped"] += 1
                drop_duplicate(item)
            else:
                item.dst.parent.mkdir(parents=True, exist_ok=True)
                if item.dst.exists():  # 計画後に別プロセスが作成した場合
                    if same_content(item.src, item.dst):
                        item.drop_source = item.action == "move"
                        item.action, item.reason = "skip", "同一ファイルが既に存在"
                        stats["skipped"] += 1
                        drop_duplicate(item)
                        item.done = True
                        if progress:
                            progress(i, total, item)
                        continue
                    raise FileExistsError(f"出力先に別内容のファイルがあります: {item.dst}")
                size = item.src.stat().st_size
                if item.action == "move" and not is_protected(item.src) and _rename_no_overwrite(item.src, item.dst):
                    stats["bytes"] += size
                    stats["moved"] += 1
                    item.done = True
                    if progress:
                        progress(i, total, item)
                    continue
                stats["bytes"] += _copy_verified(item.src, item.dst, verify_copy)
                if item.action == "move":
                    if is_protected(item.src):
                        # カメラでプロテクトしたファイルは移動指定でも元を消さない
                        item.reason = "プロテクトのため元ファイルを残しました"
                        stats["kept_protected"] += 1
                    else:
                        item.src.unlink()
                    stats["moved"] += 1
                else:
                    stats["copied"] += 1
            item.done = True
        except Exception as e:  # noqa: BLE001 - 1ファイルの失敗で全体を止めない
            item.error = str(e)
            stats["errors"] += 1
        if progress:
            progress(i, total, item)
    return stats


def remove_empty_dirs(root: Path) -> int:
    """移動後に空になったフォルダを削除（root 自体は残す）"""
    removed = 0
    for d, _dirs, _files in sorted(os.walk(root), key=lambda x: -len(x[0])):
        p = Path(d)
        if p == Path(root):
            continue
        try:
            p.rmdir()
            removed += 1
        except OSError:
            pass
    return removed
