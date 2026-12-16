"""撮影情報の抽出（外部ライブラリ不要・必要な部分だけ読む）

対応形式:
  * JPEG (.JPG)            : APP1 Exif / APP1 XMP
  * RAW  (.ARW / .DNG)     : TIFF 構造の Exif（IFD0 の XMP パケット含む）
  * HEIF (.HIF / .HEIC)    : ISOBMFF 内の Exif / XMP アイテム
  * 動画 (.MP4 / .MOV)     : Sony サイドカー XML (C0001M01.XML) → moov/mvhd
取得できない場合はファイルの更新日時にフォールバックする。

取得項目: 撮影日時 / 時差 (OffsetTimeOriginal) / 機種 / レーティング / プロテクト
埋め込みプレビュー JPEG の取り出し（サムネイル・共有用）にも対応。
"""
from __future__ import annotations

import io
import os
import re
import stat
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, Optional

TIFF_EXTS = {".arw", ".dng", ".tif", ".tiff", ".srf", ".sr2"}
JPEG_EXTS = {".jpg", ".jpeg"}
HEIF_EXTS = {".hif", ".heic", ".heif"}
MOVIE_EXTS = {".mp4", ".mov", ".m4v"}

TAG_MAKE = 0x010F
TAG_MODEL = 0x0110
TAG_DATETIME = 0x0132
TAG_XMP = 0x02BC
TAG_RATING = 0x4746
TAG_EXIF_IFD = 0x8769
TAG_SUB_IFDS = 0x014A
TAG_DATETIME_ORIGINAL = 0x9003
TAG_OFFSET_TIME_ORIGINAL = 0x9011
TAG_JPEG_OFFSET = 0x0201
TAG_JPEG_LENGTH = 0x0202

_MAX_SCAN = 512 * 1024 * 1024  # 異常なオフセットで無限に読まないための上限
_XMP_RATING_RE = re.compile(rb'xmp:Rating(?:="|>)\s*(-?\d)')
_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


@dataclass
class MediaInfo:
    taken: datetime          # 撮影日時（カメラの時計の現地時刻 / naive）
    source: str              # "exif" | "xml" | "mvhd" | "mtime"
    model: str = ""          # 例: "ILCE-7M5"
    offset: str = ""         # 撮影時の UTC との時差 例: "+09:00"（不明なら空）
    rating: int = 0          # 0〜5（-1 = リジェクト）
    protected: bool = False  # カメラでプロテクト（読み取り専用属性）

    def utc_offset(self) -> Optional[timedelta]:
        m = _OFFSET_RE.match(self.offset or "")
        if not m:
            return None
        sign = -1 if m.group(1) == "-" else 1
        return sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))


@dataclass
class _Exif:
    dt: Optional[datetime] = None
    model: str = ""
    offset: str = ""
    rating: Optional[int] = None


