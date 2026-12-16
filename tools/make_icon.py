"""アイコン一式を SVG から作る（アイコンを描き直したときだけ実行。生成物はリポジトリに入れてある）

使い方: python tools/make_icon.py
    必要: rsvg-convert（librsvg）または cairosvg、Pillow
    出力: assets/icon.ico（16〜256px）、art/icon_256.png（説明用）、installer/wizard_*.bmp（インストーラーの右上・完了画面の画像）
サイズごとに描き分けた SVG を使う（16/20px はピクセルに合わせた形、24/32px は細部を省いた形、40px 以上は完全な形）。
"""
from __future__ import annotations

import io
import shutil
import struct
import subprocess
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "art"   # アイコンの元絵（exe には含めない）
ICO_SIZES = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
WIZARD_SIZES = [55, 69, 83, 110, 138]   # 100%〜250% 表示
WIZARD_LARGE = [(164, 314), (205, 393), (246, 471), (328, 628), (410, 785)]   # 完了画面の左側（100%〜250%）


def source_for(size: int) -> Path:
    if size <= 16:
        return SRC / "icon_16.svg"
    if size <= 20:
        return SRC / "icon_20.svg"
    if size <= 32:
        return SRC / "icon_32.svg"
    return SRC / "icon_large.svg"


def render(svg: Path, size: int) -> Image.Image:
    exe = shutil.which("rsvg-convert")
    if exe:
        png = subprocess.run([exe, "-w", str(size), "-h", str(size), str(svg)], check=True,
                             capture_output=True).stdout
    else:
        import cairosvg   # type: ignore[import-not-found]
        png = cairosvg.svg2png(url=str(svg), output_width=size, output_height=size)
    return Image.open(io.BytesIO(png)).convert("RGBA")


def write_ico(path: Path, images: list[Image.Image]) -> None:
    """各サイズを PNG のまま格納した .ico（Windows Vista 以降で表示可）"""
    blobs = []
    for im in images:
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        blobs.append(buf.getvalue())
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    for im, data in zip(images, blobs):
        w, h = im.size
        entries += struct.pack("<BBBBHHII", w % 256, h % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(header + entries + b"".join(blobs))


def main() -> int:
    images = [render(source_for(s), s) for s in ICO_SIZES]
    write_ico(ROOT / "assets" / "icon.ico", images)
    images[-1].save(SRC / "icon_256.png")
    for s in WIZARD_SIZES:
        im = render(SRC / "icon_large.svg", s)
        bg = Image.new("RGBA", im.size, "#ffffff")
        bg.alpha_composite(im)
        bg.convert("RGB").save(ROOT / "installer" / f"wizard_small_{s}.bmp")
    for w, h in WIZARD_LARGE:
        top, bottom = (232, 240, 254), (198, 219, 252)   # 薄い青のグラデーション
        bg = Image.new("RGBA", (w, h))
        for y in range(h):
            t = y / (h - 1)
            bg.paste(tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,), (0, y, w, y + 1))
        icon = render(SRC / "icon_large.svg", int(w * 0.68))
        bg.alpha_composite(icon, ((w - icon.width) // 2, int(h * 0.36) - icon.height // 2))
        bg.convert("RGB").save(ROOT / "installer" / f"wizard_large_{w}.bmp")
    print("assets/icon.ico, art/icon_256.png, installer/wizard_*.bmp を作りました")
    return 0


if __name__ == "__main__":
    sys.exit(main())
