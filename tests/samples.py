"""テスト用の合成メディアファイル生成"""
from __future__ import annotations

import io
import struct
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image


def _exif(dt: str, model: str = "ILCE-7M5") -> Image.Exif:
    ex = Image.Exif()
    ex[0x010F] = "SONY"
    ex[0x0110] = model
    ex[0x0132] = "2000:01:01 00:00:00"  # IFD0 DateTime（DateTimeOriginal が優先されること）
    ex.get_ifd(0x8769)[0x9003] = dt
    return ex


def make_jpeg(path: Path, dt: str = "2025:12:20 10:11:12", model: str = "ILCE-7M5") -> Path:
    Image.new("RGB", (16, 16), (200, 10, 10)).save(path, "JPEG", exif=_exif(dt, model))
    return path


def make_arw(path: Path, dt: str = "2025:12:20 10:11:12") -> Path:
    # ARW は TIFF 構造 (IFD0 → Exif IFD)。Exif ブロック自体が TIFF なのでそのまま使う
    path.write_bytes(exif_tiff_bytes(dt) + b"\x00" * 64)
    return path


def exif_tiff_bytes(dt: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, "JPEG", exif=_exif(dt))
    data = buf.getvalue()
    i = data.find(b"Exif\x00\x00")
    seglen = struct.unpack(">H", data[i - 2:i])[0]
    return data[i + 6:i - 2 + seglen]


def _box(typ: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), typ) + payload


def make_heif(path: Path, dt: str = "2025:12:21 08:09:10") -> Path:
    tiff = exif_tiff_bytes(dt)
    exif_item = struct.pack(">I", 6) + b"Exif\x00\x00" + tiff
    ftyp = _box(b"ftyp", b"heix" + b"\x00\x00\x00\x00" + b"mif1heix")
    hdlr = _box(b"hdlr", b"\x00" * 4 + b"\x00" * 4 + b"pict" + b"\x00" * 12 + b"\x00")
    infe1 = _box(b"infe", bytes([2, 0, 0, 0]) + struct.pack(">HH", 1, 0) + b"hvc1" + b"\x00")
    infe2 = _box(b"infe", bytes([2, 0, 0, 0]) + struct.pack(">HH", 2, 0) + b"Exif" + b"\x00")
    iinf = _box(b"iinf", b"\x00" * 4 + struct.pack(">H", 2) + infe1 + infe2)

    def build(offset: int) -> bytes:
        # iloc v1: offset_size=4 length_size=4 base_offset_size=0 index_size=0
        entries = struct.pack(">H", 2)
        entries += struct.pack(">HHHH", 1, 0, 0, 1) + struct.pack(">II", 0, 0)
        entries += struct.pack(">HHHH", 2, 0, 0, 1) + struct.pack(">II", offset, len(exif_item))
        iloc = _box(b"iloc", bytes([1, 0, 0, 0]) + bytes([0x44, 0x00]) + entries)
        meta = _box(b"meta", b"\x00" * 4 + hdlr + iinf + iloc)
        return ftyp + meta

    head = build(0)
    mdat_payload_off = len(head) + 8
    head = build(mdat_payload_off)
    path.write_bytes(head + _box(b"mdat", exif_item))
    return path


def make_mp4(path: Path, when_utc: datetime) -> Path:
    secs = int((when_utc - datetime(1904, 1, 1, tzinfo=timezone.utc)).total_seconds())
    mvhd = _box(b"mvhd", b"\x00" * 4 + struct.pack(">IIII", secs, secs, 1000, 0) + b"\x00" * 80)
    path.write_bytes(_box(b"ftyp", b"XAVC" + b"\x00" * 4) + _box(b"moov", mvhd) + _box(b"mdat", b"\x00" * 64))
    return path


def make_sony_xml(path: Path, iso: str = "2025-12-22T19:30:00+09:00") -> Path:
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<NonRealTimeMeta>\n'
        f'<CreationDate value="{iso}"/>\n<Device manufacturer="Sony" modelName="ILCE-7M5"/>\n'
        "</NonRealTimeMeta>\n", encoding="utf-8")
    return path


