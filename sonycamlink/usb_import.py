"""USB（マスストレージ）接続・カードリーダーのメディア検出"""
from __future__ import annotations

import string
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class CameraVolume:
    root: Path
    label: str
    sources: list[Path]   # 取り込み対象フォルダ（DCIM, PRIVATE/M4ROOT/CLIP 等）


def _volume_label(root: Path) -> str:
    if sys.platform != "win32":
        return root.name
    import ctypes
    buf = ctypes.create_unicode_buffer(261)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(str(root), buf, 261, None, None, None, None, 0)
    return buf.value if ok and buf.value else ""


def media_sources(root: Path) -> list[Path]:
    """Sony のメモリーカード構成から取り込み対象を返す"""
    out = []
    dcim = root / "DCIM"
    if dcim.is_dir():
        out.append(dcim)                         # 静止画 (ARW/JPG/HIF)
    for m4 in (root / "PRIVATE" / "M4ROOT", root / "M4ROOT"):
        if (m4 / "CLIP").is_dir():
            out.append(m4 / "CLIP")              # XAVC 動画 (MP4 + M01.XML)
        if (m4 / "SUB").is_dir():
            out.append(m4 / "SUB")               # プロキシ動画（取り込むかは整理設定で選択）
    return out


def is_sony_volume(root: Path) -> bool:
    """Sony カメラで使ったカードか（浅い階層だけを見るので軽い）"""
    if (root / "PRIVATE" / "M4ROOT").is_dir() or (root / "PRIVATE" / "SONY").is_dir():
        return True
    dcim = root / "DCIM"
    try:
        # Sony の DCF フォルダ名は 100MSDCF のような形式
        return any(d.is_dir() and d.name.upper().endswith("MSDCF") for d in dcim.iterdir())
    except OSError:
        return False


def inspect_volume(root: Path, sony_only: bool = True) -> CameraVolume | None:
    try:
        srcs = media_sources(root)
        if not srcs or (sony_only and not is_sony_volume(root)):
            return None
        return CameraVolume(root, _volume_label(root), srcs)
    except OSError:
        return None  # 未挿入のカードリーダーなど


def _candidate_roots() -> list[Path]:
    if sys.platform == "win32":
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        roots = []
        for i, letter in enumerate(string.ascii_uppercase):
            if mask & (1 << i) and letter not in "AB":
                root = Path(f"{letter}:\\")
                # 2=REMOVABLE 3=FIXED(USBカードリーダーが固定ディスク扱いの場合あり)
                if ctypes.windll.kernel32.GetDriveTypeW(str(root)) in (2, 3) and letter != "C":
                    roots.append(root)
        return roots
    roots = []
    for base in (Path("/media"), Path("/run/media"), Path("/mnt"), Path("/Volumes")):
        if base.is_dir():
            for p in base.iterdir():
                roots.append(p)
                if p.is_dir():
                    roots.extend(c for c in p.iterdir() if c.is_dir())
    return roots


def find_camera_volumes(sony_only: bool = False) -> list[CameraVolume]:
    return [v for v in (inspect_volume(r, sony_only) for r in _candidate_roots()) if v]