# --------------------------------------------------------------------------- 共通
def _parse_exif_datetime(raw: bytes) -> Optional[datetime]:
    s = raw.split(b"\x00", 1)[0].decode("ascii", "ignore").strip()
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _ascii(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("ascii", "ignore").strip()


def _xmp_rating(data: bytes) -> Optional[int]:
    m = _XMP_RATING_RE.search(data)
    if not m:
        return None
    try:
        return max(-1, min(5, int(m.group(1))))
    except ValueError:
        return None


def is_protected(path: Path) -> bool:
    """カメラのプロテクトは FAT/exFAT の読み取り専用属性として記録される"""
    try:
        st = path.stat()
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", None)
    if attrs is not None:  # Windows
        return bool(attrs & 0x1)
    return not (st.st_mode & stat.S_IWUSR)


# --------------------------------------------------------------------------- TIFF / Exif
class _TiffReader:
    """ファイル/バイト列上の TIFF 構造を読む。offset は base からの相対値。"""

    TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8, 13: 4}

    def __init__(self, f: BinaryIO, base: int = 0):
        self.f = f
        self.base = base
        f.seek(base)
        hdr = f.read(8)
        if len(hdr) < 8 or hdr[:2] not in (b"II", b"MM"):
            raise ValueError("not a TIFF header")
        self.e = "<" if hdr[:2] == b"II" else ">"
        magic, self.ifd0 = struct.unpack(self.e + "HI", hdr[2:8])
        if magic not in (42, 0x4F52, 0x5352, 0x55):
            raise ValueError("bad TIFF magic")

    def read_ifd_next(self, offset: int) -> tuple[dict[int, tuple[int, int, bytes]], int]:
        """(tag -> (type, count, value_or_offset_bytes), 次の IFD のオフセット)"""
        if offset <= 0 or offset > _MAX_SCAN:
            return {}, 0
        self.f.seek(self.base + offset)
        raw = self.f.read(2)
        if len(raw) < 2:
            return {}, 0
        (n,) = struct.unpack(self.e + "H", raw)
        if n > 1000:
            return {}, 0
        data = self.f.read(12 * n)
        entries = {}
        for i in range(len(data) // 12):
            tag, typ, cnt = struct.unpack(self.e + "HHI", data[i * 12:i * 12 + 8])
            entries[tag] = (typ, cnt, data[i * 12 + 8:i * 12 + 12])
        nxt = self.f.read(4)
        nxt_off = struct.unpack(self.e + "I", nxt)[0] if len(nxt) == 4 else 0
        return entries, nxt_off

    def read_ifd(self, offset: int) -> dict[int, tuple[int, int, bytes]]:
        return self.read_ifd_next(offset)[0]

    def value_bytes(self, entry: tuple[int, int, bytes], limit: int = 4096) -> bytes:
        typ, cnt, val = entry
        size = self.TYPE_SIZES.get(typ, 1) * cnt
        if size <= 4:
            return val[:size]
        if size > limit:
            return b""
        (off,) = struct.unpack(self.e + "I", val)
        self.f.seek(self.base + off)
        return self.f.read(size)

    def long_value(self, entry: tuple[int, int, bytes]) -> int:
        typ, _cnt, val = entry
        if typ == 3:
            return struct.unpack(self.e + "H", val[:2])[0]
        return struct.unpack(self.e + "I", val)[0]

    def long_values(self, entry: tuple[int, int, bytes]) -> list[int]:
        typ, cnt, _val = entry
        raw = self.value_bytes(entry)
        fmt = "H" if typ == 3 else "I"
        size = 2 if typ == 3 else 4
        return [struct.unpack(self.e + fmt, raw[i * size:(i + 1) * size])[0]
                for i in range(min(cnt, len(raw) // size))]


def _exif_from_tiff(f: BinaryIO, base: int = 0) -> _Exif:
    t = _TiffReader(f, base)
    ifd0 = t.read_ifd(t.ifd0)
    out = _Exif()
    if TAG_MODEL in ifd0:
        out.model = _ascii(t.value_bytes(ifd0[TAG_MODEL]))
    if TAG_RATING in ifd0:
        out.rating = t.long_value(ifd0[TAG_RATING])
    elif TAG_XMP in ifd0:
        out.rating = _xmp_rating(t.value_bytes(ifd0[TAG_XMP], limit=256 * 1024))
    if TAG_EXIF_IFD in ifd0:
        exif = t.read_ifd(t.long_value(ifd0[TAG_EXIF_IFD]))
        if TAG_DATETIME_ORIGINAL in exif:
            out.dt = _parse_exif_datetime(t.value_bytes(exif[TAG_DATETIME_ORIGINAL]))
        if TAG_OFFSET_TIME_ORIGINAL in exif:
            out.offset = _ascii(t.value_bytes(exif[TAG_OFFSET_TIME_ORIGINAL]))
    if out.dt is None and TAG_DATETIME in ifd0:
        out.dt = _parse_exif_datetime(t.value_bytes(ifd0[TAG_DATETIME]))
    return out


def _tiff_jpeg_candidates(f: BinaryIO, base: int = 0) -> list[tuple[int, int]]:
    """TIFF 内の埋め込み JPEG (絶対オフセット, 長さ) を列挙（IFD チェーン + SubIFD）"""
    t = _TiffReader(f, base)
    found: list[tuple[int, int]] = []
    queue, seen = [t.ifd0], set()
    while queue and len(seen) < 16:
        off = queue.pop(0)
        if off in seen or off <= 0:
            continue
        seen.add(off)
        ifd, nxt = t.read_ifd_next(off)
        if TAG_JPEG_OFFSET in ifd and TAG_JPEG_LENGTH in ifd:
            jo, jl = t.long_value(ifd[TAG_JPEG_OFFSET]), t.long_value(ifd[TAG_JPEG_LENGTH])
            if jo > 0 and 0 < jl < 64 * 1024 * 1024:
                found.append((base + jo, jl))
        if TAG_SUB_IFDS in ifd:
            queue.extend(t.long_values(ifd[TAG_SUB_IFDS]))
        if nxt:
            queue.append(nxt)
    return found


# --------------------------------------------------------------------------- JPEG
_XMP_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"


def _jpeg_segments(f: BinaryIO):
    """(marker, payload_start, payload_len) を SOS まで列挙"""
    f.seek(0)
    if f.read(2) != b"\xff\xd8":
        return
    while True:
        marker = f.read(2)
        if len(marker) < 2 or marker[0] != 0xFF:
            return
        if marker[1] in (0xD9, 0xDA):  # EOI / SOS
            return
        if 0xD0 <= marker[1] <= 0xD7 or marker[1] == 0x01:
            continue
        raw = f.read(2)
        if len(raw) < 2:
            return
        (seglen,) = struct.unpack(">H", raw)
        start = f.tell()
        yield marker[1], start, seglen - 2
        f.seek(start + seglen - 2)


def _exif_from_jpeg(f: BinaryIO) -> _Exif:
    out = _Exif()
    exif_base = None
    xmp_rating = None
    for m, start, ln in list(_jpeg_segments(f)):
        if m != 0xE1:
            continue
        f.seek(start)
        head = f.read(min(ln, 32))
        if head.startswith(b"Exif\x00\x00") and exif_base is None:
            exif_base = start + 6
        elif head.startswith(_XMP_HEADER[:29]):
            f.seek(start)
            xmp_rating = _xmp_rating(f.read(ln))
    if exif_base is not None:
        out = _exif_from_tiff(f, exif_base)
    if out.rating is None:
        out.rating = xmp_rating
    return out


def _jpeg_thumbnail(f: BinaryIO) -> Optional[tuple[int, int]]:
    for m, start, _ln in list(_jpeg_segments(f)):
        if m == 0xE1:
            f.seek(start)
            if f.read(6) == b"Exif\x00\x00":
                cands = _tiff_jpeg_candidates(f, start + 6)
                if cands:
                    return min(cands, key=lambda c: c[1])
    return None


# --------------------------------------------------------------------------- ISOBMFF 共通
def _iter_boxes(f: BinaryIO, start: int, end: int):
    """(type, payload_start, box_end) を列挙"""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            return
        size, typ = struct.unpack(">I4s", hdr)
        hlen = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            hlen = 16
        elif size == 0:
            size = end - pos
        if size < hlen:
            return
        yield typ.decode("latin-1"), pos + hlen, min(pos + size, end)
        pos += size


def _file_size(f: BinaryIO) -> int:
    cur = f.tell()
    f.seek(0, os.SEEK_END)
    n = f.tell()
    f.seek(cur)
    return n


def _read_uint(f: BinaryIO, n: int) -> int:
    if n == 0:
        return 0
    return int.from_bytes(f.read(n), "big")


def _read_cstr(f: BinaryIO, end: int) -> bytes:
    out = bytearray()
    while f.tell() < end:
        c = f.read(1)
        if not c or c == b"\x00":
            break
        out += c
    return bytes(out)


# --------------------------------------------------------------------------- HEIF
def _heif_items(f: BinaryIO) -> dict[str, list[bytes]]:
    """Exif / XMP アイテムのデータを返す {"Exif": [...], "xmp": [...]}"""
    size = _file_size(f)
    meta = next(((s, e) for t, s, e in _iter_boxes(f, 0, size) if t == "meta"), None)
    if not meta:
        return {}
    m_start = meta[0] + 4  # FullBox: version+flags
    kinds: dict[int, str] = {}
    locations: dict[int, list[tuple[int, int, int]]] = {}
    idat_start = None
    for typ, s, e in _iter_boxes(f, m_start, meta[1]):
        if typ == "iinf":
            f.seek(s)
            ver = f.read(4)[0]
            f.read(2 if ver == 0 else 4)  # entry_count
            for t2, s2, e2 in _iter_boxes(f, f.tell(), e):
                if t2 != "infe":
                    continue
                f.seek(s2)
                iv = f.read(4)[0]
                if iv < 2:
                    continue
                item_id = _read_uint(f, 2 if iv == 2 else 4)
                f.read(2)  # protection index
                itype = f.read(4)
                if itype == b"Exif":
                    kinds[item_id] = "Exif"
                elif itype == b"mime":
                    _read_cstr(f, e2)                    # item_name
                    if b"rdf+xml" in _read_cstr(f, e2):  # content_type
                        kinds[item_id] = "xmp"
        elif typ == "iloc":
            f.seek(s)
            ver = f.read(4)[0]
            b1, b2 = f.read(2)
            off_sz, len_sz, base_sz = b1 >> 4, b1 & 0xF, b2 >> 4
            idx_sz = (b2 & 0xF) if ver in (1, 2) else 0
            count = _read_uint(f, 2 if ver < 2 else 4)
            for _ in range(min(count, 10000)):
                item_id = _read_uint(f, 2 if ver < 2 else 4)
                method = (_read_uint(f, 2) & 0xF) if ver in (1, 2) else 0
                f.read(2)  # data_reference_index
                base = _read_uint(f, base_sz)
                extents = []
                for _ in range(min(_read_uint(f, 2), 1000)):
                    _read_uint(f, idx_sz)
                    eo, el = _read_uint(f, off_sz), _read_uint(f, len_sz)
                    extents.append((method, base + eo, el))
                locations[item_id] = extents
        elif typ == "idat":
            idat_start = s
    out: dict[str, list[bytes]] = {}
    for item_id, kind in kinds.items():
        ext = locations.get(item_id)
        if not ext:
            continue
        method, off, length = ext[0]
        if method == 1 and idat_start is not None:
            off += idat_start
        f.seek(off)
        out.setdefault(kind, []).append(f.read(min(length or 65536, 1024 * 1024)))
    return out


def _exif_from_heif(f: BinaryIO) -> _Exif:
    items = _heif_items(f)
    out = _Exif()
    for blob in items.get("Exif", []):
        if len(blob) < 4:
            continue
        (hdr_off,) = struct.unpack(">I", blob[:4])
        tiff = blob[4 + hdr_off:]
        if not tiff.startswith((b"II", b"MM")):
            i = blob.find(b"Exif\x00\x00")
            tiff = blob[i + 6:] if i >= 0 else b""
        if tiff:
            out = _exif_from_tiff(io.BytesIO(tiff), 0)
            break
    if out.rating is None:
        for blob in items.get("xmp", []):
            r = _xmp_rating(blob)
            if r is not None:
                out.rating = r
                break
    return out


# --------------------------------------------------------------------------- 動画
_MAC_EPOCH = datetime(1904, 1, 1, tzinfo=timezone.utc)


def _mvhd_datetime(f: BinaryIO) -> Optional[datetime]:
    size = _file_size(f)
    for typ, s, e in _iter_boxes(f, 0, size):
        if typ != "moov":
            continue
        for t2, s2, _e2 in _iter_boxes(f, s, e):
            if t2 != "mvhd":
                continue
            f.seek(s2)
            ver = f.read(4)[0]
            secs = _read_uint(f, 8 if ver == 1 else 4)
            if secs == 0:
                return None
            utc = _MAC_EPOCH + timedelta(seconds=secs)
            return utc.astimezone().replace(tzinfo=None)
    return None


def sony_xml_sidecar(movie: Path) -> Optional[Path]:
    """C0001.MP4 → C0001M01.XML（大文字小文字を区別しない）"""
    parent = movie.parent
    want = (movie.stem + "M01.XML").lower()
    try:
        for p in parent.iterdir():
            if p.name.lower() == want:
                return p
    except OSError:
        pass
    return None


_XML_DATE_RE = re.compile(rb'<CreationDate\s+value="([^"]+)"')
_XML_MODEL_RE = re.compile(rb'<Device\s+[^>]*modelName="([^"]+)"')


def parse_sony_xml(xml: Path) -> tuple[Optional[datetime], str, str]:
    """(撮影開始日時, 機種, 時差)"""
    try:
        with open(xml, "rb") as fh:          # 巨大なファイルでも先頭だけ読む
            data = fh.read(256 * 1024)
    except OSError:
        return None, "", ""
    dt, offset = None, ""
    m = _XML_DATE_RE.search(data)
    if m:
        s = m.group(1).decode("ascii", "ignore")
        try:
            parsed = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if parsed.utcoffset() is not None:
                total = int(parsed.utcoffset().total_seconds() // 60)
                sign = "-" if total < 0 else "+"
                offset = f"{sign}{abs(total) // 60:02d}:{abs(total) % 60:02d}"
            dt = parsed.replace(tzinfo=None)  # 記録された現地時刻
        except ValueError:
            dt = None
    mm = _XML_MODEL_RE.search(data)
    model = mm.group(1).decode("ascii", "ignore") if mm else ""
    return dt, model, offset


# --------------------------------------------------------------------------- 公開 API
def read_media_info(path: Path | str) -> MediaInfo:
    path = Path(path)
    ext = path.suffix.lower()
    ex = _Exif()
    source = "exif"
    try:
        if ext in MOVIE_EXTS:
            xml = sony_xml_sidecar(path)
            if xml:
                ex.dt, ex.model, ex.offset = parse_sony_xml(xml)
                source = "xml"
            if ex.dt is None:
                with open(path, "rb") as f:
                    ex.dt = _mvhd_datetime(f)
                source = "mvhd"
        elif ext == ".xml":
            ex.dt, ex.model, ex.offset = parse_sony_xml(path)
            source = "xml"
        else:
            with open(path, "rb") as f:
                if ext in JPEG_EXTS:
                    ex = _exif_from_jpeg(f)
                elif ext in HEIF_EXTS:
                    ex = _exif_from_heif(f)
                elif ext in TIFF_EXTS:
                    ex = _exif_from_tiff(f, 0)
    except (OSError, ValueError, struct.error, IndexError):
        ex.dt = None
    dt = ex.dt
    if dt is None:
        dt = datetime.fromtimestamp(path.stat().st_mtime)
        source = "mtime"
    offset = ex.offset if _OFFSET_RE.match(ex.offset or "") else ""
    return MediaInfo(taken=dt, source=source, model=ex.model, offset=offset,
                     rating=ex.rating or 0, protected=is_protected(path))


def read_orientation(path: Path | str) -> int:
    """TIFF/RAW の IFD0 Orientation（1=正位置, 3=180°, 6=右90°, 8=左90°）。不明なら 1"""
    path = Path(path)
    if path.suffix.lower() not in TIFF_EXTS:
        return 1
    try:
        with open(path, "rb") as f:
            t = _TiffReader(f, 0)
            ifd0 = t.read_ifd(t.ifd0)
            if 0x0112 in ifd0:
                v = t.long_value(ifd0[0x0112])
                return v if 1 <= v <= 8 else 1
    except (OSError, ValueError, struct.error):
        pass
    return 1


def extract_preview(path: Path | str, largest: bool = False) -> Optional[bytes]:
    """埋め込みプレビュー JPEG を返す。largest=False で最小（サムネイル）、True で最大（共有用）。

    JPEG 自体の場合 largest=True ならファイル全体を返す。HEIF / 動画は None。
    """
    path = Path(path)
    ext = path.suffix.lower()
    try:
        with open(path, "rb") as f:
            if ext in JPEG_EXTS:
                if largest:
                    return f.read() if path.stat().st_size < 64 * 1024 * 1024 else None
                cand = _jpeg_thumbnail(f)
                cands = [cand] if cand else []
            elif ext in TIFF_EXTS:
                cands = _tiff_jpeg_candidates(f, 0)
            else:
                return None
            cands.sort(key=lambda c: c[1], reverse=largest)
            for off, ln in cands:
                f.seek(off)
                data = f.read(ln)
                if data[:2] == b"\xff\xd8":
                    return data
    except (OSError, ValueError, struct.error, IndexError):
        return None
    return None