# --------------------------------------------------------------------------- 手組み TIFF（ARW 相当）
def build_tiff(ifd0: list, exif: list, ifd0_jpeg: bytes | None = None, ifd1_jpeg: bytes | None = None,
               xmp: bytes | None = None) -> bytes:
    """リトルエンディアン TIFF。値: (tag, "A", str) / (tag, "S", int) / (tag, "L", int)"""
    ifd0 = list(ifd0)
    blobs: list[bytes] = []

    def ifd_size(n):
        return 2 + 12 * n + 4

    n0 = len(ifd0) + 1 + (2 if ifd0_jpeg else 0) + (1 if xmp else 0)   # +1 = ExifIFD ポインタ
    n1 = 2 if ifd1_jpeg else 0
    ne = len(exif)
    off_ifd0 = 8
    off_ifd1 = off_ifd0 + ifd_size(n0)
    off_exif = off_ifd1 + (ifd_size(n1) if n1 else 0)
    data_off = off_exif + ifd_size(ne)

    def place(b: bytes) -> int:
        nonlocal data_off
        o = data_off
        blobs.append(b + (b"\x00" if len(b) % 2 else b""))
        data_off += len(blobs[-1])
        return o

    def entries(items):
        out = []
        for tag, kind, val in sorted(items, key=lambda x: x[0]):
            if kind == "A":
                b = val.encode() + b"\x00"
                v = b.ljust(4, b"\x00") if len(b) <= 4 else struct.pack("<I", place(b))
                out.append(struct.pack("<HHI", tag, 2, len(b)) + v)
            elif kind == "B":
                out.append(struct.pack("<HHI", tag, 7, len(val)) + struct.pack("<I", place(val)))
            elif kind == "S":
                out.append(struct.pack("<HHIHH", tag, 3, 1, val, 0))
            else:
                out.append(struct.pack("<HHII", tag, 4, 1, val))
        return out

    e0 = list(ifd0)
    if ifd0_jpeg:
        e0 += [(0x0201, "L", place(ifd0_jpeg)), (0x0202, "L", len(ifd0_jpeg))]
    if xmp:
        e0.append((0x02BC, "B", xmp))
    e0.append((0x8769, "L", off_exif))
    e1 = [(0x0201, "L", place(ifd1_jpeg)), (0x0202, "L", len(ifd1_jpeg))] if ifd1_jpeg else []
    ent0, ent1, ente = entries(e0), entries(e1), entries(exif)
    body = b"II*\x00" + struct.pack("<I", off_ifd0)
    body += struct.pack("<H", len(ent0)) + b"".join(ent0) + struct.pack("<I", off_ifd1 if n1 else 0)
    if n1:
        body += struct.pack("<H", len(ent1)) + b"".join(ent1) + struct.pack("<I", 0)
    body += struct.pack("<H", len(ente)) + b"".join(ente) + struct.pack("<I", 0)
    assert len(body) == off_exif + ifd_size(ne), (len(body), off_exif + ifd_size(ne))
    return body + b"".join(blobs)


def jpeg_bytes(w: int, h: int, color=(10, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "JPEG", quality=80)
    return buf.getvalue()


def make_arw_full(path: Path, dt: str = "2025:12:20 10:11:12", offset: str = "+09:00", rating: int | None = 3,
                  preview=(320, 240), thumb=(64, 48), xmp_rating: int | None = None) -> Path:
    ifd0 = [(0x010F, "A", "SONY"), (0x0110, "A", "ILCE-7M5")]
    if rating is not None:
        ifd0.append((0x4746, "S", rating))
    xmp = (f'<x:xmpmeta><rdf:Description xmp:Rating="{xmp_rating}"/></x:xmpmeta>'.encode()
           if xmp_rating is not None else None)
    exif = [(0x9003, "A", dt)] + ([(0x9011, "A", offset)] if offset else [])
    path.write_bytes(build_tiff(ifd0, exif, jpeg_bytes(*preview) if preview else None,
                                jpeg_bytes(*thumb) if thumb else None, xmp) + b"\x00" * 128)
    return path


def make_jpeg_full(path: Path, dt: str = "2025:12:20 10:11:12", offset: str = "+09:00",
                   xmp_rating: int | None = 4, thumb=(64, 48), size=(400, 300)) -> Path:
    """Exif（IFD1 サムネイル付き）+ XMP レーティングを持つ JPEG"""
    tiff = build_tiff([(0x010F, "A", "SONY"), (0x0110, "A", "ILCE-7M5")],
                      [(0x9003, "A", dt)] + ([(0x9011, "A", offset)] if offset else []),
                      None, jpeg_bytes(*thumb) if thumb else None)
    app1 = b"Exif\x00\x00" + tiff
    segs = b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1
    if xmp_rating is not None:
        x = b"http://ns.adobe.com/xap/1.0/\x00" + \
            f'<x:xmpmeta><rdf:Description xmp:Rating="{xmp_rating}"/></x:xmpmeta>'.encode()
        segs += b"\xff\xe1" + struct.pack(">H", len(x) + 2) + x
    body = jpeg_bytes(*size)
    path.write_bytes(body[:2] + segs + body[2:])
    return path
