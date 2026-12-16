"""⑦ サムネイル / ⑧ 共有用の縮小コピー（Qt の JPEG 処理のみ・追加ライブラリ不要）

* RAW (ARW) は埋め込みプレビュー JPEG を使う（RAW 現像はしない＝高速・省メモリ）
* JPEG のサムネイルは Exif 内の小さなサムネイルを優先し、無ければ縮小デコード
* 共有用コピーはメタデータ（位置情報・機種・撮影設定など）を含まない
* HEIF / 動画は Qt 標準では扱えないため対象外
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize
from PySide6.QtGui import QImage, QImageReader, QImageWriter, QTransform

from .metadata import JPEG_EXTS, TIFF_EXTS, extract_preview, read_orientation

_ROTATE = {3: 180, 6: 90, 8: 270}


def _reader_for(data: Optional[bytes], path: Optional[Path]):
    if data is not None:
        buf = QBuffer()
        buf.setData(QByteArray(data))
        buf.open(QIODevice.ReadOnly)
        r = QImageReader(buf, b"jpeg")
        return r, buf   # buf を生かしておく
    return QImageReader(str(path)), None


def _load_scaled(data: Optional[bytes], path: Optional[Path], long_edge: int, auto_transform: bool) -> QImage:
    reader, _keep = _reader_for(data, path)
    reader.setAutoTransform(auto_transform)
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > long_edge:
        k = long_edge / max(size.width(), size.height())
        reader.setScaledSize(QSize(max(1, round(size.width() * k)), max(1, round(size.height() * k))))
    img = reader.read()
    return img


def _rotate(img: QImage, orientation: int) -> QImage:
    deg = _ROTATE.get(orientation)
    return img.transformed(QTransform().rotate(deg)) if deg and not img.isNull() else img


def load_image(path: Path, long_edge: int, prefer_small: bool) -> Optional[QImage]:
    path = Path(path)
    ext = path.suffix.lower()
    if ext in TIFF_EXTS:
        data = extract_preview(path, largest=not prefer_small)
        if not data:
            return None
        img = _load_scaled(data, None, long_edge, auto_transform=False)
        img = _rotate(img, read_orientation(path))
    elif ext in JPEG_EXTS:
        img = QImage()
        if prefer_small:
            thumb = extract_preview(path, largest=False)
            if thumb:
                img = _load_scaled(thumb, None, long_edge, auto_transform=False)
                if not img.isNull():
                    # 埋め込みサムネイルは回転情報を持たないので本体の向きを適用
                    o = QImageReader(str(path))
                    o.setAutoTransform(True)
                    t = o.transformation()
                    img = img.transformed(_qt_transform(t)) if t else img
        if img.isNull():
            img = _load_scaled(None, path, long_edge, auto_transform=True)
    else:
        return None
    return None if img.isNull() else img


def _qt_transform(t) -> QTransform:
    from PySide6.QtGui import QImageIOHandler as H
    tr = QTransform()
    v = t.value if hasattr(t, "value") else int(t)
    if v & H.Transformation.TransformationRotate90.value:
        tr.rotate(90)
    if v & H.Transformation.TransformationMirror.value:
        tr.scale(-1, 1)
    if v & H.Transformation.TransformationFlip.value:
        tr.scale(1, -1)
    return tr


def make_thumbnail(path: Path, size: int = 160) -> Optional[QImage]:
    return load_image(path, size, prefer_small=True)


def make_share_copy(src: Path, dst: Path, long_edge: int = 2048, quality: int = 85) -> bool:
    """縮小した JPEG を書き出す（メタデータなし）。対応外の形式は False"""
    img = load_image(src, long_edge, prefer_small=False)
    if img is None:
        return False
    if img.hasAlphaChannel():
        img = img.convertToFormat(QImage.Format_RGB32)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".sclpart")
    w = QImageWriter(str(tmp), b"jpeg")
    w.setQuality(int(quality))
    w.setOptimizedWrite(True)
    ok = w.write(img)
    if not ok:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False
    os.replace(tmp, dst)
    return True


def share_targets(items, dest_root: Path, share_root: Path, type_folders: set[str],
                  only_picked: bool = False) -> list[tuple[Path, Path]]:
    """整理済みアイテムから共有用コピーの (元, 出力先) を決める。
    RAW+JPEG のように同名がある場合は JPEG を優先し、RAW は JPEG が無いときだけ使う。"""
    groups: dict[tuple[str, str], list] = {}
    for it in items:
        if it.error or not it.done or it.category not in ("JPEG", "RAW"):
            continue
        if only_picked and not it.picked:
            continue
        key = (os.path.normcase(str(it.dst.parent.parent if it.dst.parent.name in type_folders else it.dst.parent)),
               it.dst.stem.lower())
        groups.setdefault(key, []).append(it)
    out = []
    for members in groups.values():
        best = next((m for m in members if m.category == "JPEG"), members[0])
        try:
            rel = best.dst.parent.relative_to(dest_root)
        except ValueError:
            continue
        parts = [p for p in rel.parts if p not in type_folders]
        out.append((best.dst, Path(share_root, *parts) / (best.dst.stem + ".jpg")))
    return out
